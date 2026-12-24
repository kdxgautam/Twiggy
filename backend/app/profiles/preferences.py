"""User preference memory derived from past authorized non-cancelled orders.

Invariants:
- Memory provides strictly soft ranking preferences and optional usual-order suggestions.
- Explicit current intent and authoritative profile restrictions always win.
- Usual-order suggestions always re-check current availability, diet, allergens, and prices.
- Never auto-orders; never exposes PII (email, address_line, coordinates, user_id).
"""

from __future__ import annotations

import statistics
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalogue.eligibility import ALLERGEN_DISCLAIMER, dish_ineligibility_reasons
from app.catalogue.geo import (
    estimate_eta_minutes,
    haversine_km,
    is_restaurant_accepting_orders,
    travel_minutes_from_km,
)
from app.clock import Clock
from app.db.models import AuditEvent, Dish, DishAllergen, Order, OrderItem, Profile, Restaurant
from app.errors import AppError
from app.profiles.service import get_profile

AvailabilityMode = Literal["challenge", "schedule"]
IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class PreferenceMemory:
    has_history: bool
    order_count: int
    favorite_restaurant: dict[str, Any] | None
    favorite_cuisine: str | None
    usual_order_hour_ist: int | None
    typical_spend_inr: float | None
    preferred_spice_level: int | None
    memory_cleared_at: str | None

    @property
    def favorite_restaurant_id(self) -> str | None:
        if self.favorite_restaurant is None:
            return None
        return str(self.favorite_restaurant["restaurant_id"])

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_history": self.has_history,
            "order_count": self.order_count,
            "favorite_restaurant": self.favorite_restaurant,
            "favorite_cuisine": self.favorite_cuisine,
            "usual_order_hour_ist": self.usual_order_hour_ist,
            "typical_spend_inr": self.typical_spend_inr,
            "preferred_spice_level": self.preferred_spice_level,
            "memory_cleared_at": self.memory_cleared_at,
        }


def _eligible_orders_for_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    cleared_at: datetime | None,
) -> list[Order]:
    stmt = select(Order).where(
        Order.user_id == user_id,
        Order.status != "CANCELLED",
    )
    if cleared_at is not None:
        stmt = stmt.where(Order.placed_at > cleared_at)
    stmt = stmt.order_by(Order.placed_at.desc(), Order.id.desc())
    return list(db.execute(stmt).scalars().all())


def compute_preference_memory(db: Session, *, user_id: uuid.UUID) -> PreferenceMemory:
    profile = db.get(Profile, user_id)
    if profile is None:
        raise AppError("NOT_FOUND", "Profile not found.", status_code=404)

    cleared_iso = (
        profile.preference_memory_cleared_at.isoformat()
        if profile.preference_memory_cleared_at is not None
        else None
    )
    orders = _eligible_orders_for_memory(
        db,
        user_id=user_id,
        cleared_at=profile.preference_memory_cleared_at,
    )
    if not orders:
        return PreferenceMemory(
            has_history=False,
            order_count=0,
            favorite_restaurant=None,
            favorite_cuisine=None,
            usual_order_hour_ist=None,
            typical_spend_inr=None,
            preferred_spice_level=None,
            memory_cleared_at=cleared_iso,
        )

    rest_ids = sorted({o.restaurant_id for o in orders})
    restaurants = {
        r.id: r
        for r in db.execute(select(Restaurant).where(Restaurant.id.in_(rest_ids))).scalars().all()
    }

    rest_counts: Counter[str] = Counter()
    rest_latest: dict[str, datetime] = {}
    cuisine_counts: Counter[str] = Counter()
    cuisine_latest: dict[str, datetime] = {}
    hour_counts: Counter[int] = Counter()
    totals_paise: list[int] = []

    for order in orders:
        rest_counts[order.restaurant_id] += 1
        prev_r = rest_latest.get(order.restaurant_id)
        if prev_r is None or order.placed_at > prev_r:
            rest_latest[order.restaurant_id] = order.placed_at

        rest = restaurants.get(order.restaurant_id)
        if rest is not None:
            cuisine_counts[rest.cuisine] += 1
            prev_c = cuisine_latest.get(rest.cuisine)
            if prev_c is None or order.placed_at > prev_c:
                cuisine_latest[rest.cuisine] = order.placed_at

        hour_ist = order.placed_at.astimezone(IST).hour
        hour_counts[hour_ist] += 1
        totals_paise.append(int(order.total_paise))

    # Highest count, tie-break by most recent placed_at, then restaurant_id ascending.
    fav_rest_id = sorted(
        rest_counts.keys(),
        key=lambda rid: (-rest_counts[rid], -rest_latest[rid].timestamp(), rid),
    )[0]
    fav_rest_obj = restaurants.get(fav_rest_id)
    fav_rest_dict: dict[str, Any] | None = (
        {
            "restaurant_id": fav_rest_obj.id,
            "name": fav_rest_obj.name,
            "cuisine": fav_rest_obj.cuisine,
            "city": fav_rest_obj.city,
            "order_count": rest_counts[fav_rest_id],
        }
        if fav_rest_obj is not None
        else None
    )

    fav_cuisine: str | None = None
    if cuisine_counts:
        fav_cuisine = sorted(
            cuisine_counts.keys(),
            key=lambda c: (-cuisine_counts[c], -cuisine_latest[c].timestamp(), c),
        )[0]

    usual_hour_ist = sorted(
        hour_counts.keys(),
        key=lambda h: (-hour_counts[h], h),
    )[0]

    typical_spend_inr = round(float(statistics.median(totals_paise)) / 100.0, 2)

    order_ids = [o.id for o in orders]
    item_rows = db.execute(
        select(OrderItem.quantity, Dish.spice_level)
        .join(Dish, Dish.id == OrderItem.dish_id)
        .where(OrderItem.order_id.in_(order_ids))
    ).all()
    total_qty = sum(int(qty) for qty, _spice in item_rows)
    preferred_spice: int | None = None
    if total_qty > 0:
        weighted_sum = sum(int(qty) * int(spice) for qty, spice in item_rows)
        preferred_spice = max(0, min(5, round(weighted_sum / total_qty)))

    return PreferenceMemory(
        has_history=True,
        order_count=len(orders),
        favorite_restaurant=fav_rest_dict,
        favorite_cuisine=fav_cuisine,
        usual_order_hour_ist=usual_hour_ist,
        typical_spend_inr=typical_spend_inr,
        preferred_spice_level=preferred_spice,
        memory_cleared_at=cleared_iso,
    )


def clear_preference_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
) -> dict[str, Any]:
    now = clock.now()
    try:
        profile = db.execute(
            select(Profile).where(Profile.user_id == user_id).with_for_update()
        ).scalar_one_or_none()
        if profile is None:
            raise AppError("NOT_FOUND", "Profile not found.", status_code=404)

        profile.preference_memory_cleared_at = now
        db.add(
            AuditEvent(
                user_id=user_id,
                actor_type="USER",
                event_type="PREFERENCE_MEMORY_CLEARED",
                entity_type="profile",
                entity_id=str(user_id),
                payload={"cleared_at": now.isoformat()},
                created_at=now,
            )
        )
        db.commit()
        return compute_preference_memory(db, user_id=user_id).to_dict()
    except AppError:
        if db.in_transaction():
            db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def _load_allergens_map(db: Session, dish_ids: list[str]) -> dict[str, list[str]]:
    if not dish_ids:
        return {}
    rows = db.execute(
        select(DishAllergen.dish_id, DishAllergen.allergen)
        .where(DishAllergen.dish_id.in_(dish_ids))
        .order_by(DishAllergen.dish_id, DishAllergen.allergen)
    ).all()
    mapping: dict[str, list[str]] = {}
    for dish_id, allergen in rows:
        mapping.setdefault(dish_id, []).append(allergen)
    return mapping


def suggest_usual_order(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
) -> dict[str, Any]:
    profile, address = get_profile(db, user_id)
    base: dict[str, Any] = {
        "auto_order": False,
        "requires_user_confirmation": True,
        "allergen_disclaimer": ALLERGEN_DISCLAIMER,
    }

    if profile.unsupported_allergens:
        return {
            **base,
            "available": False,
            "reason": "UNKNOWN_ALLERGEN_POLICY_BLOCK",
            "unsupported_allergens": list(profile.unsupported_allergens),
            "suggestion": None,
        }

    memory = compute_preference_memory(db, user_id=user_id)
    if not memory.has_history:
        return {
            **base,
            "available": False,
            "reason": "NO_ORDER_HISTORY",
            "suggestion": None,
        }

    if address is None:
        return {
            **base,
            "available": False,
            "reason": "NO_DEFAULT_ADDRESS",
            "suggestion": None,
        }

    orders = _eligible_orders_for_memory(
        db,
        user_id=user_id,
        cleared_at=profile.preference_memory_cleared_at,
    )
    rest_counts: Counter[str] = Counter()
    rest_latest: dict[str, datetime] = {}
    orders_by_rest: dict[str, list[Order]] = {}
    for order in orders:
        rest_counts[order.restaurant_id] += 1
        prev_t = rest_latest.get(order.restaurant_id)
        if prev_t is None or order.placed_at > prev_t:
            rest_latest[order.restaurant_id] = order.placed_at
        orders_by_rest.setdefault(order.restaurant_id, []).append(order)

    ordered_rest_ids = sorted(
        rest_counts.keys(),
        key=lambda rid: (-rest_counts[rid], -rest_latest[rid].timestamp(), rid),
    )
    restaurants = {
        r.id: r
        for r in db.execute(
            select(Restaurant).where(Restaurant.id.in_(ordered_rest_ids))
        )
        .scalars()
        .all()
    }

    now_utc = clock.now()
    unavailable_reasons: list[dict[str, Any]] = []

    for rid in ordered_rest_ids:
        rest = restaurants.get(rid)
        if rest is None:
            continue
        if rest.city != address.city:
            unavailable_reasons.append(
                {
                    "restaurant_id": rid,
                    "restaurant_name": rest.name,
                    "reason": "WRONG_CITY",
                }
            )
            continue
        if not is_restaurant_accepting_orders(
            rest.is_open,
            rest.open_hours,
            mode=availability_mode,
            now_utc=now_utc,
        ):
            unavailable_reasons.append(
                {
                    "restaurant_id": rid,
                    "restaurant_name": rest.name,
                    "reason": "RESTAURANT_CLOSED",
                }
            )
            continue

        # Aggregate dishes from past orders at this restaurant, using the most recent
        # order's quantity as the suggested quantity for each dish.
        latest_qty: dict[str, int] = {}
        dish_order_freq: Counter[str] = Counter()
        past_orders = orders_by_rest[rid]
        past_order_ids = [o.id for o in past_orders]
        order_placed_map = {o.id: o.placed_at for o in past_orders}

        oi_rows = list(
            db.execute(select(OrderItem).where(OrderItem.order_id.in_(past_order_ids)))
            .scalars()
            .all()
        )
        oi_rows.sort(
            key=lambda oi: (order_placed_map[oi.order_id], oi.dish_id),
            reverse=True,
        )
        for oi in oi_rows:
            dish_order_freq[oi.dish_id] += 1
            if oi.dish_id not in latest_qty:
                latest_qty[oi.dish_id] = int(oi.quantity)

        dish_ids = list(latest_qty.keys())
        dishes = {
            d.id: d
            for d in db.execute(select(Dish).where(Dish.id.in_(dish_ids))).scalars().all()
        }
        allergens_map = _load_allergens_map(db, dish_ids)

        dist_km = haversine_km(address.lat, address.lng, rest.lat, rest.lng)
        travel_min = travel_minutes_from_km(dist_km)

        eligible_items: list[dict[str, Any]] = []
        skipped_items: list[dict[str, Any]] = []
        ranked_dish_ids = sorted(
            dish_ids,
            key=lambda did: (-dish_order_freq[did], did),
        )
        for did in ranked_dish_ids:
            dish = dishes.get(did)
            if dish is None:
                skipped_items.append(
                    {
                        "dish_id": did,
                        "name": did,
                        "reasons": ["DISH_NOT_FOUND"],
                    }
                )
                continue
            d_allergens = allergens_map.get(did, [])
            reasons = dish_ineligibility_reasons(
                dish,
                d_allergens,
                eff_diet=profile.diet,
                excluded_canonical=profile.canonical_allergens,
                unsupported_allergens=profile.unsupported_allergens,
            )
            if reasons:
                skipped_items.append(
                    {
                        "dish_id": dish.id,
                        "name": dish.name,
                        "reasons": reasons,
                    }
                )
                continue
            qty = latest_qty[did]
            price_inr = dish.price_paise / 100.0
            eligible_items.append(
                {
                    "dish_id": dish.id,
                    "name": dish.name,
                    "veg_type": dish.veg_type,
                    "jain_friendly": dish.jain_friendly,
                    "spice_level": dish.spice_level,
                    "allergens": d_allergens,
                    "price_inr": price_inr,
                    "suggested_quantity": qty,
                    "line_total_inr": round(price_inr * qty, 2),
                    "prep_minutes": dish.prep_minutes,
                    "estimated_eta_minutes": estimate_eta_minutes(dish.prep_minutes, travel_min),
                }
            )

        if eligible_items:
            subtotal_paise = sum(
                dishes[item["dish_id"]].price_paise * item["suggested_quantity"]
                for item in eligible_items
            )
            max_prep = max(item["prep_minutes"] for item in eligible_items)
            return {
                **base,
                "available": True,
                "reason": None,
                "unavailable_restaurants": unavailable_reasons,
                "suggestion": {
                    "restaurant": {
                        "restaurant_id": rest.id,
                        "name": rest.name,
                        "city": rest.city,
                        "cuisine": rest.cuisine,
                        "open_hours": rest.open_hours,
                        "is_open": rest.is_open,
                    },
                    "items": eligible_items,
                    "skipped_items": skipped_items,
                    "estimated_subtotal_inr": subtotal_paise / 100.0,
                    "estimated_eta_minutes": estimate_eta_minutes(max_prep, travel_min),
                    "order_count_from_restaurant": rest_counts[rid],
                },
            }

        unavailable_reasons.append(
            {
                "restaurant_id": rid,
                "restaurant_name": rest.name,
                "reason": "NO_ELIGIBLE_PAST_DISHES",
                "skipped_items": skipped_items,
            }
        )

    return {
        **base,
        "available": False,
        "reason": "USUAL_UNAVAILABLE_UNDER_CURRENT_CONSTRAINTS",
        "unavailable_reasons": unavailable_reasons,
        "suggestion": None,
    }
