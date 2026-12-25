"""Group order REST endpoints (host JWT-authenticated + public share-token guest routes)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.dependencies import get_authenticated_principal
from app.auth.rate_limit import SlidingWindowRateLimiter
from app.auth.security import Principal
from app.clock import Clock
from app.commerce.group_order_service import (
    add_group_item,
    create_group_session,
    get_active_group_session,
    get_public_group_session,
    remove_group_item,
    set_group_session_lock,
)
from app.config import Settings
from app.db.session import get_db
from app.errors import AppError

router = APIRouter(prefix="/api/group-orders", tags=["group-orders"])


class CreateGroupOrderRequest(BaseModel):
    restaurant_id: str | None = None
    ttl_minutes: int = Field(default=60, ge=5, le=180)


class LockGroupOrderRequest(BaseModel):
    locked: bool = True


class AddGroupItemRequest(BaseModel):
    participant_name: str
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=10)


def _enforce_guest_rate_limit(request: Request, clock: Clock) -> None:
    limiter: SlidingWindowRateLimiter | None = getattr(
        request.app.state, "group_rate_limiter", None
    )
    if limiter is None:
        return
    client_ip = request.client.host if request.client else "unknown"
    allowed, retry_after = limiter.allow(f"group:{client_ip}", clock)
    if not allowed:
        raise AppError(
            "RATE_LIMITED",
            f"Too many group order requests. Retry in {retry_after}s.",
            status_code=429,
            retryable=True,
        )


@router.post("")
def post_create_group_order(
    payload: CreateGroupOrderRequest,
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return create_group_session(
        db,
        host_user_id=principal.user_id,
        clock=clock,
        availability_mode=settings.availability_mode,
        restaurant_id=payload.restaurant_id,
        ttl_minutes=payload.ttl_minutes,
    )


@router.get("/active")
def get_my_active_group_order(
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    clock: Clock = request.app.state.clock
    session = get_active_group_session(db, host_user_id=principal.user_id, clock=clock)
    return {"session": session}


@router.post("/{session_id}/lock")
def post_lock_group_order(
    session_id: uuid.UUID,
    payload: LockGroupOrderRequest,
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    clock: Clock = request.app.state.clock
    return set_group_session_lock(
        db,
        host_user_id=principal.user_id,
        session_id=session_id,
        locked=payload.locked,
        clock=clock,
    )


@router.get("/share/{share_token}")
def get_shared_group_order(
    share_token: str,
    request: Request,
    x_group_participant_token: str | None = Header(default=None),
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return get_public_group_session(
        db,
        share_token=share_token,
        participant_token=x_group_participant_token,
        clock=clock,
        availability_mode=settings.availability_mode,
    )


@router.post("/share/{share_token}/items")
def post_shared_group_item(
    share_token: str,
    payload: AddGroupItemRequest,
    request: Request,
    x_group_participant_token: str | None = Header(default=None),
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    _enforce_guest_rate_limit(request, clock)
    return add_group_item(
        db,
        share_token=share_token,
        participant_name=payload.participant_name,
        dish_id=payload.dish_id,
        quantity=payload.quantity,
        participant_token=x_group_participant_token,
        clock=clock,
        availability_mode=settings.availability_mode,
    )


@router.delete("/share/{share_token}/items/{entry_id}")
def delete_shared_group_item(
    share_token: str,
    entry_id: uuid.UUID,
    request: Request,
    x_group_participant_token: str | None = Header(default=None),
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    _enforce_guest_rate_limit(request, clock)
    return remove_group_item(
        db,
        share_token=share_token,
        entry_id=entry_id,
        participant_token=x_group_participant_token,
        clock=clock,
        availability_mode=settings.availability_mode,
    )
