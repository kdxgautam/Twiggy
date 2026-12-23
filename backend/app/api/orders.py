"""Authenticated order listing, tracking, and cancellation REST routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.dependencies import get_authenticated_principal
from app.auth.security import Principal
from app.clock import Clock
from app.commerce.order_service import cancel_order, list_orders, track_order
from app.db.session import get_db

router = APIRouter(prefix="/api/orders", tags=["orders"])


class CancelOrderRequest(BaseModel):
    reason: str | None = None


@router.get("")
def get_orders(
    request: Request,
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    clock: Clock = request.app.state.clock
    return list_orders(db, user_id=principal.user_id, clock=clock, limit=limit, offset=offset)


@router.get("/{order_id}")
def get_order(
    order_id: str,
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    clock: Clock = request.app.state.clock
    return track_order(db, user_id=principal.user_id, clock=clock, order_id=order_id)


@router.post("/{order_id}/cancel")
def post_cancel_order(
    order_id: str,
    request: Request,
    payload: CancelOrderRequest | None = None,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    clock: Clock = request.app.state.clock
    reason = payload.reason if payload is not None else None
    return cancel_order(
        db,
        user_id=principal.user_id,
        clock=clock,
        order_id=order_id,
        reason=reason,
    )
