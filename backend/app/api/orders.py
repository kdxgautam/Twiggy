"""Authenticated order listing, tracking, and cancellation REST routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app.auth.dependencies import get_authenticated_principal
from app.auth.security import Principal
from app.clock import Clock
from app.commerce.order_service import cancel_order, list_orders, track_order
from app.db.session import get_db
from app.events.order_stream import order_event_stream, parse_after_sequence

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


@router.get("/{order_id}/events")
def stream_order_events(
    order_id: str,
    request: Request,
    after_sequence: int | None = Query(default=None, ge=0),
    poll_interval_ms: int = Query(default=1000, ge=50, le=5000),
    once: bool = Query(default=False),
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StreamingResponse:
    clock: Clock = request.app.state.clock
    # Perform synchronous ownership/404 check before starting SSE response.
    track_order(db, user_id=principal.user_id, clock=clock, order_id=order_id)
    after_seq = parse_after_sequence(after_sequence, request.headers.get("last-event-id"))
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    return StreamingResponse(
        order_event_stream(
            session_factory=session_factory,
            user_id=principal.user_id,
            order_id=order_id,
            clock=clock,
            request=request,
            after_seq=after_seq,
            poll_interval_ms=poll_interval_ms,
            once=once,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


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
