"""Per-request authenticated principal context for MCP tool execution."""

from __future__ import annotations

from contextvars import ContextVar, Token

from app.auth.security import Principal
from app.errors import AppError

_current_mcp_principal: ContextVar[Principal | None] = ContextVar(
    "current_mcp_principal", default=None
)


def set_mcp_principal(principal: Principal) -> Token[Principal | None]:
    return _current_mcp_principal.set(principal)


def reset_mcp_principal(token: Token[Principal | None]) -> None:
    _current_mcp_principal.reset(token)


def require_mcp_principal() -> Principal:
    principal = _current_mcp_principal.get()
    if principal is None:
        raise AppError("UNAUTHENTICATED", "Missing authenticated MCP principal.", status_code=401)
    return principal
