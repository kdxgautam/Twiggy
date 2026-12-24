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

import contextvars
import uuid
from collections.abc import Callable, Coroutine
from typing import Any, Literal, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import StateNode
from pydantic import BaseModel, Field

from app.agent.intent import MergedIntent, merge_intent
from app.agent.llm import PROMPT_VERSION, ModelAdapter, TokenUsage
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

# Keep Principal strictly in request-scoped contextvars — never in graph state or checkpoints.
_active_principal: contextvars.ContextVar[Principal | None] = contextvars.ContextVar(
    "genie_active_principal", default=None
)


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


def _format_conflict_summary(zero_summary: dict[str, Any]) -> str:
    hard = zero_summary.get("hard_constraints_preserved") or {}
    city = hard.get("city", "your city")
    diet = hard.get("effective_diet", "your diet")
    allergens = hard.get("effective_excluded_allergens") or []
    allergen_note = (
        f", excluding {', '.join(str(a) for a in allergens)}" if allergens else ""
    )
    alts = zero_summary.get("negotiable_alternatives") or []
    alt_parts: list[str] = []
    for alt in alts[:2]:
        relax = str(alt.get("relaxation", "")).replace("RELAX_", "").replace("_", " ").lower()
        count = int(alt.get("matching_dish_count", 0))
        samples = alt.get("sample_dishes") or []
        sample_txt = ", ".join(
            f"{s.get('dish_name')} (INR {s.get('price_inr')})" for s in samples[:2]
        )
        if relax and count > 0:
            detail = f": e.g., {sample_txt}" if sample_txt else ""
            alt_parts.append(f"relaxing {relax} ({count} options{detail})")
    alt_sentence = (
        f" Safe alternatives without relaxing hard rules include {'; '.join(alt_parts)}."
        if alt_parts
        else ""
    )
    return (
        f"I couldn't find an eligible match in {city} while keeping your dietary and allergen "
        f"rules ({diet}{allergen_note}, open restaurants only).{alt_sentence} "
        "Would you like to adjust a soft preference like budget, ETA, cuisine, or spice level?"
    )


def _format_preview_reply(
    preview: dict[str, Any], *, stale_invalidated: bool = False
) -> str:
    rest_name = str((preview.get("restaurant") or {}).get("name", "the restaurant"))
    items = preview.get("items") or []
    item_summary = ", ".join(
        f"{int(i.get('quantity', 1))}x {i.get('name', i.get('dish_id', 'item'))}" for i in items
    )
    total = float((preview.get("pricing") or {}).get("total_inr", 0.0))
    eta = int((preview.get("eta") or {}).get("estimated_eta_minutes", 0))
    hv = bool(preview.get("requires_high_value_approval", False))
    prefix = (
        "Your cart changed since the previous preview, so I refreshed it without placing "
        "an order. "
        if stale_invalidated
        else ""
    )
    if hv:
        return (
            f"{prefix}Order preview ready from {rest_name}: {item_summary}. "
            f"Total: INR {total:.2f}, ETA: {eta} min. "
            "Because this total is above INR 2,000, reply 'yes' to review and then give a "
            "second explicit high-value approval before placement."
        )
    return (
        f"{prefix}Order preview ready from {rest_name}: {item_summary}. "
        f"Total: INR {total:.2f}, ETA: {eta} min. "
        "Please confirm with 'yes' to place this simulated order, or tell me what to change."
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
        extracted, usage = self._get_model().extract_intent(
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
            if pending_conf_id is not None and pending_hv:
                next_route = "approve_and_place"
            elif items:
                next_route = "preview"
            else:
                next_route = "clarify"
        elif action == "confirm":
            if prev_phase == "AWAITING_CONFIRMATION" and pending_conf_id is not None:
                next_route = "request_high_value_approval" if pending_hv else "place_order"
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
        tool_calls_made = 0
        final_reply = ""
        stopped_reason = "COMPLETED"

        model = self._get_model()
        while tool_calls_made < self._max_tool_calls:
            decision = model.plan_next_step(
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

            is_err, payload, entry = await self._bridge.call_tool(principal, name, args)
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
            final_reply = "Reached the step limit for this turn. Here is what I checked so far."
            stopped_reason = "MAX_TOOL_CALLS_REACHED"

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
        # Keep existing confirmation phase active if the turn did not mutate the cart.
        out_phase: GeniePhase = phase
        if state.get("pending_confirmation_id") is not None and not cart_mutated and items:
            out_phase = (
                "AWAITING_HIGH_VALUE_APPROVAL"
                if state.get("pending_requires_high_value_approval")
                else "AWAITING_CONFIRMATION"
            )
        return {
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
        prev_phase: GeniePhase = state.get("phase", "DISCOVERY")
        reply = (
            "Okay, I haven't placed the order. Your cart is saved whenever you'd like to "
            "confirm or make changes."
        )
        return {
            "phase": prev_phase,
            "pending_question": None,
            "turn_reply": reply,
            "turn_stopped_reason": "USER_DECLINED",
            "messages": self._append_assistant_msg(state, reply),
        }

    async def _clarify_node(self, state: GenieGraphState) -> dict[str, Any]:
        if state.get("turn_reply"):
            return {"phase": "CLARIFY"}

        merged = MergedIntent.model_validate(state["merged_intent"] or {})
        items = _cart_items(state.get("turn_cart_snapshot"))
        zero_summary = state.get("turn_zero_match_summary")

        if zero_summary is not None:
            reply = _format_conflict_summary(zero_summary)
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
            reply = (
                "Could you tell me what dish or cuisine you're in the mood for, "
                "along with any budget or ETA limit?"
            )

        return {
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
    ) -> GenieTurnResult:
        resolved_turn_id = turn_id or f"turn_{uuid.uuid4().hex[:12]}"
        token = _active_principal.set(principal)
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
