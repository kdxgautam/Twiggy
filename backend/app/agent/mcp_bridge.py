"""In-process bridge invoking the exact registered FastMCP tool contracts.

Routes Genie agent calls through the same MCP tool schemas, validation, and
domain services as external MCP clients without storing bearer tokens in state
or incurring loopback HTTP latency.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult
from pydantic import BaseModel, Field

from app.auth.security import Principal
from app.errors import AppError
from app.mcp.context import reset_mcp_principal, set_mcp_principal

_SENSITIVE_ARG_KEYS = frozenset({"confirmation_id", "token", "password", "authorization"})


class ToolTraceEntry(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    is_error: bool = False
    error_code: str | None = None
    summary: str = ""


def _sanitize_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    sanitized: dict[str, Any] = {}
    for k, v in arguments.items():
        if k.lower() in _SENSITIVE_ARG_KEYS and isinstance(v, str):
            sanitized[k] = "<redacted>"
        else:
            sanitized[k] = v
    return sanitized


def _summarize_result(tool_name: str, is_error: bool, payload: dict[str, Any]) -> str:
    if is_error:
        err = payload.get("error", {})
        return f"{err.get('code', 'ERROR')}: {err.get('message', '')}".strip()
    if tool_name == "search_restaurants":
        return f"Found {payload.get('total_count', 0)} matching restaurant(s)."
    if tool_name == "get_menu":
        return f"Loaded {payload.get('total_count', 0)} menu item(s)."
    if tool_name in (
        "add_to_cart",
        "update_cart_item",
        "remove_from_cart",
        "replace_cart_item",
        "clear_cart",
        "view_cart",
    ):
        items = payload.get("items", [])
        total = payload.get("pricing", {}).get("total_inr", 0)
        return f"Cart v{payload.get('cart_version', '?')}: {len(items)} item(s), total INR {total}."
    if tool_name == "preview_order":
        total = payload.get("pricing", {}).get("total_inr", 0)
        hv = payload.get("requires_high_value_approval", False)
        return f"Preview created (INR {total}, high_value_approval={hv})."
    if tool_name in ("place_order", "track_order", "cancel_order"):
        ref = payload.get("order_number", payload.get("order_id", ""))
        return f"Order {ref}: {payload.get('status', '')}."
    if tool_name == "approve_high_value_order":
        return f"High-value approval recorded (INR {payload.get('total_inr', 0)})."
    if tool_name == "get_profile":
        return f"Profile diet={payload.get('diet', '')}."
    return "OK"


class MCPToolBridge:
    def __init__(self, mcp_server: FastMCP) -> None:
        self._mcp_server = mcp_server

    async def list_tool_schemas(self) -> list[dict[str, Any]]:
        tools = await self._mcp_server.list_tools()
        return [
            {
                "name": t.name,
                "description": t.description or "",
                "inputSchema": t.inputSchema,
                "annotations": t.annotations.model_dump() if t.annotations else {},
            }
            for t in tools
        ]

    async def call_tool(
        self,
        principal: Principal,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> tuple[bool, dict[str, Any], ToolTraceEntry]:
        args = dict(arguments or {})
        safe_args = _sanitize_arguments(args)
        ctx_token = set_mcp_principal(principal)
        try:
            raw_result = await self._mcp_server._tool_manager.call_tool(
                tool_name,
                args,
                context=None,
                convert_result=False,
            )
        except AppError as exc:
            payload = exc.to_payload()
            trace = ToolTraceEntry(
                tool_name=tool_name,
                arguments=safe_args,
                is_error=True,
                error_code=exc.code,
                summary=_summarize_result(tool_name, True, payload),
            )
            return True, payload, trace
        except Exception as exc:
            payload = AppError(
                "VALIDATION_ERROR",
                f"Tool '{tool_name}' failed: {type(exc).__name__}",
                status_code=400,
            ).to_payload()
            trace = ToolTraceEntry(
                tool_name=tool_name,
                arguments=safe_args,
                is_error=True,
                error_code="VALIDATION_ERROR",
                summary=payload["error"]["message"],
            )
            return True, payload, trace
        finally:
            reset_mcp_principal(ctx_token)

        if isinstance(raw_result, CallToolResult):
            is_error = bool(raw_result.isError)
            if raw_result.structuredContent is not None:
                payload = dict(raw_result.structuredContent)
            elif raw_result.content:
                first_text = getattr(raw_result.content[0], "text", "{}")
                payload = dict(json.loads(first_text))
            else:
                payload = {}
        elif isinstance(raw_result, dict):
            is_error = False
            payload = dict(raw_result)
        else:
            is_error = False
            payload = {"result": raw_result}

        err_code = payload.get("error", {}).get("code") if is_error else None
        trace = ToolTraceEntry(
            tool_name=tool_name,
            arguments=safe_args,
            is_error=is_error,
            error_code=str(err_code) if err_code is not None else None,
            summary=_summarize_result(tool_name, is_error, payload),
        )
        return is_error, payload, trace
