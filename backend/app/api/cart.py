"""Authenticated cart REST endpoints backed by shared cart service and policy engine."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.dependencies import get_authenticated_principal
from app.auth.security import Principal
from app.clock import Clock
from app.commerce.cart_service import (
    add_to_cart,
    clear_cart,
    remove_from_cart,
    replace_cart_item,
    update_cart_item,
    view_cart,
)
from app.config import Settings
from app.db.session import get_db

router = APIRouter(prefix="/api/cart", tags=["cart"])


class AddCartItemRequest(BaseModel):
    dish_id: str
    quantity: int = 1
    replace_cart: bool = False
    expected_cart_version: int | None = None
    max_total_inr: int | None = None
    max_eta_minutes: int | None = None
    budget_override_authorized: bool = False
    idempotency_key: str | None = None


class UpdateCartItemRequest(BaseModel):
    quantity: int
    expected_cart_version: int | None = None
    budget_override_authorized: bool = False
    idempotency_key: str | None = None


class ReplaceCartItemRequest(BaseModel):
    old_dish_id: str
    new_dish_id: str
    quantity: int | None = None
    replace_restaurant: bool = False
    expected_cart_version: int | None = None
    budget_override_authorized: bool = False
    idempotency_key: str | None = None


class ClearCartRequest(BaseModel):
    expected_cart_version: int | None = None


@router.get("")
def get_cart(
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return view_cart(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=settings.availability_mode,
    )


@router.post("/items")
def post_cart_item(
    payload: AddCartItemRequest,
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return add_to_cart(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=settings.availability_mode,
        dish_id=payload.dish_id,
        quantity=payload.quantity,
        replace_cart=payload.replace_cart,
        expected_cart_version=payload.expected_cart_version,
        max_total_inr=payload.max_total_inr,
        max_eta_minutes=payload.max_eta_minutes,
        budget_override_authorized=payload.budget_override_authorized,
        idempotency_key=payload.idempotency_key,
    )


@router.patch("/items/{dish_id}")
def patch_cart_item(
    dish_id: str,
    payload: UpdateCartItemRequest,
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return update_cart_item(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=settings.availability_mode,
        dish_id=dish_id,
        quantity=payload.quantity,
        expected_cart_version=payload.expected_cart_version,
        budget_override_authorized=payload.budget_override_authorized,
        idempotency_key=payload.idempotency_key,
    )


@router.delete("/items/{dish_id}")
def delete_cart_item(
    dish_id: str,
    request: Request,
    expected_cart_version: int | None = Query(default=None),
    idempotency_key: str | None = Query(default=None),
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return remove_from_cart(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=settings.availability_mode,
        dish_id=dish_id,
        expected_cart_version=expected_cart_version,
        idempotency_key=idempotency_key,
    )


@router.post("/items/replace")
def post_replace_cart_item(
    payload: ReplaceCartItemRequest,
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return replace_cart_item(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=settings.availability_mode,
        old_dish_id=payload.old_dish_id,
        new_dish_id=payload.new_dish_id,
        quantity=payload.quantity,
        replace_restaurant=payload.replace_restaurant,
        expected_cart_version=payload.expected_cart_version,
        budget_override_authorized=payload.budget_override_authorized,
        idempotency_key=payload.idempotency_key,
    )


@router.post("/clear")
def post_clear_cart(
    payload: ClearCartRequest | None = None,
    request: Request = None,  # type: ignore[assignment]
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    expected = payload.expected_cart_version if payload is not None else None
    return clear_cart(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=settings.availability_mode,
        expected_cart_version=expected,
    )
