"""LangGraph hybrid controlled workflow for Twiggy Genie (Stage 5.2).

Security and safety invariants:
- No bearer tokens or credentials are ever stored in graph state or checkpoints.
- `place_order` and `approve_high_value_order` are NEVER in any LLM tool allowlist.
- Every cart mutation routes through `preview_node` and pauses for explicit confirmation.
- Mixed confirm+edit turns are normalized to edits and never place an order.
- High-value orders (> INR 2,000) require a distinct second approval turn.
- Stale confirmations (cart_version mismatch or empty cart) are invalidated before placement.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import re
import uuid
from collections.abc import Callable, Coroutine
from typing import Any, Literal, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import StateNode
from pydantic import BaseModel, Field

from app.agent.intent import MergedIntent, merge_intent, try_fast_path_intent
from app.agent.llm import PROMPT_VERSION, ModelAdapter, ScriptedModelAdapter, TokenUsage
from app.agent.mcp_bridge import MCPToolBridge, ToolTraceEntry
from app.auth.security import Principal
from app.observability.tracing import (
    get_last_trace_id,
    traced_span,
    update_trace_metadata,
)

GeniePhase = Literal[
    "INTAKE",
    "DISCOVERY",
    "CLARIFY",
    "CART_EDIT",
    "PREVIEW",
    "AWAITING_CONFIRMATION",
    "AWAITING_HIGH_VALUE_APPROVAL",
    "PLACING",
    "POST_ORDER",
]

MAX_HISTORY_MESSAGES = 20
_RESTAURANT_ID_RE = re.compile(r"^R\d+$", re.IGNORECASE)

_CONSENT_GATED_TOOLS = frozenset({"place_order", "approve_high_value_order"})
_CART_READ_OR_MUTATE_TOOLS = frozenset(
    {
        "view_cart",
        "add_to_cart",
        "update_cart_item",
        "remove_from_cart",
        "replace_cart_item",
        "clear_cart",
    }
)
_CART_MUTATION_TOOLS = frozenset(
    {
        "add_to_cart",
        "update_cart_item",
        "remove_from_cart",
        "replace_cart_item",
        "clear_cart",
    }
)

PHASE_ALLOWED_TOOLS: dict[str, frozenset[str]] = {
    "DISCOVERY": frozenset(
        {
            "search_restaurants",
            "get_menu",
            "view_cart",
            "get_profile",
            "get_preference_memory",
            "suggest_usual_order",
            "suggest_time_of_day",
        }
    ),
    "CART_EDIT": frozenset(
        {
            "add_to_cart",
            "update_cart_item",
            "remove_from_cart",
            "replace_cart_item",
            "clear_cart",
            "view_cart",
            "search_restaurants",
            "get_menu",
        }
    ),
    "PREVIEW": frozenset({"view_cart", "preview_order"}),
    "POST_ORDER": frozenset({"track_order", "cancel_order", "view_cart"}),
}

# Keep Principal and SSE queue strictly in request-scoped contextvars — never in checkpoints.
_active_principal: contextvars.ContextVar[Principal | None] = contextvars.ContextVar(
    "genie_active_principal", default=None
)
_active_sse_queue: contextvars.ContextVar[asyncio.Queue[tuple[str, dict[str, Any]]] | None] = (
    contextvars.ContextVar("genie_active_sse_queue", default=None)
)


def _emit_live_event(event: str, data: dict[str, Any]) -> None:
    q = _active_sse_queue.get()
    if q is not None:
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait((event, data))


def _require_principal() -> Principal:
    principal = _active_principal.get()
    if principal is None:
        raise RuntimeError("No active Principal set for GenieWorkflow invocation.")
    return principal


def _bound_messages(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    if len(messages) <= MAX_HISTORY_MESSAGES:
        return messages
    return messages[-MAX_HISTORY_MESSAGES:]


def _strip_confirmation_id(preview: dict[str, Any] | None) -> dict[str, Any] | None:
    if preview is None:
        return None
    return {k: v for k, v in preview.items() if k != "confirmation_id"}


def _cart_items(cart_snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not cart_snapshot:
        return []
    raw = cart_snapshot.get("items", [])
    return raw if isinstance(raw, list) else []


def _fmt_inr(amount: float) -> str:
    val = float(amount)
    if val.is_integer():
        return f"₹{int(val)}"
    return f"₹{val:.2f}"


def _format_conflict_summary(zero_summary: dict[str, Any]) -> str:
    hard = zero_summary.get("hard_constraints_preserved") or {}
    city = str(hard.get("city", "your city"))
    alts = zero_summary.get("negotiable_alternatives") or []
    seen_entries: set[tuple[str, str]] = set()
    options: list[str] = []
    for alt in alts:
        for s in alt.get("sample_dishes") or []:
            name = str(s.get("dish_name") or "").strip()
            rest_name = str(s.get("restaurant_name") or "").strip()
            key = (name.lower(), rest_name.lower())
            if not name or key in seen_entries:
                continue
            seen_entries.add(key)
            price = s.get("price_inr")
            price_txt = f" — {_fmt_inr(float(price))}" if price is not None else ""
            rest_txt = f" · {rest_name}" if rest_name else ""
            options.append(f"- **{name}**{price_txt}{rest_txt}")
            if len(options) >= 3:
                break
        if len(options) >= 3:
            break

    opening = f"No exact match in {city} fits your dietary and allergen rules right now."
    if not options:
        return f"{opening}\n\nTry a different dish, cuisine, or budget?"
    bullets = "\n".join(options)
    return (
        f"{opening}\n\n"
        f"**Safe options you can order instead:**\n{bullets}\n\n"
        "Want me to add one of these, or try a different dish or budget?"
    )


def _format_preview_reply(
    preview: dict[str, Any], *, stale_invalidated: bool = False
) -> str:
    rest_name = str((preview.get("restaurant") or {}).get("name", "the restaurant"))
    items = preview.get("items") or []
    item_lines = [
        f"- {int(i.get('quantity', 1))}× {i.get('name', i.get('dish_id', 'item'))}"
        for i in items
    ]
    total = float((preview.get("pricing") or {}).get("total_inr", 0.0))
    eta = int((preview.get("eta") or {}).get("estimated_eta_minutes", 0))
    hv = bool(preview.get("requires_high_value_approval", False))
    prefix = (
        "Your cart changed since the previous preview, so I refreshed it without placing "
        "an order.\n\n"
        if stale_invalidated
        else ""
    )
    items_block = "\n".join([*item_lines, f"- **Total:** {_fmt_inr(total)} · **ETA:** {eta} min"])
    if hv:
        cta = (
            "Because this total is above ₹2,000, reply **yes** to review and then give a "
            "second explicit high-value approval before placement."
        )
    else:
        cta = "Reply **yes** to place this simulated order, or tell me what to change."
    return f"{prefix}**Order preview — {rest_name}**\n{items_block}\n\n{cta}"


def _format_time_of_day_reply(payload: dict[str, Any]) -> str:
    slot = str(payload.get("meal_slot") or "mealtime").replace("_", " ").title()
    weather = payload.get("weather")
    weather_label = (
        str(weather.get("label")) if isinstance(weather, dict) and weather.get("label") else ""
    )
    header = f"**{slot} picks · {weather_label}**" if weather_label else f"**{slot} picks**"
    greeting = str(payload.get("greeting") or "").strip()
    suggestions = payload.get("suggestions") or []
    lines: list[str] = []
    for rest in suggestions[:5]:
        if not isinstance(rest, dict):
            continue
        rest_name = str(rest.get("name") or "Restaurant")
        eta = rest.get("estimated_eta_minutes")
        eta_txt = f" (~{int(eta)} min)" if eta is not None else ""
        top_dishes = rest.get("top_dishes") or []
        if top_dishes and isinstance(top_dishes[0], dict):
            d = top_dishes[0]
            d_name = str(d.get("name") or "Dish")
            price = d.get("price_inr")
            price_txt = f" — {_fmt_inr(float(price))}" if price is not None else ""
            lines.append(f"- **{d_name}**{price_txt} · {rest_name}{eta_txt}")
        else:
            cuisine = str(rest.get("cuisine") or "")
            lines.append(f"- **{rest_name}** ({cuisine}){eta_txt}")

    if not lines:
        return (
            f"{header}\n{greeting}\n\n"
            "No eligible restaurants matched your dietary and allergen rules right now."
        )
    bullets = "\n".join(lines)
    return (
        f"{header}\n{greeting}\n\n"
        f"{bullets}\n\n"
        "Tell me which dish you'd like to add to your cart!"
    )


class GenieGraphState(TypedDict, total=False):
    thread_id: str
    turn_id: str
    user_message: str
    messages: list[dict[str, str]]
    merged_intent: dict[str, Any] | None
    current_extracted_intent: dict[str, Any] | None
    phase: GeniePhase
    pending_question: str | None
    pending_confirmation_id: str | None
    pending_confirmation_total_inr: float | None
    pending_requires_high_value_approval: bool
    pending_cart_version: int | None
    last_order_id: str | None
    next_route: str
    profile_snapshot: dict[str, Any] | None
    turn_reply: str
    turn_tool_trace: list[dict[str, Any]]
    turn_cart_snapshot: dict[str, Any] | None
    turn_preview_snapshot: dict[str, Any] | None
    turn_order_snapshot: dict[str, Any] | None
    turn_usage: dict[str, Any]
    turn_stopped_reason: str
    turn_cart_mutated: bool
    turn_zero_match_summary: dict[str, Any] | None
    turn_stale_confirmation_invalidated: bool


class GenieTurnResult(BaseModel):
    thread_id: str
    turn_id: str
    phase: GeniePhase
    reply: str
    pending_question: str | None = None
    last_order_id: str | None = None
    has_pending_confirmation: bool = False
    pending_confirmation_total_inr: float | None = None
    requires_high_value_approval: bool = False
    intent: MergedIntent
    tool_trace: list[ToolTraceEntry] = Field(default_factory=list)
    cart_snapshot: dict[str, Any] | None = None
    preview_snapshot: dict[str, Any] | None = None
    order_snapshot: dict[str, Any] | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    stopped_reason: str = "COMPLETED"
    trace_id: str | None = None


class GenieWorkflow:
    """Hybrid deterministic + LLM LangGraph workflow backed by PostgresSaver."""

    def __init__(
        self,
        *,
        mcp_bridge: MCPToolBridge,
        model_adapter: ModelAdapter,
        checkpointer: Any,
        model_adapter_provider: Callable[[], ModelAdapter] | None = None,
        max_tool_calls: int = 6,
        max_repeated_errors: int = 2,
    ) -> None:
        self._bridge = mcp_bridge
        self._model = model_adapter
        self._model_provider = model_adapter_provider
        self._checkpointer = checkpointer
        self._max_tool_calls = max_tool_calls
        self._max_repeated_errors = max_repeated_errors
        self._graph = self._build_graph().compile(checkpointer=checkpointer)

    def _get_model(self) -> ModelAdapter:
        if self._model_provider is not None:
            return self._model_provider()
        return self._model

    async def _call_tool_live(
        self,
        principal: Principal,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> tuple[bool, dict[str, Any], ToolTraceEntry]:
        _emit_live_event("tool_start", {"tool_name": tool_name, "arguments": arguments})
        is_err, payload, entry = await self._bridge.call_tool(principal, tool_name, arguments)
        _emit_live_event("tool_end", entry.model_dump())
        if not is_err and tool_name in _CART_MUTATION_TOOLS:
            _emit_live_event("cart_snapshot", payload)
        return is_err, payload, entry

    def _append_assistant_msg(
        self, state: GenieGraphState, reply: str
    ) -> list[dict[str, str]]:
        msgs = list(state.get("messages") or [])
        msgs.append(
            {
                "role": "assistant",
                "content": reply,
                "turn_id": state.get("turn_id", ""),
            }
        )
        return _bound_messages(msgs)

    def _wrap_node(
        self,
        node_name: str,
        fn: Callable[[GenieGraphState], Coroutine[Any, Any, dict[str, Any]]],
    ) -> StateNode[GenieGraphState, None]:
        async def _wrapped(state: GenieGraphState) -> dict[str, Any]:
            phase_in = state.get("phase", "INTAKE")
            with traced_span(
                f"graph.{node_name}",
                span_type="CHAIN",
                inputs={"phase_in": phase_in, "turn_id": state.get("turn_id", "")},
                attributes={"node_name": node_name, "phase_in": phase_in},
            ) as span:
                out: dict[str, Any] = await fn(state)
                phase_out = out.get("phase", phase_in)
                next_route = out.get("next_route")
                stopped_reason = out.get("turn_stopped_reason")
                attrs: dict[str, Any] = {"phase_out": phase_out}
                if next_route is not None:
                    attrs["next_route"] = next_route
                if stopped_reason is not None:
                    attrs["stopped_reason"] = stopped_reason
                if "turn_cart_mutated" in out:
                    attrs["cart_mutated"] = bool(out["turn_cart_mutated"])
                span.set_attributes(attrs)
                span.set_outputs(
                    {
                        "phase_out": phase_out,
                        "next_route": next_route,
                        "stopped_reason": stopped_reason,
                    }
                )
                return out

        return cast(StateNode[GenieGraphState, None], _wrapped)

    def _build_graph(self) -> StateGraph[GenieGraphState]:
        builder: StateGraph[GenieGraphState] = StateGraph(GenieGraphState)
        builder.add_node("intake", self._wrap_node("intake", self._intake_node))
        builder.add_node(
            "discovery_or_edit",
            self._wrap_node("discovery_or_edit", self._discovery_or_edit_node),
        )
        builder.add_node(
            "quick_qty_edit",
            self._wrap_node("quick_qty_edit", self._quick_qty_edit_node),
        )
        builder.add_node("clarify", self._wrap_node("clarify", self._clarify_node))
        builder.add_node("preview", self._wrap_node("preview", self._preview_node))
        builder.add_node("decline", self._wrap_node("decline", self._decline_node))
        builder.add_node(
            "request_hv_approval",
            self._wrap_node("request_hv_approval", self._request_high_value_approval_node),
        )
        builder.add_node(
            "place_order", self._wrap_node("place_order", self._place_order_node)
        )
        builder.add_node(
            "approve_and_place",
            self._wrap_node("approve_and_place", self._approve_and_place_node),
        )
        builder.add_node(
            "post_order", self._wrap_node("post_order", self._post_order_node)
        )

        builder.add_edge(START, "intake")
        builder.add_conditional_edges(
            "intake",
            lambda s: s.get("next_route", "clarify"),
            {
                "discovery_or_edit": "discovery_or_edit",
                "quick_qty_edit": "quick_qty_edit",
                "clarify": "clarify",
                "preview": "preview",
                "decline": "decline",
                "request_high_value_approval": "request_hv_approval",
                "place_order": "place_order",
                "approve_and_place": "approve_and_place",
                "post_order": "post_order",
            },
        )
        builder.add_conditional_edges(
            "discovery_or_edit",
            lambda s: s.get("next_route", "end"),
            {
                "preview": "preview",
                "clarify": "clarify",
                "end": END,
            },
        )
        builder.add_conditional_edges(
            "quick_qty_edit",
            lambda s: s.get("next_route", "preview"),
            {
                "preview": "preview",
                "clarify": "clarify",
            },
        )
        builder.add_edge("clarify", END)
        builder.add_edge("preview", END)
        builder.add_edge("decline", END)
        builder.add_edge("request_hv_approval", END)
        builder.add_edge("place_order", END)
        builder.add_edge("approve_and_place", END)
        builder.add_edge("post_order", END)
        return builder

    async def _intake_node(self, state: GenieGraphState) -> dict[str, Any]:
        principal = _require_principal()
        user_message = state["user_message"]
        turn_id = state["turn_id"]
        prev_phase: GeniePhase = state.get("phase", "INTAKE")
        prev_conf_id = state.get("pending_confirmation_id")
        prev_conf_total = state.get("pending_confirmation_total_inr")
        prev_hv = bool(state.get("pending_requires_high_value_approval", False))
        prev_cart_ver = state.get("pending_cart_version")
        prev_intent_raw = state.get("merged_intent")
        prev_intent = (
            MergedIntent.model_validate(prev_intent_raw) if prev_intent_raw else None
        )

        messages = list(state.get("messages") or [])
        messages.append({"role": "user", "content": user_message, "turn_id": turn_id})
        messages = _bound_messages(messages)

        trace: list[dict[str, Any]] = []
        _p_err, profile, prof_trace = await self._bridge.call_tool(principal, "get_profile", {})
        trace.append(prof_trace.model_dump())

        c_err, cart, cart_trace = await self._bridge.call_tool(principal, "view_cart", {})
        trace.append(cart_trace.model_dump())
        cart_snapshot = cart if not c_err else None
        items = _cart_items(cart_snapshot)
        live_cart_version = (
            int(cart_snapshot["cart_version"])
            if cart_snapshot and "cart_version" in cart_snapshot
            else None
        )

        # Invalidate stale confirmations if cart changed externally or became empty.
        stale_invalidated = False
        pending_conf_id = prev_conf_id
        pending_conf_total = prev_conf_total
        pending_hv = prev_hv
        pending_cart_ver = prev_cart_ver
        if prev_conf_id is not None and (
            not items
            or live_cart_version is None
            or prev_cart_ver is None
            or live_cart_version != prev_cart_ver
        ):
            stale_invalidated = True
            pending_conf_id = None
            pending_conf_total = None
            pending_hv = False
            pending_cart_ver = None
            if prev_phase in ("AWAITING_CONFIRMATION", "AWAITING_HIGH_VALUE_APPROVAL"):
                prev_phase = "DISCOVERY"

        summary = "; ".join(f"{m['role']}: {m['content']}" for m in messages[-6:-1])
        model = self._get_model()
        fast_intent = (
            try_fast_path_intent(user_message, phase=prev_phase)
            if not isinstance(model, ScriptedModelAdapter)
            else None
        )
        if fast_intent is not None:
            extracted = fast_intent
            usage = TokenUsage(model_id=model.model_id)
        else:
            extracted, usage = await asyncio.to_thread(
                model.extract_intent,
                user_message=user_message,
                profile=profile,
                previous_intent=prev_intent,
                conversation_summary=summary,
            )
        merged = merge_intent(
            prev_intent,
            extracted,
            profile_diet=str(profile.get("diet", "veg")),
            profile_allergens=list(profile.get("canonical_allergens", [])),
            profile_unsupported_allergens=list(profile.get("unsupported_allergens", [])),
        )

        action = merged.action
        phase_out: GeniePhase = prev_phase
        next_route = "discovery_or_edit"

        if action == "decline":
            next_route = "decline"
        elif action in ("track", "cancel"):
            next_route = "post_order"
        elif action == "approve_high_value" or (
            action == "confirm"
            and prev_phase == "AWAITING_HIGH_VALUE_APPROVAL"
            and pending_conf_id is not None
        ):
            if (
                prev_phase == "AWAITING_HIGH_VALUE_APPROVAL"
                and pending_conf_id is not None
                and pending_hv
            ):
                next_route = "approve_and_place"
            elif items:
                next_route = "preview"
            else:
                next_route = "clarify"
        elif action == "confirm":
            last_assistant_msg = next(
                (
                    m.get("content", "").strip()
                    for m in reversed(messages[:-1])
                    if m.get("role") == "assistant"
                ),
                "",
            )
            if prev_phase == "AWAITING_CONFIRMATION" and pending_conf_id is not None:
                next_route = "request_high_value_approval" if pending_hv else "place_order"
            elif (
                prev_phase == "DISCOVERY"
                and not stale_invalidated
                and last_assistant_msg.endswith("?")
            ):
                phase_out = "DISCOVERY"
                next_route = "discovery_or_edit"
            elif items:
                # Never place without an active valid preview (covers "yes" with no preview
                # and stale confirmation invalidation after external cart edits).
                next_route = "preview"
            else:
                next_route = "clarify"
        elif (
            action == "edit_cart"
            and extracted.quantity is not None
            and not extracted.dish_reference
        ):
            next_route = "clarify" if len(items) == 0 or len(items) > 1 else "quick_qty_edit"
        elif action in ("order", "edit_cart"):
            phase_out = "CART_EDIT"
            next_route = "discovery_or_edit"
        elif action == "unknown":
            if prev_phase == "CLARIFY" and not isinstance(model, ScriptedModelAdapter):
                merged = merged.model_copy(
                    update={
                        "action": "search",
                        "soft_preferences": list(
                            dict.fromkeys([*merged.soft_preferences, "time_of_day_weather"])
                        ),
                    }
                )
                phase_out = "DISCOVERY"
                next_route = "discovery_or_edit"
            else:
                next_route = "clarify"
        else:
            phase_out = "DISCOVERY"
            next_route = "discovery_or_edit"

        return {
            "messages": messages,
            "merged_intent": merged.model_dump(),
            "current_extracted_intent": extracted.model_dump(),
            "profile_snapshot": profile,
            "phase": phase_out,
            "pending_confirmation_id": pending_conf_id,
            "pending_confirmation_total_inr": pending_conf_total,
            "pending_requires_high_value_approval": pending_hv,
            "pending_cart_version": pending_cart_ver,
            "next_route": next_route,
            "turn_reply": "",
            "turn_tool_trace": trace,
            "turn_cart_snapshot": cart_snapshot,
            "turn_preview_snapshot": None,
            "turn_order_snapshot": None,
            "turn_usage": usage.model_dump(),
            "turn_stopped_reason": "COMPLETED",
            "turn_cart_mutated": False,
            "turn_zero_match_summary": None,
            "turn_stale_confirmation_invalidated": stale_invalidated,
        }

    async def _quick_qty_edit_node(self, state: GenieGraphState) -> dict[str, Any]:
        principal = _require_principal()
        trace = list(state.get("turn_tool_trace") or [])
        cart_snapshot = state.get("turn_cart_snapshot")
        items = _cart_items(cart_snapshot)
        extracted_raw = state.get("current_extracted_intent") or {}
        qty = extracted_raw.get("quantity")
        merged = MergedIntent.model_validate(state["merged_intent"] or {})

        if len(items) != 1 or qty is None:
            return {"next_route": "clarify"}

        dish_id = str(items[0]["dish_id"])
        args: dict[str, Any] = {"dish_id": dish_id, "quantity": int(qty)}
        if cart_snapshot and "cart_version" in cart_snapshot:
            args["expected_cart_version"] = int(cart_snapshot["cart_version"])
        if merged.budget_override_requested:
            args["budget_override_authorized"] = True

        is_err, payload, entry = await self._bridge.call_tool(
            principal, "update_cart_item", args
        )
        trace.append(entry.model_dump())
        if is_err:
            err_msg = str((payload.get("error") or {}).get("message", "Could not update quantity."))
            reply = f"I couldn't update that item: {err_msg}"
            return {
                "phase": "CLARIFY",
                "pending_question": reply,
                "pending_confirmation_id": None,
                "pending_confirmation_total_inr": None,
                "pending_requires_high_value_approval": False,
                "pending_cart_version": None,
                "turn_reply": reply,
                "turn_tool_trace": trace,
                "turn_stopped_reason": f"POLICY_BLOCK:{entry.error_code or 'ERROR'}",
                "messages": self._append_assistant_msg(state, reply),
                "next_route": "clarify",
            }
        return {
            "turn_cart_snapshot": payload,
            "turn_cart_mutated": True,
            "turn_tool_trace": trace,
            "pending_confirmation_id": None,
            "pending_confirmation_total_inr": None,
            "pending_requires_high_value_approval": False,
            "pending_cart_version": None,
            "next_route": "preview",
        }

    async def _discovery_or_edit_node(self, state: GenieGraphState) -> dict[str, Any]:
        principal = _require_principal()
        phase = state.get("phase", "DISCOVERY")
        if phase not in ("DISCOVERY", "CART_EDIT"):
            phase = "DISCOVERY"
        allowed_set = PHASE_ALLOWED_TOOLS[phase]
        all_tools = await self._bridge.list_tool_schemas()
        allowed_tools = [t for t in all_tools if t["name"] in allowed_set]
        allowed_names = {t["name"] for t in allowed_tools}

        profile = state.get("profile_snapshot") or {}
        merged = MergedIntent.model_validate(state["merged_intent"] or {})
        trace = list(state.get("turn_tool_trace") or [])
        usage = TokenUsage.model_validate(state.get("turn_usage") or {})
        cart_snapshot = state.get("turn_cart_snapshot")
        zero_match_summary: dict[str, Any] | None = None
        cart_mutated = False
        observations: list[dict[str, Any]] = []
        if cart_snapshot is not None:
            observations.append({"tool": "view_cart", "is_error": False, "result": cart_snapshot})

        last_err_sig: str | None = None
        repeated_err_count = 0
        seen_calls: set[tuple[str, str]] = set()
        tool_calls_made = 0
        final_reply = ""
        stopped_reason = "COMPLETED"

        model = self._get_model()
        skip_llm_loop = False
        # Deterministic SQL prefetch cuts 1-2 LLM round-trips on search/order/edit turns.
        if not isinstance(model, ScriptedModelAdapter):
            cart_rest = (cart_snapshot or {}).get("restaurant")
            cart_rest_id = (
                str(cart_rest["id"])
                if isinstance(cart_rest, dict) and cart_rest.get("id")
                else None
            )
            prefetch_call: tuple[str, dict[str, Any]] | None = None
            if (
                "time_of_day_weather" in (merged.soft_preferences or [])
                and not merged.query
                and not merged.cuisine
                and "suggest_time_of_day" in allowed_names
            ):
                prefetch_call = ("suggest_time_of_day", {"limit": 5})
            elif (
                merged.restaurant_reference
                and _RESTAURANT_ID_RE.match(merged.restaurant_reference.strip())
                and "get_menu" in allowed_names
            ):
                prefetch_call = (
                    "get_menu",
                    {
                        "restaurant_id": merged.restaurant_reference.strip().upper(),
                        "eligible_only": True,
                    },
                )
            elif (
                cart_rest_id
                and merged.action in ("edit_cart", "order")
                and (merged.query or merged.dish_reference)
                and "get_menu" in allowed_names
            ):
                prefetch_call = (
                    "get_menu",
                    {"restaurant_id": cart_rest_id, "eligible_only": True},
                )
            elif (
                merged.action in ("search", "order")
                and (
                    merged.query
                    or merged.cuisine
                    or merged.max_total_inr is not None
                    or merged.max_eta_minutes is not None
                    or merged.spice_min is not None
                )
                and "search_restaurants" in allowed_names
            ):
                pf_args: dict[str, Any] = {"limit": 6}
                if merged.query:
                    pf_args["query"] = merged.query
                if merged.cuisine:
                    pf_args["cuisine"] = merged.cuisine
                if merged.max_total_inr is not None:
                    pf_args["max_price_inr"] = merged.max_total_inr
                if merged.max_eta_minutes is not None:
                    pf_args["max_eta_minutes"] = merged.max_eta_minutes
                if merged.spice_min is not None:
                    pf_args["spice_min"] = merged.spice_min
                prefetch_call = ("search_restaurants", pf_args)

            if prefetch_call is not None:
                pf_name, pf_args_final = prefetch_call
                pf_sig = (pf_name, json.dumps(pf_args_final, sort_keys=True, default=str))
                seen_calls.add(pf_sig)
                pf_err, pf_payload, pf_entry = await self._call_tool_live(
                    principal, pf_name, pf_args_final
                )
                trace.append(pf_entry.model_dump())
                observations.append({"tool": pf_name, "is_error": pf_err, "result": pf_payload})
                if not pf_err and pf_name == "suggest_time_of_day":
                    final_reply = _format_time_of_day_reply(pf_payload)
                    skip_llm_loop = True
                elif not pf_err and pf_name == "search_restaurants":
                    if int(pf_payload.get("total_count", 0)) == 0:
                        cs = pf_payload.get("conflict_summary")
                        if isinstance(cs, dict):
                            zero_match_summary = cs
                            if not _cart_items(cart_snapshot):
                                skip_llm_loop = True
                    else:
                        zero_match_summary = None
                        # Deterministic fast-path for unambiguous fresh orders:
                        # SQL search already enforced diet, allergens, budget, ETA, and spice.
                        if (
                            phase == "CART_EDIT"
                            and merged.action == "order"
                            and not _cart_items(cart_snapshot)
                            and "add_to_cart" in allowed_names
                        ):
                            top_dish_id: str | None = None
                            for rest_row in pf_payload.get("results") or []:
                                if not isinstance(rest_row, dict):
                                    continue
                                for d in rest_row.get("top_dishes") or []:
                                    if isinstance(d, dict) and d.get("eligible", True):
                                        cand = d.get("id") or d.get("dish_id")
                                        if cand:
                                            top_dish_id = str(cand)
                                            break
                                if top_dish_id:
                                    break
                            if top_dish_id:
                                add_args: dict[str, Any] = {
                                    "dish_id": top_dish_id,
                                    "quantity": merged.quantity or 1,
                                }
                                if merged.max_total_inr is not None:
                                    add_args["explicit_max_total_inr"] = merged.max_total_inr
                                if merged.max_eta_minutes is not None:
                                    add_args["explicit_max_eta_minutes"] = merged.max_eta_minutes
                                if merged.budget_override_requested:
                                    add_args["budget_override_authorized"] = True
                                add_err, add_payload, add_entry = await self._call_tool_live(
                                    principal, "add_to_cart", add_args
                                )
                                trace.append(add_entry.model_dump())
                                observations.append(
                                    {
                                        "tool": "add_to_cart",
                                        "is_error": add_err,
                                        "result": add_payload,
                                    }
                                )
                                if not add_err:
                                    cart_snapshot = add_payload
                                    cart_mutated = True
                                    skip_llm_loop = True

        while not skip_llm_loop and tool_calls_made < self._max_tool_calls:
            decision = await asyncio.to_thread(
                model.plan_next_step,
                user_message=state["user_message"],
                intent=merged,
                profile=profile,
                allowed_tools=allowed_tools,
                observations=observations,
                phase=phase,
            )
            usage = usage.add(decision.usage)

            if decision.tool_call is None:
                final_reply = decision.reply or "How would you like to proceed?"
                break

            name = decision.tool_call.tool_name
            args = decision.tool_call.arguments
            call_sig = (name, json.dumps(args, sort_keys=True, default=str))
            if call_sig in seen_calls:
                stopped_reason = "DUPLICATE_TOOL_CALL_GUARD"
                break
            seen_calls.add(call_sig)
            tool_calls_made += 1

            if name in _CONSENT_GATED_TOOLS:
                trace.append(
                    ToolTraceEntry(
                        tool_name=name,
                        arguments={},
                        is_error=True,
                        error_code="CONSENT_REQUIRED",
                        summary=f"Blocked unconfirmed {name}: explicit user approval required.",
                    ).model_dump()
                )
                final_reply = (
                    "Please review an order preview and confirm explicitly before placing an order."
                )
                stopped_reason = "CONSENT_REQUIRED_BLOCK"
                break

            if name not in allowed_names:
                trace.append(
                    ToolTraceEntry(
                        tool_name=name,
                        arguments={},
                        is_error=True,
                        error_code="TOOL_NOT_ALLOWED_IN_PHASE",
                        summary=f"Tool '{name}' is not permitted in phase {phase}.",
                    ).model_dump()
                )
                final_reply = "I can't run that action in the current step. Please clarify."
                stopped_reason = "PHASE_ALLOWLIST_BLOCK"
                break

            is_err, payload, entry = await self._call_tool_live(principal, name, args)
            trace.append(entry.model_dump())
            observations.append({"tool": name, "is_error": is_err, "result": payload})

            if not is_err:
                if name in _CART_READ_OR_MUTATE_TOOLS:
                    cart_snapshot = payload
                if name in _CART_MUTATION_TOOLS:
                    cart_mutated = True
                if name == "search_restaurants":
                    if int(payload.get("total_count", 0)) == 0:
                        cs = payload.get("conflict_summary")
                        if isinstance(cs, dict):
                            zero_match_summary = cs
                    else:
                        zero_match_summary = None
                last_err_sig = None
                repeated_err_count = 0
            else:
                sig = f"{name}:{entry.error_code}"
                if sig == last_err_sig:
                    repeated_err_count += 1
                else:
                    last_err_sig = sig
                    repeated_err_count = 1
                if repeated_err_count >= self._max_repeated_errors:
                    final_reply = (
                        f"Stopped after repeated error ({entry.error_code}). "
                        "Please adjust your request or choose a different option."
                    )
                    stopped_reason = "REPEATED_ERROR_GUARD"
                    break
        else:
            stopped_reason = "MAX_TOOL_CALLS_REACHED"

        # Produce a helpful grounded reply when stopped by step-limit or duplicate-call guards.
        if not final_reply and stopped_reason in (
            "MAX_TOOL_CALLS_REACHED",
            "DUPLICATE_TOOL_CALL_GUARD",
        ):
            if not isinstance(model, ScriptedModelAdapter):
                try:
                    synth = await asyncio.to_thread(
                        model.plan_next_step,
                        user_message=state["user_message"],
                        intent=merged,
                        profile=profile,
                        allowed_tools=[],
                        observations=observations,
                        phase=phase,
                    )
                    usage = usage.add(synth.usage)
                    if synth.reply:
                        final_reply = synth.reply
                except Exception:
                    pass
            if not final_reply:
                final_reply = (
                    "Reached the step limit for this turn. Here is what I checked so far."
                )

        items = _cart_items(cart_snapshot)
        if cart_mutated and items:
            return {
                "turn_tool_trace": trace,
                "turn_usage": usage.model_dump(),
                "turn_cart_snapshot": cart_snapshot,
                "turn_cart_mutated": True,
                "turn_stopped_reason": stopped_reason,
                "pending_confirmation_id": None,
                "pending_confirmation_total_inr": None,
                "pending_requires_high_value_approval": False,
                "pending_cart_version": None,
                "next_route": "preview",
            }

        if cart_mutated and not items:
            reply = final_reply or "Your cart is now empty."
            return {
                "phase": "DISCOVERY",
                "pending_question": None,
                "pending_confirmation_id": None,
                "pending_confirmation_total_inr": None,
                "pending_requires_high_value_approval": False,
                "pending_cart_version": None,
                "turn_reply": reply,
                "turn_tool_trace": trace,
                "turn_usage": usage.model_dump(),
                "turn_cart_snapshot": cart_snapshot,
                "turn_cart_mutated": True,
                "turn_stopped_reason": stopped_reason,
                "messages": self._append_assistant_msg(state, reply),
                "next_route": "end",
            }

        if zero_match_summary is not None:
            return {
                "turn_tool_trace": trace,
                "turn_usage": usage.model_dump(),
                "turn_cart_snapshot": cart_snapshot,
                "turn_zero_match_summary": zero_match_summary,
                "turn_stopped_reason": stopped_reason,
                "next_route": "clarify",
            }

        reply = final_reply or "What would you like to do next?"
        # Keep existing confirmation phase active only on non-mutating CART_EDIT turns
        # that do not ask a follow-up question; pivoting to DISCOVERY or asking a
        # follow-up question disarms any pending confirmation.
        asks_followup = reply.rstrip().endswith("?")
        out_phase: GeniePhase = phase
        conf_updates: dict[str, Any] = {}
        if (
            phase == "CART_EDIT"
            and state.get("pending_confirmation_id") is not None
            and not cart_mutated
            and items
            and not asks_followup
        ):
            out_phase = (
                "AWAITING_HIGH_VALUE_APPROVAL"
                if state.get("pending_requires_high_value_approval")
                else "AWAITING_CONFIRMATION"
            )
        elif phase == "DISCOVERY" or (phase == "CART_EDIT" and asks_followup):
            out_phase = "DISCOVERY"
            conf_updates = {
                "pending_confirmation_id": None,
                "pending_confirmation_total_inr": None,
                "pending_requires_high_value_approval": False,
                "pending_cart_version": None,
            }
        return {
            **conf_updates,
            "phase": out_phase,
            "pending_question": None,
            "turn_reply": reply,
            "turn_tool_trace": trace,
            "turn_usage": usage.model_dump(),
            "turn_cart_snapshot": cart_snapshot,
            "turn_stopped_reason": stopped_reason,
            "messages": self._append_assistant_msg(state, reply),
            "next_route": "end",
        }

    async def _preview_node(self, state: GenieGraphState) -> dict[str, Any]:
        principal = _require_principal()
        trace = list(state.get("turn_tool_trace") or [])
        cart_snapshot = state.get("turn_cart_snapshot")
        merged = MergedIntent.model_validate(state["merged_intent"] or {})
        stale_inv = bool(state.get("turn_stale_confirmation_invalidated", False))

        args: dict[str, Any] = {}
        if cart_snapshot and "cart_version" in cart_snapshot:
            args["expected_cart_version"] = int(cart_snapshot["cart_version"])
        if merged.budget_override_requested:
            args["budget_override_authorized"] = True

        is_err, payload, entry = await self._bridge.call_tool(principal, "preview_order", args)
        trace.append(entry.model_dump())

        if is_err:
            err = payload.get("error") or {}
            msg = str(err.get("message", "Could not preview your order."))
            code = str(err.get("code", "ERROR"))
            reply = f"I couldn't prepare your order preview ({code}): {msg}"
            return {
                "phase": "CLARIFY",
                "pending_question": reply,
                "pending_confirmation_id": None,
                "pending_confirmation_total_inr": None,
                "pending_requires_high_value_approval": False,
                "pending_cart_version": None,
                "turn_reply": reply,
                "turn_tool_trace": trace,
                "turn_preview_snapshot": None,
                "turn_stopped_reason": f"PREVIEW_BLOCKED:{code}",
                "messages": self._append_assistant_msg(state, reply),
            }

        conf_id = str(payload["confirmation_id"])
        total_inr = float((payload.get("pricing") or {}).get("total_inr", 0.0))
        req_hv = bool(payload.get("requires_high_value_approval", False))
        cart_ver = int(payload["cart_version"])
        reply = _format_preview_reply(payload, stale_invalidated=stale_inv)

        return {
            "phase": "AWAITING_CONFIRMATION",
            "pending_question": reply,
            "pending_confirmation_id": conf_id,
            "pending_confirmation_total_inr": total_inr,
            "pending_requires_high_value_approval": req_hv,
            "pending_cart_version": cart_ver,
            "turn_reply": reply,
            "turn_tool_trace": trace,
            "turn_preview_snapshot": _strip_confirmation_id(payload),
            "turn_stopped_reason": "AWAITING_CONFIRMATION",
            "messages": self._append_assistant_msg(state, reply),
        }

    async def _request_high_value_approval_node(self, state: GenieGraphState) -> dict[str, Any]:
        total = float(state.get("pending_confirmation_total_inr") or 0.0)
        reply = (
            f"This order totals INR {total:.2f}, which is above INR 2,000. "
            "No order has been placed yet. Please reply with explicit high-value approval "
            f"(e.g. 'approve {total:.2f}' or 'yes, approve') to place it."
        )
        return {
            "phase": "AWAITING_HIGH_VALUE_APPROVAL",
            "pending_question": reply,
            "turn_reply": reply,
            "turn_stopped_reason": "AWAITING_HIGH_VALUE_APPROVAL",
            "messages": self._append_assistant_msg(state, reply),
        }

    async def _place_order_node(self, state: GenieGraphState) -> dict[str, Any]:
        principal = _require_principal()
        trace = list(state.get("turn_tool_trace") or [])
        conf_id = state.get("pending_confirmation_id")
        if not conf_id:
            reply = "There is no active order preview to confirm. Let me prepare one first."
            return {
                "phase": "CLARIFY",
                "pending_question": reply,
                "turn_reply": reply,
                "turn_stopped_reason": "MISSING_CONFIRMATION",
                "messages": self._append_assistant_msg(state, reply),
            }

        idem_key = f"{state['thread_id']}:{state['turn_id']}:place"
        is_err, payload, entry = await self._bridge.call_tool(
            principal,
            "place_order",
            {"confirmation_id": conf_id, "idempotency_key": idem_key},
        )
        trace.append(entry.model_dump())

        if is_err:
            err = payload.get("error") or {}
            code = str(err.get("code", "ERROR"))
            msg = str(err.get("message", "Could not place order."))
            if code == "HIGH_VALUE_APPROVAL_REQUIRED":
                total = float(state.get("pending_confirmation_total_inr") or 0.0)
                reply = (
                    f"This order totals INR {total:.2f} (above INR 2,000) and requires explicit "
                    "second approval before placement."
                )
                return {
                    "phase": "AWAITING_HIGH_VALUE_APPROVAL",
                    "pending_question": reply,
                    "turn_reply": reply,
                    "turn_tool_trace": trace,
                    "turn_stopped_reason": "AWAITING_HIGH_VALUE_APPROVAL",
                    "messages": self._append_assistant_msg(state, reply),
                }
            reply = f"I couldn't place your order ({code}): {msg}"
            return {
                "phase": "CLARIFY",
                "pending_question": reply,
                "pending_confirmation_id": None,
                "pending_confirmation_total_inr": None,
                "pending_requires_high_value_approval": False,
                "pending_cart_version": None,
                "turn_reply": reply,
                "turn_tool_trace": trace,
                "turn_stopped_reason": f"PLACE_BLOCKED:{code}",
                "messages": self._append_assistant_msg(state, reply),
            }

        order_id = str(payload["order_id"])
        order_num = str(payload.get("order_number", order_id))
        status = str(payload.get("status", "PLACED"))
        total = float((payload.get("pricing") or {}).get("total_inr", 0.0))
        notice = str(payload.get("simulation_notice", ""))

        c_err, fresh_cart, cart_trace = await self._bridge.call_tool(principal, "view_cart", {})
        trace.append(cart_trace.model_dump())

        reply = f"Order {order_num} is {status} (INR {total:.2f}). {notice}".strip()
        return {
            "phase": "POST_ORDER",
            "pending_question": None,
            "pending_confirmation_id": None,
            "pending_confirmation_total_inr": None,
            "pending_requires_high_value_approval": False,
            "pending_cart_version": None,
            "last_order_id": order_id,
            "turn_reply": reply,
            "turn_tool_trace": trace,
            "turn_order_snapshot": payload,
            "turn_cart_snapshot": fresh_cart if not c_err else state.get("turn_cart_snapshot"),
            "turn_stopped_reason": "ORDER_PLACED",
            "messages": self._append_assistant_msg(state, reply),
        }

    async def _approve_and_place_node(self, state: GenieGraphState) -> dict[str, Any]:
        principal = _require_principal()
        trace = list(state.get("turn_tool_trace") or [])
        conf_id = state.get("pending_confirmation_id")
        total_inr = state.get("pending_confirmation_total_inr")

        if not conf_id or total_inr is None:
            reply = "There is no active high-value preview waiting for approval."
            return {
                "phase": "CLARIFY",
                "pending_question": reply,
                "turn_reply": reply,
                "turn_stopped_reason": "MISSING_CONFIRMATION",
                "messages": self._append_assistant_msg(state, reply),
            }

        hv_err, hv_payload, hv_trace = await self._bridge.call_tool(
            principal,
            "approve_high_value_order",
            {"confirmation_id": conf_id, "acknowledged_total_inr": float(total_inr)},
        )
        trace.append(hv_trace.model_dump())
        if hv_err:
            err = hv_payload.get("error") or {}
            code = str(err.get("code", "ERROR"))
            msg = str(err.get("message", "High-value approval failed."))
            reply = f"High-value approval failed ({code}): {msg}"
            return {
                "phase": "CLARIFY",
                "pending_question": reply,
                "pending_confirmation_id": None,
                "pending_confirmation_total_inr": None,
                "pending_requires_high_value_approval": False,
                "pending_cart_version": None,
                "turn_reply": reply,
                "turn_tool_trace": trace,
                "turn_stopped_reason": f"HIGH_VALUE_APPROVAL_FAILED:{code}",
                "messages": self._append_assistant_msg(state, reply),
            }

        updated_state: GenieGraphState = dict(state)  # type: ignore[assignment]
        updated_state["turn_tool_trace"] = trace
        return await self._place_order_node(updated_state)

    async def _post_order_node(self, state: GenieGraphState) -> dict[str, Any]:
        principal = _require_principal()
        trace = list(state.get("turn_tool_trace") or [])
        merged = MergedIntent.model_validate(state["merged_intent"] or {})
        order_id = state.get("last_order_id")

        if not order_id:
            reply = "I don't have a recent order on this thread. Which order ID should I check?"
            return {
                "phase": "CLARIFY",
                "pending_question": reply,
                "turn_reply": reply,
                "turn_tool_trace": trace,
                "turn_stopped_reason": "MISSING_ORDER_ID",
                "messages": self._append_assistant_msg(state, reply),
            }

        if merged.action == "cancel":
            is_err, payload, entry = await self._bridge.call_tool(
                principal,
                "cancel_order",
                {"order_id": order_id, "reason": "User requested cancellation via Genie"},
            )
        else:
            is_err, payload, entry = await self._bridge.call_tool(
                principal,
                "track_order",
                {"order_id": order_id},
            )
        trace.append(entry.model_dump())

        if is_err:
            err = payload.get("error") or {}
            code = str(err.get("code", "ERROR"))
            msg = str(err.get("message", "Order action failed."))
            reply = f"Couldn't update order ({code}): {msg}"
            return {
                "phase": "POST_ORDER",
                "pending_question": None,
                "turn_reply": reply,
                "turn_tool_trace": trace,
                "turn_stopped_reason": f"POST_ORDER_ERROR:{code}",
                "messages": self._append_assistant_msg(state, reply),
            }

        order_num = str(payload.get("order_number", order_id))
        status = str(payload.get("status", ""))
        reply = (
            f"Order {order_num} has been cancelled (status: {status})."
            if merged.action == "cancel"
            else f"Order {order_num} is currently {status}."
        )
        return {
            "phase": "POST_ORDER",
            "pending_question": None,
            "turn_reply": reply,
            "turn_tool_trace": trace,
            "turn_order_snapshot": payload,
            "turn_stopped_reason": "COMPLETED",
            "messages": self._append_assistant_msg(state, reply),
        }

    async def _decline_node(self, state: GenieGraphState) -> dict[str, Any]:
        reply = (
            "Okay, I haven't placed the order. Your cart is saved whenever you'd like to "
            "confirm or make changes."
        )
        return {
            "phase": "DISCOVERY",
            "pending_question": None,
            "pending_confirmation_id": None,
            "pending_confirmation_total_inr": None,
            "pending_requires_high_value_approval": False,
            "pending_cart_version": None,
            "turn_reply": reply,
            "turn_stopped_reason": "USER_DECLINED",
            "messages": self._append_assistant_msg(state, reply),
        }

    async def _clarify_node(self, state: GenieGraphState) -> dict[str, Any]:
        cleared_conf: dict[str, Any] = {
            "pending_confirmation_id": None,
            "pending_confirmation_total_inr": None,
            "pending_requires_high_value_approval": False,
            "pending_cart_version": None,
        }
        if state.get("turn_reply"):
            return {**cleared_conf, "phase": "CLARIFY"}

        merged = MergedIntent.model_validate(state["merged_intent"] or {})
        items = _cart_items(state.get("turn_cart_snapshot"))
        zero_summary = state.get("turn_zero_match_summary")

        updates: dict[str, Any] = {}
        if zero_summary is not None:
            reply = _format_conflict_summary(zero_summary)
            # Clear stale discovery filters so the next turn starts cleanly while preserving
            # hard dietary/allergen constraints.
            cleared_intent = merged.model_copy(
                update={
                    "query": None,
                    "cuisine": None,
                    "dish_reference": None,
                    "restaurant_reference": None,
                }
            )
            updates["merged_intent"] = cleared_intent.model_dump()
        elif merged.action == "edit_cart" and len(items) == 0:
            reply = "Your cart is empty right now. Which dish or restaurant would you like to add?"
        elif merged.action == "edit_cart" and len(items) > 1:
            listed = ", ".join(
                f"{int(i.get('quantity', 1))}x {i.get('name', i.get('dish_id', 'item'))}"
                for i in items
            )
            reply = f"You have multiple items in your cart ({listed}). Which one should I update?"
        elif merged.action == "confirm" and len(items) == 0:
            reply = "Your cart is empty, so there is nothing to confirm yet. What would you like?"
        elif merged.action in ("track", "cancel") and not state.get("last_order_id"):
            reply = "Which order ID would you like me to check or cancel?"
        else:
            profile_budget = (state.get("profile_snapshot") or {}).get("default_budget_inr")
            if profile_budget is not None:
                reply = (
                    "What dish or cuisine are you in the mood for? "
                    f"(I'll keep it within your {_fmt_inr(float(profile_budget))} budget — "
                    "or just say 'anything' for mealtime & weather picks.)"
                )
            else:
                reply = (
                    "What dish or cuisine are you in the mood for, "
                    "and do you have a budget or ETA in mind?"
                )

        return {
            **updates,
            **cleared_conf,
            "phase": "CLARIFY",
            "pending_question": reply,
            "turn_reply": reply,
            "turn_stopped_reason": "CLARIFICATION_REQUIRED",
            "messages": self._append_assistant_msg(state, reply),
        }

    async def run_turn(
        self,
        *,
        principal: Principal,
        thread_id: str,
        user_message: str,
        turn_id: str | None = None,
        event_queue: asyncio.Queue[tuple[str, dict[str, Any]]] | None = None,
    ) -> GenieTurnResult:
        resolved_turn_id = turn_id or f"turn_{uuid.uuid4().hex[:12]}"
        token = _active_principal.set(principal)
        q_token = _active_sse_queue.set(event_queue)
        model_id = self._get_model().model_id
        with traced_span(
            "genie.turn",
            span_type="AGENT",
            inputs={
                "thread_id": thread_id,
                "turn_id": resolved_turn_id,
                "user_message": user_message,
            },
            attributes={
                "agent_mode": "hybrid",
                "prompt_version": PROMPT_VERSION,
                "model_id": model_id,
            },
        ) as span:
            update_trace_metadata(
                session_id=thread_id,
                user_id=principal.user_id,
                tags={"agent_mode": "hybrid", "prompt_version": PROMPT_VERSION},
                model_id=model_id,
            )
            try:
                final_state = await self._graph.ainvoke(
                    {
                        "thread_id": thread_id,
                        "turn_id": resolved_turn_id,
                        "user_message": user_message,
                    },
                    config={"configurable": {"thread_id": thread_id}},
                )
            finally:
                _active_sse_queue.reset(q_token)
                _active_principal.reset(token)

            intent = MergedIntent.model_validate(final_state.get("merged_intent") or {})
            trace = [
                ToolTraceEntry.model_validate(item)
                for item in (final_state.get("turn_tool_trace") or [])
            ]
            usage = TokenUsage.model_validate(final_state.get("turn_usage") or {})
            phase_out = final_state.get("phase", "DISCOVERY")
            stopped_reason = str(final_state.get("turn_stopped_reason", "COMPLETED"))
            span.set_attributes(
                {
                    "phase_out": phase_out,
                    "stopped_reason": stopped_reason,
                    "tool_count": len(trace),
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "estimated_cost_usd": usage.estimated_cost_usd,
                }
            )
            span.set_outputs(
                {
                    "phase": phase_out,
                    "stopped_reason": stopped_reason,
                    "tool_count": len(trace),
                    "has_pending_confirmation": (
                        final_state.get("pending_confirmation_id") is not None
                    ),
                    "last_order_id": final_state.get("last_order_id"),
                }
            )

        return GenieTurnResult(
            thread_id=thread_id,
            turn_id=resolved_turn_id,
            phase=phase_out,
            reply=str(final_state.get("turn_reply", "")),
            pending_question=final_state.get("pending_question"),
            last_order_id=final_state.get("last_order_id"),
            has_pending_confirmation=final_state.get("pending_confirmation_id") is not None,
            pending_confirmation_total_inr=final_state.get("pending_confirmation_total_inr"),
            requires_high_value_approval=bool(
                final_state.get("pending_requires_high_value_approval", False)
            ),
            intent=intent,
            tool_trace=trace,
            cart_snapshot=final_state.get("turn_cart_snapshot"),
            preview_snapshot=final_state.get("turn_preview_snapshot"),
            order_snapshot=final_state.get("turn_order_snapshot"),
            usage=usage,
            stopped_reason=stopped_reason,
            trace_id=get_last_trace_id(),
        )

    async def get_thread_state(self, thread_id: str) -> dict[str, Any]:
        snapshot = await self._graph.aget_state(
            config={"configurable": {"thread_id": thread_id}}
        )
        values = dict(snapshot.values) if snapshot and snapshot.values else {}
        return {
            "thread_id": thread_id,
            "phase": values.get("phase", "INTAKE"),
            "pending_question": values.get("pending_question"),
            "last_order_id": values.get("last_order_id"),
            "has_pending_confirmation": values.get("pending_confirmation_id") is not None,
            "pending_confirmation_total_inr": values.get("pending_confirmation_total_inr"),
            "requires_high_value_approval": bool(
                values.get("pending_requires_high_value_approval", False)
            ),
            "messages": list(values.get("messages") or []),
        }
