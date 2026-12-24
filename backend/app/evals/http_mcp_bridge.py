"""Real TCP Streamable HTTP MCP bridge for end-to-end evaluation harness runs."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.agent.mcp_bridge import (
    ToolTraceEntry,
    _sanitize_arguments,
    _summarize_result,
)
from app.auth.security import Principal
from app.observability.tracing import get_trace_propagation_headers, traced_span


class HttpMCPToolBridge:
    """Invokes the real remote /mcp Streamable HTTP endpoint using official MCP client."""

    def __init__(
        self,
        *,
        mcp_url: str,
        token_resolver: Callable[[uuid.UUID], str],
        timeout_seconds: float = 30.0,
    ) -> None:
        self._mcp_url = mcp_url
        self._token_resolver = token_resolver
        self._timeout_seconds = timeout_seconds
        self._cached_schemas: list[dict[str, Any]] | None = None
        self._schema_token: str | None = None

    def set_schema_token(self, token: str) -> None:
        self._schema_token = token

    async def list_tool_schemas(self) -> list[dict[str, Any]]:
        if self._cached_schemas is not None:
            return self._cached_schemas
        if not self._schema_token:
            raise RuntimeError("HttpMCPToolBridge requires a token before list_tool_schemas().")
        async with (
            httpx.AsyncClient(
                headers={"Authorization": f"Bearer {self._schema_token}"},
                timeout=self._timeout_seconds,
                follow_redirects=False,
            ) as http_client,
            streamable_http_client(
                self._mcp_url, http_client=http_client
            ) as (read_stream, write_stream, _),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            listed = await session.list_tools()
            self._cached_schemas = [
                {
                    "name": t.name,
                    "description": t.description or "",
                    "inputSchema": t.inputSchema,
                    "annotations": t.annotations.model_dump() if t.annotations else {},
                }
                for t in listed.tools
            ]
            return self._cached_schemas

    async def call_tool(
        self,
        principal: Principal,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> tuple[bool, dict[str, Any], ToolTraceEntry]:
        args = dict(arguments or {})
        safe_args = _sanitize_arguments(args)
        token = self._token_resolver(principal.user_id)
        t0 = time.perf_counter()
        with traced_span(
            f"mcp.http_client.{tool_name}",
            span_type="TOOL",
            inputs={"tool_name": tool_name, "arguments": safe_args},
            attributes={"tool_name": tool_name, "transport": "http_mcp"},
        ) as span:
            req_headers = {"Authorization": f"Bearer {token}", **get_trace_propagation_headers()}
            try:
                async with (
                    httpx.AsyncClient(
                        headers=req_headers,
                        timeout=self._timeout_seconds,
                        follow_redirects=False,
                    ) as http_client,
                    streamable_http_client(
                        self._mcp_url, http_client=http_client
                    ) as (read_stream, write_stream, _),
                    ClientSession(read_stream, write_stream) as session,
                ):
                    await session.initialize()
                    result = await session.call_tool(tool_name, args)
            except Exception as exc:
                duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                msg = f"HTTP MCP call '{tool_name}' failed: {type(exc).__name__}"
                err_payload: dict[str, Any] = {
                    "error": {
                        "code": "MCP_TRANSPORT_ERROR",
                        "message": msg,
                        "retryable": False,
                        "details": {},
                    }
                }
                trace = ToolTraceEntry(
                    tool_name=tool_name,
                    arguments=safe_args,
                    is_error=True,
                    error_code="MCP_TRANSPORT_ERROR",
                    summary=msg,
                    duration_ms=duration_ms,
                )
                span.set_attributes(
                    {
                        "is_error": True,
                        "error_code": "MCP_TRANSPORT_ERROR",
                        "duration_ms": duration_ms,
                    }
                )
                span.set_outputs({"is_error": True, "error_code": "MCP_TRANSPORT_ERROR"})
                return True, err_payload, trace

            duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            is_error = bool(result.isError)
            if result.structuredContent is not None:
                payload = dict(result.structuredContent)
            elif result.content:
                first_text = getattr(result.content[0], "text", "{}")
                payload = dict(json.loads(first_text))
            else:
                payload = {}

            err_code = (
                str(payload.get("error", {}).get("code"))
                if is_error
                and isinstance(payload.get("error"), dict)
                and payload["error"].get("code")
                else None
            )
            trace = ToolTraceEntry(
                tool_name=tool_name,
                arguments=safe_args,
                is_error=is_error,
                error_code=err_code,
                summary=_summarize_result(tool_name, is_error, payload),
                duration_ms=duration_ms,
            )
            span.set_attributes(
                {
                    "is_error": is_error,
                    "error_code": err_code or "",
                    "duration_ms": duration_ms,
                }
            )
            span.set_outputs(
                {"is_error": is_error, "error_code": err_code, "summary": trace.summary}
            )
            return is_error, payload, trace
