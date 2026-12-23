"""Atomic user-owned cart service routed through central domain policy enforcement."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.orm import Session

from app.catalogue.eligibility import (
    ALLERGEN_DISCLAIMER,
    effective_diet,
    merge_excluded_allergens,
)
from app.catalogue.geo import (
    calculate_basket_pricing,
    estimate_basket_prep_minutes,
    estimate_eta_minutes,
    haversine_km,
    is_restaurant_accepting_orders,
    travel_minutes_from_km,
)
from app.catalogue.service import AvailabilityMode
from app.clock import Clock
from app.commerce.idempotency import (
    compute_request_hash,
    lookup_idempotency,
    store_idempotency,
)
from app.commerce.policy import (
    HIGH_VALUE_THRESHOLD_PAISE,
    evaluate_basket_policy,
    resolve_delivery_reference,
    validate_quantity,
)
from app.db.models import (
    Address,
    Cart,
    CartItem,
    CheckoutConfirmation,
    Dish,
    DishAllergen,
    Profile,
    Restaurant,
)
from app.errors import AppError


def _load_user_context(
    db: Session, user_id: uuid.UUID, *, lock_profile: bool = False
) -> tuple[Profile, Address]:
    p_stmt = select(Profile).where(Profile.user_id == user_id)
    if lock_profile:
        p_stmt = p_stmt.with_for_update()
    profile = db.execute(p_stmt).scalar_one_or_none()
    if profile is None:
        raise AppError("NOT_FOUND", "Profile not found.", status_code=404)
    address = db.execute(
        select(Address).where(Address.user_id == user_id, Address.is_default.is_(True))
    ).scalar_one_or_none()
    if address is None:
        raise AppError("VALIDATION_ERROR", "No default address configured.", status_code=422)
    return profile, address


def _get_or_create_active_cart(
    db: Session, user_id: uuid.UUID, now: datetime, *, for_update: bool = False
) -> Cart:
    stmt = select(Cart).where(Cart.user_id == user_id, Cart.status == "ACTIVE")
    if for_update:
        stmt = stmt.with_for_update()
    cart = db.execute(stmt).scalar_one_or_none()
    if cart is not None:
        return cart
    cart = Cart(user_id=user_id, status="ACTIVE", version=1, updated_at=now)
    db.add(cart)
    db.flush()
    return cart


def _check_cart_version(cart: Cart, expected_cart_version: int | None) -> None:
    if expected_cart_version is not None and cart.version != expected_cart_version:
        raise AppError(
            "CART_VERSION_CONFLICT",
            f"Cart version conflict: expected {expected_cart_version}, actual {cart.version}.",
            status_code=409,
            retryable=True,
            details={
                "expected_cart_version": expected_cart_version,
                "actual_version": cart.version,
            },
        )


def _load_allergens_map(db: Session, dish_ids: Sequence[str]) -> dict[str, list[str]]:
    if not dish_ids:
        return {}
    rows = db.execute(
        select(DishAllergen.dish_id, DishAllergen.allergen)
        .where(DishAllergen.dish_id.in_(dish_ids))
        .order_by(DishAllergen.dish_id, DishAllergen.allergen)
    ).all()
    mapping: dict[str, list[str]] = defaultdict(list)
    for dish_id, alg in rows:
        mapping[dish_id].append(alg)
    return mapping


def _load_cart_items_map(db: Session, cart_id: uuid.UUID) -> dict[str, CartItem]:
    items = (
        db.execute(select(CartItem).where(CartItem.cart_id == cart_id).order_by(CartItem.dish_id))
        .scalars()
        .all()
    )
    return {item.dish_id: item for item in items}


def _load_dishes_with_allergens(
    db: Session, dish_ids: Sequence[str]
) -> dict[str, tuple[Dish, list[str]]]:
    if not dish_ids:
        return {}
    dishes = db.execute(select(Dish).where(Dish.id.in_(dish_ids))).scalars().all()
    allergens_map = _load_allergens_map(db, dish_ids)
    return {d.id: (d, allergens_map.get(d.id, [])) for d in dishes}


def invalidate_cart_confirmations(
    db: Session, cart_id: uuid.UUID, reason: str = "CART_UPDATED"
) -> int:
    res = cast(
        CursorResult[Any],
        db.execute(
            update(CheckoutConfirmation)
            .where(
                CheckoutConfirmation.cart_id == cart_id,
                CheckoutConfirmation.status.in_(("PREVIEWED", "HIGH_VALUE_APPROVED")),
            )
            .values(status="INVALIDATED", invalidated_reason=reason)
        ),
    )
    return int(res.rowcount or 0)


def _merge_hard_int_cap(existing: int | None, incoming: int | None) -> int | None:
    if incoming is None:
        return existing
    if incoming <= 0:
        raise AppError("VALIDATION_ERROR", "Limit must be a positive integer.", status_code=422)
    return min(existing, incoming) if existing is not None else incoming


def _serialize_cart(
    db: Session,
    *,
    cart: Cart,
    profile: Profile,
    address: Address,
    clock: Clock,
    availability_mode: AvailabilityMode,
) -> dict[str, Any]:
    now = clock.now()
    items = (
        db.execute(select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.dish_id))
        .scalars()
        .all()
    )
    dish_map = _load_dishes_with_allergens(db, [i.dish_id for i in items])

    restaurant_payload: dict[str, Any] | None = None
    eta_payload: dict[str, Any] | None = None
    item_payloads: list[dict[str, Any]] = []
    pricing = calculate_basket_pricing(
        [(dish_map[i.dish_id][0].price_paise, i.quantity) for i in items]
    ) if items else None

    if cart.restaurant_id is not None and items:
        rest = db.get(Restaurant, cart.restaurant_id)
        if rest is not None:
            accepts_orders = is_restaurant_accepting_orders(
                rest.is_open,
                rest.open_hours,
                mode=availability_mode,
                now_utc=now,
            )
            restaurant_payload = {
                "id": rest.id,
                "name": rest.name,
                "city": rest.city,
                "is_open": rest.is_open,
                "accepts_orders": accepts_orders,
            }
            ref_lat, ref_lng, using_centroid = resolve_delivery_reference(address, rest.city)
            dist_km = haversine_km(ref_lat, ref_lng, rest.lat, rest.lng)
            travel_min = travel_minutes_from_km(dist_km)
            prep_min = estimate_basket_prep_minutes(
                [dish_map[i.dish_id][0].prep_minutes for i in items]
            )
            eta_payload = {
                "prep_minutes": prep_min,
                "travel_minutes": travel_min,
                "estimated_eta_minutes": estimate_eta_minutes(prep_min, travel_min),
                "distance_km": round(dist_km, 2),
                "using_city_centroid": using_centroid,
            }

    for item in items:
        dish, allergens = dish_map[item.dish_id]
        unit_paise = dish.price_paise
        item_payloads.append(
            {
                "dish_id": dish.id,
                "name": dish.name,
                "quantity": item.quantity,
                "unit_price_inr": unit_paise / 100.0,
                "line_total_inr": (unit_paise * item.quantity) / 100.0,
                "veg_type": dish.veg_type,
                "jain_friendly": dish.jain_friendly,
                "spice_level": dish.spice_level,
                "allergens": allergens,
                "prep_minutes": dish.prep_minutes,
            }
        )

    eff_diet = effective_diet(profile.diet, cart.explicit_diet)
    excl_canonical, unsup = merge_excluded_allergens(profile, cart.explicit_excluded_allergens)
    total_paise = pricing.total_paise if pricing is not None else 0

    active_conf = db.execute(
        select(CheckoutConfirmation)
        .where(
            CheckoutConfirmation.cart_id == cart.id,
            CheckoutConfirmation.status.in_(("PREVIEWED", "HIGH_VALUE_APPROVED")),
            CheckoutConfirmation.expires_at > now,
        )
        .order_by(CheckoutConfirmation.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()

    return {
        "cart_id": str(cart.id),
        "cart_version": cart.version,
        "status": cart.status,
        "restaurant": restaurant_payload,
        "items": item_payloads,
        "pricing": {
            "subtotal_inr": pricing.subtotal_paise / 100.0 if pricing else 0.0,
            "delivery_fee_inr": pricing.delivery_fee_paise / 100.0 if pricing else 0.0,
            "tax_inr": pricing.tax_paise / 100.0 if pricing else 0.0,
            "total_inr": total_paise / 100.0,
        },
        "eta": eta_payload,
        "constraints": {
            "profile_diet": profile.diet,
            "effective_diet": eff_diet,
            "effective_excluded_allergens": excl_canonical,
            "unsupported_allergens": unsup,
            "profile_budget_inr": (
                profile.default_budget_paise / 100.0
                if profile.default_budget_paise is not None
                else None
            ),
            "explicit_max_total_inr": (
                cart.explicit_max_total_paise / 100.0
                if cart.explicit_max_total_paise is not None
                else None
            ),
            "explicit_max_eta_minutes": cart.explicit_max_eta_minutes,
            "budget_override_authorized": cart.budget_override_authorized,
            "requires_high_value_approval": total_paise > HIGH_VALUE_THRESHOLD_PAISE,
        },
        "active_confirmation": (
            {
                "id": str(active_conf.id),
                "status": active_conf.status,
                "expires_at": active_conf.expires_at.isoformat(),
                "requires_high_value_approval": active_conf.requires_high_value_approval,
            }
            if active_conf is not None
            else None
        ),
        "allergen_disclaimer": ALLERGEN_DISCLAIMER,
    }


def view_cart(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
) -> dict[str, Any]:
    profile, address = _load_user_context(db, user_id)
    cart = _get_or_create_active_cart(db, user_id, clock.now())
    db.commit()
    return _serialize_cart(
        db,
        cart=cart,
        profile=profile,
        address=address,
        clock=clock,
        availability_mode=availability_mode,
    )


def add_to_cart(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    dish_id: str,
    quantity: int = 1,
    replace_cart: bool = False,
    expected_cart_version: int | None = None,
    max_total_inr: int | None = None,
    max_eta_minutes: int | None = None,
    budget_override_authorized: bool = False,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    validate_quantity(quantity)
    now = clock.now()
    req_hash = compute_request_hash(
        {
            "dish_id": dish_id,
            "quantity": quantity,
            "replace_cart": replace_cart,
            "expected_cart_version": expected_cart_version,
            "max_total_inr": max_total_inr,
            "max_eta_minutes": max_eta_minutes,
            "budget_override_authorized": budget_override_authorized,
        }
    )

    try:
        cached = lookup_idempotency(
            db,
            user_id=user_id,
            operation="add_to_cart",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            now=now,
        )
        if cached is not None:
            return cached

        profile, address = _load_user_context(db, user_id, lock_profile=True)
        cart = _get_or_create_active_cart(db, user_id, now, for_update=True)
        _check_cart_version(cart, expected_cart_version)

        dish = db.get(Dish, dish_id)
        if dish is None:
            raise AppError("NOT_FOUND", f"Dish '{dish_id}' not found.", status_code=404)
        target_rest = db.get(Restaurant, dish.restaurant_id)
        if target_rest is None:
            raise AppError("NOT_FOUND", "Restaurant not found.", status_code=404)

        existing_items = _load_cart_items_map(db, cart.id)
        if (
            existing_items
            and cart.restaurant_id is not None
            and cart.restaurant_id != target_rest.id
            and not replace_cart
        ):
            raise AppError(
                "RESTAURANT_MISMATCH",
                f"Cart already contains items from restaurant '{cart.restaurant_id}'. "
                "Pass replace_cart=true to switch restaurants explicitly.",
                status_code=409,
                details={
                    "cart_restaurant_id": cart.restaurant_id,
                    "new_restaurant_id": target_rest.id,
                },
            )

        # Build proposed resulting basket in memory before mutating DB.
        proposed_qty: dict[str, int] = {}
        if replace_cart and cart.restaurant_id != target_rest.id:
            proposed_qty[dish.id] = quantity
        else:
            for d_id, item in existing_items.items():
                proposed_qty[d_id] = item.quantity
            proposed_qty[dish.id] = proposed_qty.get(dish.id, 0) + quantity
            validate_quantity(proposed_qty[dish.id])

        dish_map = _load_dishes_with_allergens(db, list(proposed_qty.keys()))
        basket_tuples = [
            (dish_map[d_id][0], dish_map[d_id][1], q) for d_id, q in proposed_qty.items()
        ]

        eff_max_total_paise = _merge_hard_int_cap(
            None if (replace_cart and cart.restaurant_id != target_rest.id)
            else cart.explicit_max_total_paise,
            max_total_inr * 100 if max_total_inr is not None else None,
        )
        eff_max_eta = _merge_hard_int_cap(
            None if (replace_cart and cart.restaurant_id != target_rest.id)
            else cart.explicit_max_eta_minutes,
            max_eta_minutes,
        )
        eff_override = (
            budget_override_authorized
            if (replace_cart and cart.restaurant_id != target_rest.id)
            else (cart.budget_override_authorized or budget_override_authorized)
        )

        # Full-basket central policy validation (fails atomically with zero writes).
        evaluate_basket_policy(
            profile=profile,
            address=address,
            restaurant=target_rest,
            basket_items=basket_tuples,
            clock=clock,
            availability_mode=availability_mode,
            explicit_diet=cart.explicit_diet,
            explicit_excluded_allergens=cart.explicit_excluded_allergens,
            explicit_max_total_paise=eff_max_total_paise,
            explicit_max_eta_minutes=eff_max_eta,
            budget_override_authorized=eff_override,
        )

        # Apply validated mutation.
        if replace_cart and cart.restaurant_id != target_rest.id:
            db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
            existing_items = {}

        cart.restaurant_id = target_rest.id
        cart.explicit_max_total_paise = eff_max_total_paise
        cart.explicit_max_eta_minutes = eff_max_eta
        cart.budget_override_authorized = eff_override

        if dish.id in existing_items:
            existing_items[dish.id].quantity = proposed_qty[dish.id]
            existing_items[dish.id].unit_price_paise = dish.price_paise
            existing_items[dish.id].updated_at = now
        else:
            db.add(
                CartItem(
                    cart_id=cart.id,
                    dish_id=dish.id,
                    quantity=proposed_qty[dish.id],
                    unit_price_paise=dish.price_paise,
                    added_at=now,
                    updated_at=now,
                )
            )
        # Keep authoritative prices fresh on untouched items.
        for d_id, item in existing_items.items():
            if d_id != dish.id:
                item.unit_price_paise = dish_map[d_id][0].price_paise

        cart.version += 1
        cart.updated_at = now
        invalidate_cart_confirmations(db, cart.id, reason="CART_UPDATED")
        db.flush()

        snapshot = _serialize_cart(
            db,
            cart=cart,
            profile=profile,
            address=address,
            clock=clock,
            availability_mode=availability_mode,
        )
        store_idempotency(
            db,
            user_id=user_id,
            operation="add_to_cart",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            response_status=200,
            response_body=snapshot,
            now=now,
        )
        db.commit()
        return snapshot
    except Exception:
        db.rollback()
        raise


def update_cart_item(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    dish_id: str,
    quantity: int,
    expected_cart_version: int | None = None,
    budget_override_authorized: bool = False,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    validate_quantity(quantity)
    now = clock.now()
    req_hash = compute_request_hash(
        {
            "dish_id": dish_id,
            "quantity": quantity,
            "expected_cart_version": expected_cart_version,
            "budget_override_authorized": budget_override_authorized,
        }
    )
    try:
        cached = lookup_idempotency(
            db,
            user_id=user_id,
            operation="update_cart_item",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            now=now,
        )
        if cached is not None:
            return cached

        profile, address = _load_user_context(db, user_id, lock_profile=True)
        cart = _get_or_create_active_cart(db, user_id, now, for_update=True)
        _check_cart_version(cart, expected_cart_version)

        existing_items = _load_cart_items_map(db, cart.id)
        if dish_id not in existing_items or cart.restaurant_id is None:
            raise AppError("NOT_FOUND", f"Dish '{dish_id}' is not in cart.", status_code=404)

        rest = db.get(Restaurant, cart.restaurant_id)
        if rest is None:
            raise AppError("NOT_FOUND", "Restaurant not found.", status_code=404)

        proposed_qty = {d_id: item.quantity for d_id, item in existing_items.items()}
        proposed_qty[dish_id] = quantity
        dish_map = _load_dishes_with_allergens(db, list(proposed_qty.keys()))
        basket_tuples = [
            (dish_map[d_id][0], dish_map[d_id][1], q) for d_id, q in proposed_qty.items()
        ]
        eff_override = cart.budget_override_authorized or budget_override_authorized

        evaluate_basket_policy(
            profile=profile,
            address=address,
            restaurant=rest,
            basket_items=basket_tuples,
            clock=clock,
            availability_mode=availability_mode,
            explicit_diet=cart.explicit_diet,
            explicit_excluded_allergens=cart.explicit_excluded_allergens,
            explicit_max_total_paise=cart.explicit_max_total_paise,
            explicit_max_eta_minutes=cart.explicit_max_eta_minutes,
            budget_override_authorized=eff_override,
        )

        existing_items[dish_id].quantity = quantity
        existing_items[dish_id].updated_at = now
        for d_id, item in existing_items.items():
            item.unit_price_paise = dish_map[d_id][0].price_paise
        cart.budget_override_authorized = eff_override
        cart.version += 1
        cart.updated_at = now
        invalidate_cart_confirmations(db, cart.id, reason="CART_UPDATED")
        db.flush()

        snapshot = _serialize_cart(
            db,
            cart=cart,
            profile=profile,
            address=address,
            clock=clock,
            availability_mode=availability_mode,
        )
        store_idempotency(
            db,
            user_id=user_id,
            operation="update_cart_item",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            response_status=200,
            response_body=snapshot,
            now=now,
        )
        db.commit()
        return snapshot
    except Exception:
        db.rollback()
        raise


def remove_from_cart(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    dish_id: str,
    expected_cart_version: int | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    now = clock.now()
    req_hash = compute_request_hash(
        {"dish_id": dish_id, "expected_cart_version": expected_cart_version}
    )
    try:
        cached = lookup_idempotency(
            db,
            user_id=user_id,
            operation="remove_from_cart",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            now=now,
        )
        if cached is not None:
            return cached

        profile, address = _load_user_context(db, user_id, lock_profile=True)
        cart = _get_or_create_active_cart(db, user_id, now, for_update=True)
        _check_cart_version(cart, expected_cart_version)

        existing_items = _load_cart_items_map(db, cart.id)
        if dish_id not in existing_items:
            raise AppError("NOT_FOUND", f"Dish '{dish_id}' is not in cart.", status_code=404)

        db.execute(
            delete(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish_id)
        )
        if len(existing_items) == 1:
            cart.restaurant_id = None
            cart.explicit_max_total_paise = None
            cart.explicit_max_eta_minutes = None
            cart.budget_override_authorized = False

        cart.version += 1
        cart.updated_at = now
        invalidate_cart_confirmations(db, cart.id, reason="CART_UPDATED")
        db.flush()

        snapshot = _serialize_cart(
            db,
            cart=cart,
            profile=profile,
            address=address,
            clock=clock,
            availability_mode=availability_mode,
        )
        store_idempotency(
            db,
            user_id=user_id,
            operation="remove_from_cart",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            response_status=200,
            response_body=snapshot,
            now=now,
        )
        db.commit()
        return snapshot
    except Exception:
        db.rollback()
        raise


def replace_cart_item(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    old_dish_id: str,
    new_dish_id: str,
    quantity: int | None = None,
    replace_restaurant: bool = False,
    expected_cart_version: int | None = None,
    budget_override_authorized: bool = False,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    now = clock.now()
    if quantity is not None:
        validate_quantity(quantity)
    req_hash = compute_request_hash(
        {
            "old_dish_id": old_dish_id,
            "new_dish_id": new_dish_id,
            "quantity": quantity,
            "replace_restaurant": replace_restaurant,
            "expected_cart_version": expected_cart_version,
            "budget_override_authorized": budget_override_authorized,
        }
    )
    try:
        cached = lookup_idempotency(
            db,
            user_id=user_id,
            operation="replace_cart_item",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            now=now,
        )
        if cached is not None:
            return cached

        profile, address = _load_user_context(db, user_id, lock_profile=True)
        cart = _get_or_create_active_cart(db, user_id, now, for_update=True)
        _check_cart_version(cart, expected_cart_version)

        existing_items = _load_cart_items_map(db, cart.id)
        if old_dish_id not in existing_items or cart.restaurant_id is None:
            raise AppError(
                "NOT_FOUND", f"Dish '{old_dish_id}' is not in cart.", status_code=404
            )

        new_dish = db.get(Dish, new_dish_id)
        if new_dish is None:
            raise AppError("NOT_FOUND", f"Dish '{new_dish_id}' not found.", status_code=404)
        target_rest = db.get(Restaurant, new_dish.restaurant_id)
        if target_rest is None:
            raise AppError("NOT_FOUND", "Restaurant not found.", status_code=404)

        switching_restaurant = target_rest.id != cart.restaurant_id
        if switching_restaurant and not replace_restaurant:
            raise AppError(
                "RESTAURANT_MISMATCH",
                f"Replacement dish belongs to restaurant '{target_rest.id}', not "
                f"'{cart.restaurant_id}'. Pass replace_restaurant=true to switch.",
                status_code=409,
                details={
                    "cart_restaurant_id": cart.restaurant_id,
                    "new_restaurant_id": target_rest.id,
                },
            )

        target_qty = quantity if quantity is not None else existing_items[old_dish_id].quantity
        validate_quantity(target_qty)

        proposed_qty: dict[str, int] = {}
        if switching_restaurant:
            proposed_qty[new_dish.id] = target_qty
        else:
            for d_id, item in existing_items.items():
                if d_id == old_dish_id:
                    continue
                proposed_qty[d_id] = item.quantity
            proposed_qty[new_dish.id] = proposed_qty.get(new_dish.id, 0) + target_qty
            validate_quantity(proposed_qty[new_dish.id])

        dish_map = _load_dishes_with_allergens(db, list(proposed_qty.keys()))
        basket_tuples = [
            (dish_map[d_id][0], dish_map[d_id][1], q) for d_id, q in proposed_qty.items()
        ]
        eff_override = (
            budget_override_authorized
            if switching_restaurant
            else (cart.budget_override_authorized or budget_override_authorized)
        )

        # Atomic check: if new dish fails policy, old item and cart_version stay intact.
        evaluate_basket_policy(
            profile=profile,
            address=address,
            restaurant=target_rest,
            basket_items=basket_tuples,
            clock=clock,
            availability_mode=availability_mode,
            explicit_diet=cart.explicit_diet,
            explicit_excluded_allergens=cart.explicit_excluded_allergens,
            explicit_max_total_paise=(
                None if switching_restaurant else cart.explicit_max_total_paise
            ),
            explicit_max_eta_minutes=(
                None if switching_restaurant else cart.explicit_max_eta_minutes
            ),
            budget_override_authorized=eff_override,
        )

        db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        for d_id, q in proposed_qty.items():
            d_obj = dish_map[d_id][0]
            db.add(
                CartItem(
                    cart_id=cart.id,
                    dish_id=d_id,
                    quantity=q,
                    unit_price_paise=d_obj.price_paise,
                    added_at=now,
                    updated_at=now,
                )
            )
        cart.restaurant_id = target_rest.id
        if switching_restaurant:
            cart.explicit_max_total_paise = None
            cart.explicit_max_eta_minutes = None
        cart.budget_override_authorized = eff_override
        cart.version += 1
        cart.updated_at = now
        invalidate_cart_confirmations(db, cart.id, reason="CART_UPDATED")
        db.flush()

        snapshot = _serialize_cart(
            db,
            cart=cart,
            profile=profile,
            address=address,
            clock=clock,
            availability_mode=availability_mode,
        )
        store_idempotency(
            db,
            user_id=user_id,
            operation="replace_cart_item",
            idempotency_key=idempotency_key,
            request_hash=req_hash,
            response_status=200,
            response_body=snapshot,
            now=now,
        )
        db.commit()
        return snapshot
    except Exception:
        db.rollback()
        raise


def clear_cart(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    expected_cart_version: int | None = None,
) -> dict[str, Any]:
    now = clock.now()
    try:
        profile, address = _load_user_context(db, user_id, lock_profile=True)
        cart = _get_or_create_active_cart(db, user_id, now, for_update=True)
        _check_cart_version(cart, expected_cart_version)

        db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = None
        cart.explicit_max_total_paise = None
        cart.explicit_max_eta_minutes = None
        cart.explicit_diet = None
        cart.explicit_excluded_allergens = []
        cart.budget_override_authorized = False
        cart.version += 1
        cart.updated_at = now
        invalidate_cart_confirmations(db, cart.id, reason="CART_CLEARED")
        db.commit()
        return _serialize_cart(
            db,
            cart=cart,
            profile=profile,
            address=address,
            clock=clock,
            availability_mode=availability_mode,
        )
    except Exception:
        db.rollback()
        raise
