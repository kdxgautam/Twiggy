"""ASGI middleware enforcing Bearer JWT auth and body limits on /mcp."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

from sqlalchemy.orm import Session, sessionmaker
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.auth.security import AUD_MCP, SCOPE_MCP, decode_access_token
from app.clock import Clock
from app.config import Settings
from app.db.models import User
from app.errors import AppError
from app.mcp.context import reset_mcp_principal, set_mcp_principal
from app.observability.tracing import restore_trace_context_from_headers

MAX_MCP_BODY_BYTES = 262_144


async def _send_json_error(
    send: Callable[[Message], Awaitable[None]],
    error: AppError,
) -> None:
    body = json.dumps(error.to_payload()).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    await send({"type": "http.response.start", "status": error.status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def _extract_bearer(headers: list[tuple[bytes, bytes]]) -> str:
    raw_value: str | None = None
    for name, value in headers:
        if name.lower() == b"authorization":
            raw_value = value.decode("latin-1")
            break
    if not raw_value:
        raise AppError("UNAUTHENTICATED", "Missing Authorization header.", status_code=401)
    parts = raw_value.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AppError("UNAUTHENTICATED", "Invalid Authorization header format.", status_code=401)
    return parts[1].strip()


class MCPAuthMiddleware:
    """Authenticate every HTTP request to /mcp and normalize path to '/'."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        settings: Settings,
        clock: Clock,
        session_factory: sessionmaker[Session],
        max_body_bytes: int = MAX_MCP_BODY_BYTES,
    ) -> None:
        self.app = app
        self.settings = settings
        self.clock = clock
        self.session_factory = session_factory
        self.max_body_bytes = max_body_bytes

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers: list[tuple[bytes, bytes]] = scope.get("headers", [])
        # Reject oversized Content-Length before reading body.
        for name, value in headers:
            if name.lower() == b"content-length":
                try:
                    if int(value) > self.max_body_bytes:
                        await _send_json_error(
                            send,
                            AppError(
                                "VALIDATION_ERROR",
                                f"MCP request body exceeds {self.max_body_bytes} bytes.",
                                status_code=413,
                            ),
                        )
                        return
                except ValueError:
                    await _send_json_error(
                        send,
                        AppError("VALIDATION_ERROR", "Invalid Content-Length.", status_code=400),
                    )
                    return

        try:
            token = _extract_bearer(headers)
            principal = decode_access_token(
                token,
                settings=self.settings,
                clock=self.clock,
                required_audience=AUD_MCP,
            )
            if SCOPE_MCP not in principal.scopes:
                raise AppError(
                    "FORBIDDEN",
                    "Insufficient token scope for MCP endpoint.",
                    status_code=403,
                )
            with self.session_factory() as db:
                if db.get(User, principal.user_id) is None:
                    raise AppError("UNAUTHENTICATED", "User not found.", status_code=401)
        except AppError as exc:
            await _send_json_error(send, exc)
            return

        # Buffer check protects against chunked requests missing Content-Length.
        body_chunks: list[bytes] = []
        total_bytes = 0
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            total_bytes += len(chunk)
            if total_bytes > self.max_body_bytes:
                await _send_json_error(
                    send,
                    AppError(
                        "VALIDATION_ERROR",
                        f"MCP request body exceeds {self.max_body_bytes} bytes.",
                        status_code=413,
                    ),
                )
                return
            body_chunks.append(chunk)
            more_body = bool(message.get("more_body", False))

        full_body = b"".join(body_chunks)
        body_sent = False

        async def replay_receive() -> Message:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": full_body, "more_body": False}
            return await receive()

        # Route both /mcp and /mcp/ directly to FastMCP mounted at '/' without 307 redirect.
        patched_scope = dict(scope)
        patched_scope["path"] = "/"
        patched_scope["raw_path"] = b"/"
        patched_scope["root_path"] = ""

        header_map = {
            name.decode("latin-1").lower(): value.decode("latin-1") for name, value in headers
        }
        ctx_token = set_mcp_principal(principal)
        try:
            with restore_trace_context_from_headers(header_map):
                await self.app(patched_scope, replay_receive, send)
        finally:
            reset_mcp_principal(ctx_token)
