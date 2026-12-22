"""Zero-match constraint breakdown and safe counterfactual explanations.

Hard safety invariant: NEVER relaxes city, effective diet, excluded allergens,
unknown allergen metadata protection, or restaurant open/available status.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, exists, select
from sqlalchemy.orm import Session

from app.catalogue.eligibility import allowed_veg_types_for_diet
from app.catalogue.geo import (
    estimate_eta_minutes,
    haversine_km,
    is_restaurant_accepting_orders,
    travel_minutes_from_km,
)
from app.clock import Clock
from app.db.models import Dish, DishAllergen, Restaurant


@dataclass(frozen=True)
class _SafeCandidate:
    restaurant: Restaurant
    dish: Dish
    allergens: list[str]
    eta_minutes: int
    price_inr: float


def _matches_query(cand: _SafeCandidate, query_l: str | None) -> bool:
    if not query_l:
        return True
    return (
        query_l in cand.dish.name.lower()
        or query_l in cand.restaurant.name.lower()
        or query_l in cand.restaurant.cuisine.lower()
    )


def _matches_cuisine(cand: _SafeCandidate, cuisine_l: str | None) -> bool:
    if not cuisine_l:
        return True
    return cuisine_l in cand.restaurant.cuisine.lower()


def _matches_price(cand: _SafeCandidate, max_price_inr: int | None) -> bool:
    if max_price_inr is None:
        return True
    return cand.dish.price_paise <= max_price_inr * 100


def _matches_eta(cand: _SafeCandidate, max_eta_minutes: int | None) -> bool:
    if max_eta_minutes is None:
        return True
    return cand.eta_minutes <= max_eta_minutes


def _matches_spice(
    cand: _SafeCandidate,
    spice_min: int | None,
    spice_max: int | None,
) -> bool:
    if spice_min is not None and cand.dish.spice_level < spice_min:
        return False
    return not (spice_max is not None and cand.dish.spice_level > spice_max)


def _matches_min_rating(cand: _SafeCandidate, min_rating: float | None) -> bool:
    if min_rating is None:
        return True
    return cand.restaurant.rating >= min_rating


def _serialize_sample_dish(cand: _SafeCandidate) -> dict[str, Any]:
    # restaurants.description is intentionally omitted (untrusted catalogue data).
    return {
        "dish_id": cand.dish.id,
        "dish_name": cand.dish.name,
        "restaurant_id": cand.restaurant.id,
        "restaurant_name": cand.restaurant.name,
        "cuisine": cand.restaurant.cuisine,
        "price_inr": cand.price_inr,
        "estimated_eta_minutes": cand.eta_minutes,
        "veg_type": cand.dish.veg_type,
        "allergens": cand.allergens,
    }


def analyze_zero_matches(
    db: Session,
    *,
    target_city: str,
    ref_lat: float,
    ref_lng: float,
    clock: Clock,
    availability_mode: str,
    eff_diet: str,
    excluded_canonical: Sequence[str],
    include_closed: bool,
    query: str | None = None,
    cuisine: str | None = None,
    max_price_inr: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    spice_min: int | None = None,
    spice_max: int | None = None,
) -> dict[str, Any]:
    """Compute constraint match counts and single-relaxation negotiable alternatives."""
    r_filters: list[Any] = [Restaurant.city == target_city]
    if not include_closed:
        r_filters.append(Restaurant.is_open.is_(True))

    d_filters: list[Any] = [Dish.veg_type.in_(allowed_veg_types_for_diet(eff_diet))]
    if eff_diet == "jain":
        d_filters.append(Dish.jain_friendly.is_(True))
    if excluded_canonical:
        d_filters.append(Dish.allergens_metadata_known.is_(True))
        d_filters.append(
            ~exists(
                select(1).where(
                    and_(
                        DishAllergen.dish_id == Dish.id,
                        DishAllergen.allergen.in_(excluded_canonical),
                    )
                )
            )
        )

    rows = db.execute(
        select(Restaurant, Dish)
        .join(Dish, Dish.restaurant_id == Restaurant.id)
        .where(*r_filters, *d_filters)
        .order_by(Dish.rating.desc(), Dish.price_paise.asc(), Dish.id.asc())
    ).all()

    dish_ids = [d.id for _r, d in rows]
    allergens_map: dict[str, list[str]] = defaultdict(list)
    if dish_ids:
        for d_id, alg in db.execute(
            select(DishAllergen.dish_id, DishAllergen.allergen)
            .where(DishAllergen.dish_id.in_(dish_ids))
            .order_by(DishAllergen.dish_id, DishAllergen.allergen)
        ).all():
            allergens_map[d_id].append(alg)

    now_utc = clock.now()
    mode = "schedule" if availability_mode == "schedule" else "challenge"
    safe_pool: list[_SafeCandidate] = []
    travel_cache: dict[str, int] = {}

    for rest, dish in rows:
        if not include_closed and not is_restaurant_accepting_orders(
            rest.is_open,
            rest.open_hours,
            mode=mode,  # type: ignore[arg-type]
            now_utc=now_utc,
        ):
            continue
        travel_min = travel_cache.get(rest.id)
        if travel_min is None:
            travel_min = travel_minutes_from_km(haversine_km(ref_lat, ref_lng, rest.lat, rest.lng))
            travel_cache[rest.id] = travel_min
        safe_pool.append(
            _SafeCandidate(
                restaurant=rest,
                dish=dish,
                allergens=allergens_map.get(dish.id, []),
                eta_minutes=estimate_eta_minutes(dish.prep_minutes, travel_min),
                price_inr=dish.price_paise / 100.0,
            )
        )

    query_l = query.strip().lower() if query and query.strip() else None
    cuisine_l = cuisine.strip().lower() if cuisine and cuisine.strip() else None

    constraint_counts: dict[str, int] = {
        "safe_open_dishes_in_city": len(safe_pool),
    }
    if cuisine_l is not None:
        constraint_counts["matching_cuisine"] = sum(
            1 for c in safe_pool if _matches_cuisine(c, cuisine_l)
        )
    if query_l is not None:
        constraint_counts["matching_query"] = sum(
            1 for c in safe_pool if _matches_query(c, query_l)
        )
    if max_price_inr is not None:
        constraint_counts["matching_max_price"] = sum(
            1 for c in safe_pool if _matches_price(c, max_price_inr)
        )
    if max_eta_minutes is not None:
        constraint_counts["matching_max_eta"] = sum(
            1 for c in safe_pool if _matches_eta(c, max_eta_minutes)
        )
    if spice_min is not None or spice_max is not None:
        constraint_counts["matching_spice"] = sum(
            1 for c in safe_pool if _matches_spice(c, spice_min, spice_max)
        )
    if min_rating is not None:
        constraint_counts["matching_min_rating"] = sum(
            1 for c in safe_pool if _matches_min_rating(c, min_rating)
        )

    def _filter_except(relaxed_key: str) -> list[_SafeCandidate]:
        return [
            c
            for c in safe_pool
            if (relaxed_key == "query" or _matches_query(c, query_l))
            and (relaxed_key == "cuisine" or _matches_cuisine(c, cuisine_l))
            and (relaxed_key == "price" or _matches_price(c, max_price_inr))
            and (relaxed_key == "eta" or _matches_eta(c, max_eta_minutes))
            and (relaxed_key == "spice" or _matches_spice(c, spice_min, spice_max))
            and (relaxed_key == "rating" or _matches_min_rating(c, min_rating))
        ]

    alternatives: list[dict[str, Any]] = []

    if max_price_inr is not None:
        hits = _filter_except("price")
        if hits:
            alternatives.append(
                {
                    "relaxation": "RELAX_PRICE_CAP",
                    "matching_dish_count": len(hits),
                    "min_feasible_price_inr": min(c.price_inr for c in hits),
                    "sample_dishes": [_serialize_sample_dish(c) for c in hits[:2]],
                }
            )

    if max_eta_minutes is not None:
        hits = _filter_except("eta")
        if hits:
            alternatives.append(
                {
                    "relaxation": "RELAX_ETA_CAP",
                    "matching_dish_count": len(hits),
                    "min_feasible_eta_minutes": min(c.eta_minutes for c in hits),
                    "sample_dishes": [_serialize_sample_dish(c) for c in hits[:2]],
                }
            )

    if spice_min is not None or spice_max is not None:
        hits = _filter_except("spice")
        if hits:
            alternatives.append(
                {
                    "relaxation": "RELAX_SPICE_PREFERENCE",
                    "matching_dish_count": len(hits),
                    "sample_dishes": [_serialize_sample_dish(c) for c in hits[:2]],
                }
            )

    if min_rating is not None:
        hits = _filter_except("rating")
        if hits:
            alternatives.append(
                {
                    "relaxation": "RELAX_MIN_RATING",
                    "matching_dish_count": len(hits),
                    "sample_dishes": [_serialize_sample_dish(c) for c in hits[:2]],
                }
            )

    if cuisine_l is not None:
        hits = _filter_except("cuisine")
        if hits:
            alternatives.append(
                {
                    "relaxation": "RELAX_CUISINE",
                    "matching_dish_count": len(hits),
                    "sample_dishes": [_serialize_sample_dish(c) for c in hits[:2]],
                }
            )

    if query_l is not None:
        hits = _filter_except("query")
        if hits:
            alternatives.append(
                {
                    "relaxation": "RELAX_QUERY",
                    "matching_dish_count": len(hits),
                    "sample_dishes": [_serialize_sample_dish(c) for c in hits[:2]],
                }
            )

    return {
        "reason_code": "NO_FEASIBLE_RESULTS",
        "hard_constraints_preserved": {
            "city": target_city,
            "effective_diet": eff_diet,
            "effective_excluded_allergens": list(excluded_canonical),
            "open_only": not include_closed,
        },
        "constraint_counts": constraint_counts,
        "negotiable_alternatives": alternatives,
        "requires_user_confirmation_to_relax": True,
    }
