"""Authenticated checkout confirmation and order placement REST routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.dependencies import get_authenticated_principal
from app.auth.security import Principal
from app.clock import Clock
from app.commerce.checkout_service import (
    approve_high_value_order,
    place_order,
    preview_order,
)
from app.config import Settings
from app.db.session import get_db

router = APIRouter(prefix="/api", tags=["checkout"])


class PreviewOrderRequest(BaseModel):
    expected_cart_version: int | None = None
    max_total_inr: int | None = None
    max_eta_minutes: int | None = None
    budget_override_authorized: bool = False


class ApproveHighValueRequest(BaseModel):
    confirmation_id: str
    acknowledged_total_inr: float


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    idempotency_key: str | None = None


@router.post("/checkout/preview")
def post_preview_order(
    request: Request,
    payload: PreviewOrderRequest | None = None,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    req = payload or PreviewOrderRequest()
    return preview_order(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=settings.availability_mode,
        expected_cart_version=req.expected_cart_version,
        max_total_inr=req.max_total_inr,
        max_eta_minutes=req.max_eta_minutes,
        budget_override_authorized=req.budget_override_authorized,
    )


@router.post("/checkout/approve-high-value")
def post_approve_high_value(
    payload: ApproveHighValueRequest,
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return approve_high_value_order(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=settings.availability_mode,
        confirmation_id=payload.confirmation_id,
        acknowledged_total_inr=payload.acknowledged_total_inr,
        approved_via="REST_API",
    )


@router.post("/orders", status_code=201)
def post_place_order(
    payload: PlaceOrderRequest,
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return place_order(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=settings.availability_mode,
        confirmation_id=payload.confirmation_id,
        idempotency_key=payload.idempotency_key,
    )
