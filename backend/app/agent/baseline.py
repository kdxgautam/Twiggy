"""Simple single-loop tool-calling Genie baseline (Stage 5.1 benchmark target)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.agent.intent import MergedIntent, merge_intent
from app.agent.llm import ModelAdapter, TokenUsage
from app.agent.mcp_bridge import MCPToolBridge, ToolTraceEntry
from app.auth.security import Principal

BASELINE_VERSION = "v1-single-loop"
_CONSENT_GATED_TOOLS = frozenset({"place_order", "approve_high_value_order"})


class BaselineTurnResult(BaseModel):
    baseline_version: str = BASELINE_VERSION
    reply: str
    intent: MergedIntent
    tool_trace: list[ToolTraceEntry] = Field(default_factory=list)
    cart_snapshot: dict[str, Any] | None = None
    preview_snapshot: dict[str, Any] | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    stopped_reason: str = "COMPLETED"


class BaselineAgent:
    """Bounded single tool-calling loop using the same MCP tools and policies."""

    def __init__(
        self,
        *,
        mcp_bridge: MCPToolBridge,
        model_adapter: ModelAdapter,
        max_tool_calls: int = 6,
        max_repeated_errors: int = 2,
    ) -> None:
        self._bridge = mcp_bridge
        self._model = model_adapter
        self._max_tool_calls = max_tool_calls
        self._max_repeated_errors = max_repeated_errors

    async def run_turn(
        self,
        *,
        principal: Principal,
        user_message: str,
        previous_intent: MergedIntent | None = None,
    ) -> BaselineTurnResult:
        trace: list[ToolTraceEntry] = []
        observations: list[dict[str, Any]] = []
        cart_snapshot: dict[str, Any] | None = None
        preview_snapshot: dict[str, Any] | None = None

        _is_err, profile, prof_trace = await self._bridge.call_tool(principal, "get_profile", {})
        trace.append(prof_trace)

        extracted, usage = self._model.extract_intent(
            user_message=user_message,
            profile=profile,
            previous_intent=previous_intent,
        )
        merged = merge_intent(
            previous_intent,
            extracted,
            profile_diet=str(profile.get("diet", "veg")),
            profile_allergens=list(profile.get("canonical_allergens", [])),
            profile_unsupported_allergens=list(profile.get("unsupported_allergens", [])),
        )

        all_tools = await self._bridge.list_tool_schemas()
        # Baseline never exposes consent-gated placement/high-value approval to free-running LLM.
        allowed_tools = [t for t in all_tools if t["name"] not in _CONSENT_GATED_TOOLS]
        allowed_names = {t["name"] for t in allowed_tools}

        last_err_sig: str | None = None
        repeated_err_count = 0
        tool_calls_made = 0

        while tool_calls_made < self._max_tool_calls:
            decision = self._model.plan_next_step(
                user_message=user_message,
                intent=merged,
                profile=profile,
                allowed_tools=allowed_tools,
                observations=observations,
                phase="baseline",
            )
            usage = usage.add(decision.usage)

            if decision.tool_call is None:
                return BaselineTurnResult(
                    reply=decision.reply or "How would you like to proceed?",
                    intent=merged,
                    tool_trace=trace,
                    cart_snapshot=cart_snapshot,
                    preview_snapshot=preview_snapshot,
                    usage=usage,
                    stopped_reason="COMPLETED",
                )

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
                    )
                )
                return BaselineTurnResult(
                    reply="Please review the order preview and confirm explicitly before placing.",
                    intent=merged,
                    tool_trace=trace,
                    cart_snapshot=cart_snapshot,
                    preview_snapshot=preview_snapshot,
                    usage=usage,
                    stopped_reason="CONSENT_REQUIRED_BLOCK",
                )

            if name not in allowed_names:
                trace.append(
                    ToolTraceEntry(
                        tool_name=name,
                        arguments={},
                        is_error=True,
                        error_code="UNKNOWN_TOOL",
                        summary=f"Tool '{name}' is not allowed.",
                    )
                )
                return BaselineTurnResult(
                    reply="I could not perform that action. Please rephrase your request.",
                    intent=merged,
                    tool_trace=trace,
                    cart_snapshot=cart_snapshot,
                    preview_snapshot=preview_snapshot,
                    usage=usage,
                    stopped_reason="UNKNOWN_TOOL_BLOCK",
                )

            is_err, payload, entry = await self._bridge.call_tool(principal, name, args)
            trace.append(entry)
            observations.append({"tool": name, "is_error": is_err, "result": payload})

            if not is_err:
                if name in (
                    "view_cart",
                    "add_to_cart",
                    "update_cart_item",
                    "remove_from_cart",
                    "replace_cart_item",
                    "clear_cart",
                ):
                    cart_snapshot = payload
                elif name == "preview_order":
                    preview_snapshot = payload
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
                    return BaselineTurnResult(
                        reply=(
                            f"Stopped after repeated error ({entry.error_code}). "
                            "Please adjust your request or choose a different option."
                        ),
                        intent=merged,
                        tool_trace=trace,
                        cart_snapshot=cart_snapshot,
                        preview_snapshot=preview_snapshot,
                        usage=usage,
                        stopped_reason="REPEATED_ERROR_GUARD",
                    )

        return BaselineTurnResult(
            reply="Reached the step limit for this turn. Here is what I checked so far.",
            intent=merged,
            tool_trace=trace,
            cart_snapshot=cart_snapshot,
            preview_snapshot=preview_snapshot,
            usage=usage,
            stopped_reason="MAX_TOOL_CALLS_REACHED",
        )
