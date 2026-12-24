"""Server-enforced checkout confirmation, high-value approval, and atomic placement."""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalogue.eligibility import ALLERGEN_DISCLAIMER
from app.catalogue.service import AvailabilityMode
from app.clock import Clock
from app.commerce.cart_service import (
    _check_cart_version,
    _get_or_create_active_cart,
    _load_cart_items_map,
    _load_dishes_with_allergens,
    _load_user_context,
    _merge_hard_int_cap,
    invalidate_cart_confirmations,
)
from app.commerce.idempotency import (
    compute_request_hash,
    lookup_idempotency,
    store_idempotency,
)
from app.commerce.policy import evaluate_basket_policy
from app.db.models import (
    Address,
    AuditEvent,
    Cart,
    CheckoutConfirmation,
    Dish,
    Order,
    OrderEvent,
    OrderItem,
    Profile,
    Restaurant,
)
from app.errors import AppError
from app.observability.tracing import traced_span

CONFIRMATION_TTL_SECONDS = 300
SIMULATION_NOTICE = "Simulated order only — no real payment or delivery."


def _mint_confirmation_token() -> tuple[str, str]:
    raw_token = f"conf_{secrets.token_urlsafe(32)}"
    return raw_token, _hash_confirmation_token(raw_token)


def _hash_confirmation_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _generate_order_number() -> str:
    return f"TWG-{secrets.token_hex(4).upper()}"


def compute_cart_hash(
    *,
    user_id: uuid.UUID,
    cart_id: uuid.UUID,
    cart_version: int,
    restaurant_id: str,
    address_id: uuid.UUID,
    profile_version: int,
    items: list[tuple[Dish, list[str], int]],
    subtotal_paise: int,
    delivery_fee_paise: int,
    tax_paise: int,
    total_paise: int,
    effective_diet: str,
    effective_excluded_allergens: list[str],
    budget_override_applied: bool,
) -> str:
    canonical_items = sorted(
        (
            {
                "dish_id": dish.id,
                "quantity": qty,
                "unit_price_paise": dish.price_paise,
            }
            for dish, _allergens, qty in items
        ),
        key=lambda row: str(row["dish_id"]),
    )
    payload = {
        "user_id": str(user_id),
        "cart_id": str(cart_id),
        "cart_version": cart_version,
        "restaurant_id": restaurant_id,
        "address_id": str(address_id),
        "profile_version": profile_version,
        "items": canonical_items,
        "subtotal_paise": subtotal_paise,
        "delivery_fee_paise": delivery_fee_paise,
        "tax_paise": tax_paise,
        "total_paise": total_paise,
        "effective_diet": effective_diet,
        "effective_excluded_allergens": sorted(effective_excluded_allergens),
        "budget_override_applied": budget_override_applied,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def preview_order(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    expected_cart_version: int | None = None,
    max_total_inr: int | None = None,
    max_eta_minutes: int | None = None,
    budget_override_authorized: bool = False,
) -> dict[str, Any]:
    with traced_span(
        "commerce.checkout.preview_order",
        span_type="CHAIN",
        attributes={"availability_mode": availability_mode},
    ) as span:
        try:
            res = _preview_order_impl(
                db,
                user_id=user_id,
                clock=clock,
                availability_mode=availability_mode,
                expected_cart_version=expected_cart_version,
                max_total_inr=max_total_inr,
                max_eta_minutes=max_eta_minutes,
                budget_override_authorized=budget_override_authorized,
            )
            pricing = res.get("pricing") or {}
            span.set_attributes(
                {
                    "confirmation_status": str(res.get("status", "PREVIEWED")),
                    "total_inr": pricing.get("total_inr", 0),
                    "requires_high_value_approval": bool(
                        res.get("requires_high_value_approval", False)
                    ),
                }
            )
            span.set_outputs(
                {
                    "status": res.get("status"),
                    "total_inr": pricing.get("total_inr", 0),
                    "requires_high_value_approval": bool(
                        res.get("requires_high_value_approval", False)
                    ),
                }
            )
            return res
        except AppError as exc:
            span.set_attributes({"error_code": exc.code})
            span.set_outputs({"error_code": exc.code})
            raise


def _preview_order_impl(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    expected_cart_version: int | None = None,
    max_total_inr: int | None = None,
    max_eta_minutes: int | None = None,
    budget_override_authorized: bool = False,
) -> dict[str, Any]:
    now = clock.now()
    try:
        profile, address = _load_user_context(db, user_id, lock_profile=True)
        cart = _get_or_create_active_cart(db, user_id, now, for_update=True)
        _check_cart_version(cart, expected_cart_version)

        items_map = _load_cart_items_map(db, cart.id)
        if not items_map or cart.restaurant_id is None:
            raise AppError("EMPTY_CART", "Cart is empty.", status_code=409)

        restaurant = db.get(Restaurant, cart.restaurant_id)
        if restaurant is None:
            raise AppError("NOT_FOUND", "Restaurant not found.", status_code=404)

        dish_map = _load_dishes_with_allergens(db, list(items_map.keys()))
        basket_tuples = [
            (dish_map[d_id][0], dish_map[d_id][1], item.quantity)
            for d_id, item in sorted(items_map.items())
        ]

        eff_max_total_paise = _merge_hard_int_cap(
            cart.explicit_max_total_paise,
            max_total_inr * 100 if max_total_inr is not None else None,
        )
        eff_max_eta = _merge_hard_int_cap(cart.explicit_max_eta_minutes, max_eta_minutes)
        eff_override = cart.budget_override_authorized or budget_override_authorized

        evaluation = evaluate_basket_policy(
            profile=profile,
            address=address,
            restaurant=restaurant,
            basket_items=basket_tuples,
            clock=clock,
            availability_mode=availability_mode,
            explicit_diet=cart.explicit_diet,
            explicit_excluded_allergens=cart.explicit_excluded_allergens,
            explicit_max_total_paise=eff_max_total_paise,
            explicit_max_eta_minutes=eff_max_eta,
            budget_override_authorized=eff_override,
        )

        budget_override_applied = bool(
            profile.default_budget_paise is not None
            and evaluation.pricing.total_paise > profile.default_budget_paise
        )
        cart_hash = compute_cart_hash(
            user_id=user_id,
            cart_id=cart.id,
            cart_version=cart.version,
            restaurant_id=restaurant.id,
            address_id=address.id,
            profile_version=profile.profile_version,
            items=basket_tuples,
            subtotal_paise=evaluation.pricing.subtotal_paise,
            delivery_fee_paise=evaluation.pricing.delivery_fee_paise,
            tax_paise=evaluation.pricing.tax_paise,
            total_paise=evaluation.pricing.total_paise,
            effective_diet=evaluation.effective_diet,
            effective_excluded_allergens=evaluation.effective_excluded_allergens,
            budget_override_applied=budget_override_applied,
        )

        # Persist tightened caps/override so subsequent validation respects them.
        cart.explicit_max_total_paise = eff_max_total_paise
        cart.explicit_max_eta_minutes = eff_max_eta
        cart.budget_override_authorized = eff_override

        # Supersede any prior active confirmation on this cart.
        invalidate_cart_confirmations(db, cart.id, reason="SUPERSEDED_BY_NEW_PREVIEW")

        raw_token, token_hash = _mint_confirmation_token()
        expires_at = now + timedelta(seconds=CONFIRMATION_TTL_SECONDS)
        conf = CheckoutConfirmation(
            confirmation_token_hash=token_hash,
            user_id=user_id,
            cart_id=cart.id,
            cart_version=cart.version,
            cart_hash=cart_hash,
            profile_version=profile.profile_version,
            restaurant_id=restaurant.id,
            address_id=address.id,
            subtotal_paise=evaluation.pricing.subtotal_paise,
            delivery_fee_paise=evaluation.pricing.delivery_fee_paise,
            tax_paise=evaluation.pricing.tax_paise,
            total_paise=evaluation.pricing.total_paise,
            eta_minutes=evaluation.eta_minutes,
            budget_override_applied=budget_override_applied,
            requires_high_value_approval=evaluation.requires_high_value_approval,
            status="PREVIEWED",
            expires_at=expires_at,
            created_at=now,
        )
        db.add(conf)
        db.flush()

        # Never store the raw confirmation_id token in audit_events.
        db.add(
            AuditEvent(
                user_id=user_id,
                actor_type="USER",
                event_type="CHECKOUT_PREVIEWED",
                entity_type="checkout_confirmation",
                entity_id=str(conf.id),
                payload={
                    "cart_id": str(cart.id),
                    "cart_version": cart.version,
                    "restaurant_id": restaurant.id,
                    "total_paise": evaluation.pricing.total_paise,
                    "requires_high_value_approval": evaluation.requires_high_value_approval,
                    "budget_override_applied": budget_override_applied,
                },
                created_at=now,
            )
        )
        db.commit()

        next_step = (
            "CALL_APPROVE_HIGH_VALUE_ORDER_THEN_PLACE_ORDER"
            if evaluation.requires_high_value_approval
            else "CALL_PLACE_ORDER_AFTER_USER_YES"
        )
        return {
            "confirmation_id": raw_token,
            "status": "PREVIEWED",
            "expires_at": expires_at.isoformat(),
            "cart_version": cart.version,
            "cart_hash": cart_hash,
            "restaurant": {
                "id": restaurant.id,
                "name": restaurant.name,
                "city": restaurant.city,
                "open_hours": restaurant.open_hours,
            },
            "items": [
                {
                    "dish_id": dish.id,
                    "name": dish.name,
                    "quantity": qty,
                    "unit_price_inr": dish.price_paise / 100.0,
                    "line_total_inr": (dish.price_paise * qty) / 100.0,
                    "allergens": allergens,
                }
                for dish, allergens, qty in basket_tuples
            ],
            "pricing": {
                "subtotal_inr": evaluation.pricing.subtotal_paise / 100.0,
                "delivery_fee_inr": evaluation.pricing.delivery_fee_paise / 100.0,
                "tax_inr": evaluation.pricing.tax_paise / 100.0,
                "total_inr": evaluation.pricing.total_paise / 100.0,
            },
            "eta": {
                "prep_minutes": evaluation.prep_minutes,
                "travel_minutes": evaluation.travel_minutes,
                "estimated_eta_minutes": evaluation.eta_minutes,
                "distance_km": round(evaluation.distance_km, 2),
                "using_city_centroid": evaluation.using_city_centroid,
            },
            "delivery_address": {
                "city": address.city,
                "address_line": address.address_line,
                "using_city_centroid": address.is_synthetic_centroid,
            },
            "requires_high_value_approval": evaluation.requires_high_value_approval,
            "next_step": next_step,
            "allergen_disclaimer": ALLERGEN_DISCLAIMER,
        }
    except Exception:
        db.rollback()
        raise


def _lock_confirmation_bundle(
    db: Session,
    *,
    confirmation_id: str,
    user_id: uuid.UUID,
) -> tuple[CheckoutConfirmation, Cart, Profile, Address]:
    """Acquire locks in deterministic order: confirmation -> cart -> profile."""
    if not confirmation_id or not confirmation_id.strip():
        raise AppError("CONFIRMATION_INVALID", "Missing confirmation_id.", status_code=400)
    token_hash = _hash_confirmation_token(confirmation_id.strip())
    conf = db.execute(
        select(CheckoutConfirmation)
        .where(CheckoutConfirmation.confirmation_token_hash == token_hash)
        .with_for_update()
    ).scalar_one_or_none()
    if conf is None or conf.user_id != user_id:
        raise AppError(
            "CONFIRMATION_INVALID",
            "Confirmation ID is invalid or does not belong to this user.",
            status_code=409,
        )

    cart = db.execute(
        select(Cart).where(Cart.id == conf.cart_id).with_for_update()
    ).scalar_one_or_none()
    if cart is None:
        raise AppError("CONFIRMATION_INVALID", "Associated cart not found.", status_code=409)

    profile = db.execute(
        select(Profile).where(Profile.user_id == user_id).with_for_update()
    ).scalar_one_or_none()
    if profile is None:
        raise AppError("NOT_FOUND", "Profile not found.", status_code=404)

    address = db.get(Address, conf.address_id)
    if address is None or address.user_id != user_id:
        raise AppError("CONFIRMATION_INVALID", "Associated address not found.", status_code=409)
    return conf, cart, profile, address


def _revalidate_live_snapshot(
    db: Session,
    *,
    conf: CheckoutConfirmation,
    cart: Cart,
    profile: Profile,
    address: Address,
    clock: Clock,
    availability_mode: AvailabilityMode,
) -> tuple[Restaurant, list[tuple[Dish, list[str], int]], Any]:
    if cart.status != "ACTIVE" or cart.version != conf.cart_version:
        conf.status = "INVALIDATED"
        conf.invalidated_reason = "CART_CHANGED"
        db.commit()
        raise AppError(
            "CONFIRMATION_INVALID",
            "Cart has changed since preview. Please generate a new preview.",
            status_code=409,
        )
    if profile.profile_version != conf.profile_version:
        conf.status = "INVALIDATED"
        conf.invalidated_reason = "PROFILE_CHANGED"
        db.commit()
        raise AppError(
            "CONFIRMATION_INVALID",
            "Profile has changed since preview. Please generate a new preview.",
            status_code=409,
        )

    restaurant = db.get(Restaurant, conf.restaurant_id)
    if restaurant is None:
        conf.status = "INVALIDATED"
        conf.invalidated_reason = "RESTAURANT_MISSING"
        db.commit()
        raise AppError("CONFIRMATION_INVALID", "Restaurant no longer exists.", status_code=409)

    items_map = _load_cart_items_map(db, cart.id)
    if not items_map:
        conf.status = "INVALIDATED"
        conf.invalidated_reason = "CART_EMPTY"
        db.commit()
        raise AppError("EMPTY_CART", "Cart is empty.", status_code=409)

    dish_map = _load_dishes_with_allergens(db, list(items_map.keys()))
    basket_tuples = [
        (dish_map[d_id][0], dish_map[d_id][1], item.quantity)
        for d_id, item in sorted(items_map.items())
    ]

    evaluation = evaluate_basket_policy(
        profile=profile,
        address=address,
        restaurant=restaurant,
        basket_items=basket_tuples,
        clock=clock,
        availability_mode=availability_mode,
        explicit_diet=cart.explicit_diet,
        explicit_excluded_allergens=cart.explicit_excluded_allergens,
        explicit_max_total_paise=cart.explicit_max_total_paise,
        explicit_max_eta_minutes=cart.explicit_max_eta_minutes,
        budget_override_authorized=conf.budget_override_applied or cart.budget_override_authorized,
    )

    live_hash = compute_cart_hash(
        user_id=conf.user_id,
        cart_id=cart.id,
        cart_version=cart.version,
        restaurant_id=restaurant.id,
        address_id=address.id,
        profile_version=profile.profile_version,
        items=basket_tuples,
        subtotal_paise=evaluation.pricing.subtotal_paise,
        delivery_fee_paise=evaluation.pricing.delivery_fee_paise,
        tax_paise=evaluation.pricing.tax_paise,
        total_paise=evaluation.pricing.total_paise,
        effective_diet=evaluation.effective_diet,
        effective_excluded_allergens=evaluation.effective_excluded_allergens,
        budget_override_applied=conf.budget_override_applied,
    )
    if live_hash != conf.cart_hash:
        conf.status = "INVALIDATED"
        conf.invalidated_reason = "CART_HASH_MISMATCH"
        db.commit()
        raise AppError(
            "CONFIRMATION_INVALID",
            "Catalogue prices or basket details changed since preview. Please preview again.",
            status_code=409,
        )
    return restaurant, basket_tuples, evaluation


def approve_high_value_order(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    confirmation_id: str,
    acknowledged_total_inr: float,
    approved_via: str = "API",
) -> dict[str, Any]:
    with traced_span(
        "commerce.checkout.approve_high_value_order",
        span_type="CHAIN",
        attributes={"approved_via": approved_via, "acknowledged_total_inr": acknowledged_total_inr},
    ) as span:
        try:
            res = _approve_high_value_order_impl(
                db,
                user_id=user_id,
                clock=clock,
                availability_mode=availability_mode,
                confirmation_id=confirmation_id,
                acknowledged_total_inr=acknowledged_total_inr,
                approved_via=approved_via,
            )
            span.set_attributes(
                {
                    "confirmation_status": str(res.get("status", "HIGH_VALUE_APPROVED")),
                    "total_inr": res.get("total_inr", 0),
                }
            )
            span.set_outputs({"status": res.get("status"), "total_inr": res.get("total_inr", 0)})
            return res
        except AppError as exc:
            span.set_attributes({"error_code": exc.code})
            span.set_outputs({"error_code": exc.code})
            raise


def _approve_high_value_order_impl(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    confirmation_id: str,
    acknowledged_total_inr: float,
    approved_via: str = "API",
) -> dict[str, Any]:
    now = clock.now()
    try:
        conf, cart, profile, address = _lock_confirmation_bundle(
            db, confirmation_id=confirmation_id, user_id=user_id
        )
        if conf.status == "CONSUMED":
            raise AppError(
                "CONFIRMATION_CONSUMED",
                "Confirmation has already been used.",
                status_code=409,
            )
        if conf.status == "INVALIDATED":
            raise AppError(
                "CONFIRMATION_INVALID",
                "Confirmation is no longer valid. Please preview again.",
                status_code=409,
            )
        if conf.status == "EXPIRED" or now >= conf.expires_at:
            conf.status = "EXPIRED"
            db.commit()
            raise AppError(
                "CONFIRMATION_EXPIRED",
                "Confirmation has expired. Please preview again.",
                status_code=409,
            )
        if not conf.requires_high_value_approval:
            raise AppError(
                "VALIDATION_ERROR",
                "High-value approval is only required for orders strictly above INR 2,000.",
                status_code=422,
            )

        _revalidate_live_snapshot(
            db,
            conf=conf,
            cart=cart,
            profile=profile,
            address=address,
            clock=clock,
            availability_mode=availability_mode,
        )

        acknowledged_paise = round(acknowledged_total_inr * 100)
        if acknowledged_paise != conf.total_paise:
            raise AppError(
                "APPROVAL_AMOUNT_MISMATCH",
                "Acknowledged total does not match authoritative confirmation total.",
                status_code=409,
                details={
                    "expected_total_inr": conf.total_paise / 100.0,
                    "acknowledged_total_inr": acknowledged_total_inr,
                },
            )

        if conf.status != "HIGH_VALUE_APPROVED":
            conf.status = "HIGH_VALUE_APPROVED"
            conf.high_value_approved_at = now
            conf.high_value_approved_via = approved_via
            db.add(
                AuditEvent(
                    user_id=user_id,
                    actor_type="USER",
                    event_type="HIGH_VALUE_APPROVED",
                    entity_type="checkout_confirmation",
                    entity_id=str(conf.id),
                    payload={
                        "total_paise": conf.total_paise,
                        "approved_via": approved_via,
                    },
                    created_at=now,
                )
            )
            db.commit()

        assert conf.high_value_approved_at is not None
        return {
            "confirmation_id": confirmation_id,
            "status": "HIGH_VALUE_APPROVED",
            "total_inr": conf.total_paise / 100.0,
            "expires_at": conf.expires_at.isoformat(),
            "high_value_approved_at": conf.high_value_approved_at.isoformat(),
            "next_step": "CALL_PLACE_ORDER",
        }
    except AppError:
        if db.in_transaction():
            db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def place_order(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    confirmation_id: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    with traced_span(
        "commerce.checkout.place_order",
        span_type="CHAIN",
        attributes={"has_idempotency_key": bool(idempotency_key)},
    ) as span:
        try:
            res = _place_order_impl(
                db,
                user_id=user_id,
                clock=clock,
                availability_mode=availability_mode,
                confirmation_id=confirmation_id,
                idempotency_key=idempotency_key,
            )
            pricing = res.get("pricing") or {}
            span.set_attributes(
                {
                    "confirmation_status": "CONSUMED",
                    "order_status": str(res.get("status", "PLACED")),
                    "total_inr": pricing.get("total_inr", 0),
                }
            )
            span.set_outputs(
                {
                    "order_number": res.get("order_number"),
                    "status": res.get("status"),
                    "total_inr": pricing.get("total_inr", 0),
                }
            )
            return res
        except AppError as exc:
            span.set_attributes({"error_code": exc.code})
            span.set_outputs({"error_code": exc.code})
            raise


def _place_order_impl(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    confirmation_id: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    now = clock.now()
    req_hash = compute_request_hash(
        {"confirmation_token_hash": _hash_confirmation_token(confirmation_id.strip())}
    )
    try:
        cached = lookup_idempotency(
            db,
            user_id=user_id,
            operation="place_order",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            now=now,
        )
        if cached is not None:
            return cached

        conf, cart, profile, address = _lock_confirmation_bundle(
            db, confirmation_id=confirmation_id, user_id=user_id
        )
        if conf.status == "CONSUMED":
            raise AppError(
                "CONFIRMATION_CONSUMED",
                "This confirmation ID has already been consumed.",
                status_code=409,
            )
        if conf.status == "INVALIDATED":
            raise AppError(
                "CONFIRMATION_INVALID",
                "This confirmation ID is no longer valid. Please preview again.",
                status_code=409,
            )
        if conf.status == "EXPIRED" or now >= conf.expires_at:
            conf.status = "EXPIRED"
            db.commit()
            raise AppError(
                "CONFIRMATION_EXPIRED",
                "This confirmation ID has expired. Please preview again.",
                status_code=409,
            )
        if conf.requires_high_value_approval and conf.status != "HIGH_VALUE_APPROVED":
            raise AppError(
                "HIGH_VALUE_APPROVAL_REQUIRED",
                "Orders strictly above INR 2,000 require explicit second approval "
                "via approve_high_value_order before placement.",
                status_code=409,
                details={
                    "total_inr": conf.total_paise / 100.0,
                    "next_step": "CALL_APPROVE_HIGH_VALUE_ORDER",
                },
            )

        restaurant, basket_tuples, evaluation = _revalidate_live_snapshot(
            db,
            conf=conf,
            cart=cart,
            profile=profile,
            address=address,
            clock=clock,
            availability_mode=availability_mode,
        )

        # Atomic consumption + order creation + cart conversion.
        conf.status = "CONSUMED"
        conf.consumed_at = now

        order = Order(
            order_number=_generate_order_number(),
            user_id=user_id,
            restaurant_id=restaurant.id,
            confirmation_id=conf.id,
            status="PLACED",
            subtotal_paise=evaluation.pricing.subtotal_paise,
            delivery_fee_paise=evaluation.pricing.delivery_fee_paise,
            tax_paise=evaluation.pricing.tax_paise,
            total_paise=evaluation.pricing.total_paise,
            prep_minutes=evaluation.prep_minutes,
            travel_minutes=evaluation.travel_minutes,
            eta_minutes=evaluation.eta_minutes,
            address_snapshot={
                "city": address.city,
                "address_line": address.address_line,
                "lat": address.lat,
                "lng": address.lng,
                "using_city_centroid": address.is_synthetic_centroid,
            },
            restriction_snapshot={
                "profile_diet": profile.diet,
                "effective_diet": evaluation.effective_diet,
                "effective_excluded_allergens": evaluation.effective_excluded_allergens,
                "profile_version": profile.profile_version,
                "budget_override_applied": conf.budget_override_applied,
                "requires_high_value_approval": conf.requires_high_value_approval,
            },
            placed_at=now,
            updated_at=now,
        )
        db.add(order)
        db.flush()

        for dish, allergens, qty in basket_tuples:
            db.add(
                OrderItem(
                    order_id=order.id,
                    dish_id=dish.id,
                    dish_name_snapshot=dish.name,
                    veg_type_snapshot=dish.veg_type,
                    jain_friendly_snapshot=dish.jain_friendly,
                    allergens_snapshot=allergens,
                    unit_price_paise=dish.price_paise,
                    quantity=qty,
                    line_total_paise=dish.price_paise * qty,
                )
            )

        db.add(
            OrderEvent(
                order_id=order.id,
                sequence=1,
                from_status=None,
                to_status="PLACED",
                actor_type="USER",
                actor_id=user_id,
                reason="Order placed from verified confirmation snapshot.",
                occurred_at=now,
            )
        )

        cart.status = "CONVERTED"
        cart.updated_at = now

        db.add(
            AuditEvent(
                user_id=user_id,
                actor_type="USER",
                event_type="ORDER_PLACED",
                entity_type="order",
                entity_id=str(order.id),
                payload={
                    "order_number": order.order_number,
                    "restaurant_id": restaurant.id,
                    "total_paise": order.total_paise,
                    "confirmation_record_id": str(conf.id),
                    "high_value_approved": conf.requires_high_value_approval,
                },
                created_at=now,
            )
        )

        response: dict[str, Any] = {
            "order_id": str(order.id),
            "order_number": order.order_number,
            "status": "PLACED",
            "restaurant": {
                "id": restaurant.id,
                "name": restaurant.name,
                "city": restaurant.city,
            },
            "items": [
                {
                    "dish_id": dish.id,
                    "name": dish.name,
                    "quantity": qty,
                    "unit_price_inr": dish.price_paise / 100.0,
                    "line_total_inr": (dish.price_paise * qty) / 100.0,
                }
                for dish, _allergens, qty in basket_tuples
            ],
            "pricing": {
                "subtotal_inr": order.subtotal_paise / 100.0,
                "delivery_fee_inr": order.delivery_fee_paise / 100.0,
                "tax_inr": order.tax_paise / 100.0,
                "total_inr": order.total_paise / 100.0,
            },
            "eta": {
                "prep_minutes": order.prep_minutes,
                "travel_minutes": order.travel_minutes,
                "estimated_eta_minutes": order.eta_minutes,
            },
            "placed_at": now.isoformat(),
            "cancellable_until_status": "ACCEPTED",
            "simulation_notice": SIMULATION_NOTICE,
        }

        store_idempotency(
            db,
            user_id=user_id,
            operation="place_order",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            response_status=201,
            response_body=response,
            now=now,
        )
        db.commit()
        return response
    except AppError:
        if db.in_transaction():
            db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
