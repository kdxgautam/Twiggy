"""FastAPI authentication dependencies with strict audience and scope checks."""

from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.auth.security import (
    AUD_MCP,
    AUD_WEB,
    SCOPE_MCP,
    SCOPE_WEB,
    Principal,
    decode_access_token,
)
from app.clock import Clock
from app.config import Settings
from app.db.models import User
from app.db.session import get_db
from app.errors import AppError


def _extract_bearer_token(request: Request) -> str:
    auth_header = request.headers.get("Authorization")
    if not auth_header:
        raise AppError("UNAUTHENTICATED", "Missing Authorization header.", status_code=401)
    parts = auth_header.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AppError("UNAUTHENTICATED", "Invalid Authorization header format.", status_code=401)
    return parts[1].strip()


def _resolve_principal(
    request: Request,
    db: Session,
    *,
    required_audience: str | None = None,
    required_scope: str | None = None,
) -> Principal:
    token = _extract_bearer_token(request)
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    principal = decode_access_token(
        token,
        settings=settings,
        clock=clock,
        required_audience=required_audience,
    )
    if required_scope is not None and required_scope not in principal.scopes:
        raise AppError(
            "FORBIDDEN",
            "Insufficient token scope for this operation.",
            status_code=403,
        )
    user = db.get(User, principal.user_id)
    if user is None:
        raise AppError("UNAUTHENTICATED", "User not found.", status_code=401)
    return principal


def get_authenticated_principal(
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> Principal:
    return _resolve_principal(request, db)


def get_web_principal(
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> Principal:
    token = _extract_bearer_token(request)
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    principal = decode_access_token(token, settings=settings, clock=clock)
    if AUD_WEB not in principal.audiences or SCOPE_WEB not in principal.scopes:
        raise AppError(
            "FORBIDDEN",
            "Web user scope is required to modify profile settings.",
            status_code=403,
        )
    user = db.get(User, principal.user_id)
    if user is None:
        raise AppError("UNAUTHENTICATED", "User not found.", status_code=401)
    return principal


def get_mcp_principal(
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> Principal:
    return _resolve_principal(
        request,
        db,
        required_audience=AUD_MCP,
        required_scope=SCOPE_MCP,
    )
