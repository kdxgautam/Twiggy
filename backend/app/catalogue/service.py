"""SQL-first deterministic catalogue search and safe menu retrieval."""

from __future__ import annotations

import difflib
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any, Literal

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from app.catalogue.conflicts import analyze_zero_matches
from app.catalogue.eligibility import (
    ALLERGEN_DISCLAIMER,
    allergen_disclaimer_for,
    allowed_veg_types_for_diet,
    dish_ineligibility_reasons,
    effective_diet,
    merge_excluded_allergens,
)
from app.catalogue.geo import (
    estimate_eta_minutes,
    haversine_km,
    is_restaurant_accepting_orders,
    travel_minutes_from_km,
)
from app.catalogue.ranking import score_dish, score_restaurant
from app.clock import Clock
from app.db.models import Dish, DishAllergen, Restaurant
from app.errors import AppError
from app.profiles.normalization import CITY_CENTROIDS, normalize_city
from app.profiles.preferences import compute_preference_memory
from app.profiles.service import get_profile

AvailabilityMode = Literal["challenge", "schedule"]
SortBy = Literal["relevance", "rating", "eta", "price"]

_FUZZY_SKIP_TOKENS = frozenset(
    {"spicy", "mild", "cheap", "fast", "quick", "hot", "cold", "best", "good", "nice"}
)
_REPEATED_CHAR_RE = re.compile(r"([a-z])\1+")


def _normalize_phonetic_token(token: str) -> str:
    return _REPEATED_CHAR_RE.sub(r"\1", token.replace("ee", "i").replace("oo", "u"))


def _fuzzy_matches_query(query: str, dish_name: str, cuisine: str) -> bool:
    q_tokens = re.findall(r"[a-z0-9]+", query.lower())
    if not q_tokens or any(tok in _FUZZY_SKIP_TOKENS for tok in q_tokens):
        return False

    target_tokens = re.findall(r"[a-z0-9]+", f"{dish_name} {cuisine}".lower())
    if not target_tokens:
        return False

    for qt in q_tokens:
        qt_norm = _normalize_phonetic_token(qt)
        matched = any(
            qt == tt
            or (len(qt) >= 4 and qt_norm == _normalize_phonetic_token(tt))
            or (len(qt) >= 4 and qt in tt)
            or (
                len(qt) >= 4
                and abs(len(qt) - len(tt)) <= 2
                and difflib.SequenceMatcher(None, qt, tt).ratio() >= 0.78
            )
            for tt in target_tokens
        )
        if not matched:
            return False
    return True


def _load_allergens_by_dish(db: Session, dish_ids: Sequence[str]) -> dict[str, list[str]]:
    if not dish_ids:
        return {}
    rows = db.execute(
        select(DishAllergen.dish_id, DishAllergen.allergen)
        .where(DishAllergen.dish_id.in_(dish_ids))
        .order_by(DishAllergen.dish_id, DishAllergen.allergen)
    ).all()
    mapping: dict[str, list[str]] = defaultdict(list)
    for dish_id, allergen in rows:
        mapping[dish_id].append(allergen)
    return mapping


def _serialize_dish_summary(
    dish: Dish,
    allergens: list[str],
    *,
    travel_minutes: int,
    eligible: bool = True,
    ineligible_reasons: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": dish.id,
        "name": dish.name,
        "veg_type": dish.veg_type,
        "jain_friendly": dish.jain_friendly,
        "spice_level": dish.spice_level,
        "allergens": allergens,
        "allergen_disclaimer": allergen_disclaimer_for(allergens),
        "price_inr": dish.price_paise / 100.0,
        "prep_minutes": dish.prep_minutes,
        "estimated_eta_minutes": estimate_eta_minutes(dish.prep_minutes, travel_minutes),
        "rating": dish.rating,
        "eligible": eligible,
        "ineligible_reasons": ineligible_reasons or [],
    }


def search_restaurants(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    query: str | None = None,
    cuisine: str | None = None,
    diet: str | None = None,
    exclude_allergens: Sequence[str] | None = None,
    max_price_inr: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    spice_min: int | None = None,
    spice_max: int | None = None,
    city: str | None = None,
    include_closed: bool = False,
    sort_by: SortBy = "relevance",
    limit: int = 10,
    offset: int = 0,
) -> dict[str, Any]:
    if spice_min is not None and spice_max is not None and spice_min > spice_max:
        raise AppError(
            "VALIDATION_ERROR",
            "spice_min cannot be greater than spice_max.",
            status_code=422,
        )

    profile, address = get_profile(db, user_id)
    if address is None:
        raise AppError("VALIDATION_ERROR", "No default address configured.", status_code=422)

    target_city = normalize_city(city) if city is not None else address.city
    if city is not None and target_city != address.city:
        ref_lat, ref_lng = CITY_CENTROIDS[target_city]
        using_centroid = True
    else:
        ref_lat, ref_lng = address.lat, address.lng
        using_centroid = address.is_synthetic_centroid

    eff_diet = effective_diet(profile.diet, diet)
    excluded_canonical, unsupported = merge_excluded_allergens(profile, exclude_allergens)
    applied_filters: dict[str, Any] = {
        "city": target_city,
        "query": query.strip() if query else None,
        "cuisine": cuisine.strip() if cuisine else None,
        "effective_diet": eff_diet,
        "effective_excluded_allergens": excluded_canonical,
        "unsupported_allergens": unsupported,
        "max_price_inr": max_price_inr,
        "min_rating": min_rating,
        "max_eta_minutes": max_eta_minutes,
        "spice_min": spice_min,
        "spice_max": spice_max,
        "include_closed": include_closed,
        "sort_by": sort_by,
        "limit": limit,
        "offset": offset,
    }

    if unsupported:
        return {
            "results": [],
            "total_count": 0,
            "availability_mode": availability_mode,
            "applied_filters": applied_filters,
            "blocked_reason": "UNKNOWN_ALLERGEN_POLICY_BLOCK",
            "unsupported_allergens": unsupported,
            "allergen_disclaimer": ALLERGEN_DISCLAIMER,
        }

    # SQL predicates first on restaurants and dishes.
    r_filters: list[Any] = [Restaurant.city == target_city]
    if not include_closed:
        r_filters.append(Restaurant.is_open.is_(True))
    if cuisine is not None and cuisine.strip():
        r_filters.append(Restaurant.cuisine.ilike(cuisine.strip()))
    if min_rating is not None:
        r_filters.append(Restaurant.rating >= min_rating)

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
    if max_price_inr is not None:
        d_filters.append(Dish.price_paise <= max_price_inr * 100)
    if spice_min is not None:
        d_filters.append(Dish.spice_level >= spice_min)
    if spice_max is not None:
        d_filters.append(Dish.spice_level <= spice_max)

    cleaned_query = query.strip() if query else None
    if cleaned_query:
        pattern = f"%{cleaned_query}%"
        q_filter = or_(
            Restaurant.name.ilike(pattern),
            Restaurant.cuisine.ilike(pattern),
            Dish.name.ilike(pattern),
        )
    else:
        q_filter = None

    stmt = (
        select(Restaurant, Dish)
        .join(Dish, Dish.restaurant_id == Restaurant.id)
        .where(*r_filters, *d_filters)
    )
    if q_filter is not None:
        stmt = stmt.where(q_filter)
    stmt = stmt.order_by(Restaurant.id, Dish.rating.desc(), Dish.price_paise.asc(), Dish.id.asc())

    rows = db.execute(stmt).all()
    if not rows and cleaned_query:
        fallback_stmt = (
            select(Restaurant, Dish)
            .join(Dish, Dish.restaurant_id == Restaurant.id)
            .where(*r_filters, *d_filters)
            .order_by(Restaurant.id, Dish.rating.desc(), Dish.price_paise.asc(), Dish.id.asc())
        )
        fuzzy_rows = [
            row
            for row in db.execute(fallback_stmt).all()
            if _fuzzy_matches_query(cleaned_query, row[1].name, row[0].cuisine)
        ]
        if fuzzy_rows:
            rows = fuzzy_rows
            applied_filters["fuzzy_query_fallback"] = True
    if not rows:
        conflict_summary = analyze_zero_matches(
            db,
            target_city=target_city,
            ref_lat=ref_lat,
            ref_lng=ref_lng,
            clock=clock,
            availability_mode=availability_mode,
            eff_diet=eff_diet,
            excluded_canonical=excluded_canonical,
            include_closed=include_closed,
            query=query,
            cuisine=cuisine,
            max_price_inr=max_price_inr,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            spice_min=spice_min,
            spice_max=spice_max,
        )
        return {
            "results": [],
            "total_count": 0,
            "availability_mode": availability_mode,
            "applied_filters": applied_filters,
            "conflict_summary": conflict_summary,
            "allergen_disclaimer": ALLERGEN_DISCLAIMER,
        }

    now_utc = clock.now()
    profile_budget_inr = (
        profile.default_budget_paise // 100
        if profile.default_budget_paise is not None
        else None
    )
    pref_memory = compute_preference_memory(db, user_id=user_id)
    fav_rest_id = pref_memory.favorite_restaurant_id if pref_memory.has_history else None
    fav_cuisine = pref_memory.favorite_cuisine if pref_memory.has_history else None
    pref_spice = pref_memory.preferred_spice_level if pref_memory.has_history else None
    dish_ids = [dish.id for _rest, dish in rows]
    allergens_map = _load_allergens_by_dish(db, dish_ids)

    grouped_restaurants: dict[str, Restaurant] = {}
    grouped_dishes: dict[str, list[Dish]] = defaultdict(list)
    for rest, dish in rows:
        grouped_restaurants[rest.id] = rest
        grouped_dishes[rest.id].append(dish)

    candidates: list[dict[str, Any]] = []
    for rest_id, rest in grouped_restaurants.items():
        accepts_orders = is_restaurant_accepting_orders(
            rest.is_open,
            rest.open_hours,
            mode=availability_mode,
            now_utc=now_utc,
        )
        if not include_closed and not accepts_orders:
            continue

        dist_km = haversine_km(ref_lat, ref_lng, rest.lat, rest.lng)
        travel_min = travel_minutes_from_km(dist_km)

        scored_dishes: list[tuple[Dish, int, float, list[str]]] = []
        for dish in grouped_dishes[rest_id]:
            eta = estimate_eta_minutes(dish.prep_minutes, travel_min)
            if max_eta_minutes is not None and eta > max_eta_minutes:
                continue
            d_score, d_reasons = score_dish(
                dish,
                rest,
                eta_minutes=eta,
                query=query,
                cuisine=cuisine,
                max_price_inr=max_price_inr,
                profile_budget_inr=profile_budget_inr,
                max_eta_minutes=max_eta_minutes,
                spice_min=spice_min,
                spice_max=spice_max,
                favorite_restaurant_id=fav_rest_id,
                favorite_cuisine=fav_cuisine,
                preferred_spice_level=pref_spice,
            )
            scored_dishes.append((dish, eta, d_score, d_reasons))

        if not scored_dishes:
            continue

        scored_dishes.sort(
            key=lambda item: (-item[2], -item[0].rating, item[0].price_paise, item[0].id)
        )
        min_eta = min(item[1] for item in scored_dishes)
        min_price_paise = min(item[0].price_paise for item in scored_dishes)
        top_entries = scored_dishes[:3]
        rest_score = score_restaurant([item[2] for item in top_entries], rest.rating)
        rest_reasons = sorted({r for item in top_entries for r in item[3]})

        top_dishes = [
            {
                **_serialize_dish_summary(
                    d,
                    allergens_map.get(d.id, []),
                    travel_minutes=travel_min,
                ),
                "relevance_score": d_score,
                "recommendation_reasons": d_reasons,
            }
            for d, _eta, d_score, d_reasons in top_entries
        ]

        # Note: restaurants.description is intentionally omitted (untrusted catalogue data).
        candidates.append(
            {
                "restaurant_id": rest.id,
                "name": rest.name,
                "city": rest.city,
                "cuisine": rest.cuisine,
                "rating": rest.rating,
                "price_band": rest.price_band,
                "is_open": rest.is_open,
                "accepts_orders": accepts_orders,
                "open_hours": rest.open_hours,
                "distance_km": round(dist_km, 2),
                "travel_minutes": travel_min,
                "estimated_eta_minutes": min_eta,
                "min_price_inr": min_price_paise / 100.0,
                "using_city_centroid": using_centroid,
                "matching_dish_count": len(scored_dishes),
                "relevance_score": rest_score,
                "recommendation_reasons": rest_reasons,
                "top_dishes": top_dishes,
            }
        )

    if not candidates:
        conflict_summary = analyze_zero_matches(
            db,
            target_city=target_city,
            ref_lat=ref_lat,
            ref_lng=ref_lng,
            clock=clock,
            availability_mode=availability_mode,
            eff_diet=eff_diet,
            excluded_canonical=excluded_canonical,
            include_closed=include_closed,
            query=query,
            cuisine=cuisine,
            max_price_inr=max_price_inr,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            spice_min=spice_min,
            spice_max=spice_max,
        )
        return {
            "results": [],
            "total_count": 0,
            "availability_mode": availability_mode,
            "applied_filters": applied_filters,
            "conflict_summary": conflict_summary,
            "allergen_disclaimer": ALLERGEN_DISCLAIMER,
        }

    if sort_by == "eta":
        candidates.sort(
            key=lambda c: (c["estimated_eta_minutes"], -c["rating"], c["restaurant_id"])
        )
    elif sort_by == "price":
        candidates.sort(key=lambda c: (c["min_price_inr"], -c["rating"], c["restaurant_id"]))
    elif sort_by == "rating":
        candidates.sort(
            key=lambda c: (-c["rating"], c["estimated_eta_minutes"], c["restaurant_id"])
        )
    else:
        candidates.sort(
            key=lambda c: (
                -c["relevance_score"],
                -c["rating"],
                c["estimated_eta_minutes"],
                c["restaurant_id"],
            )
        )

    total_count = len(candidates)
    page = candidates[offset : offset + limit]

    return {
        "results": page,
        "total_count": total_count,
        "availability_mode": availability_mode,
        "applied_filters": applied_filters,
        "allergen_disclaimer": ALLERGEN_DISCLAIMER,
    }


def get_menu(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    restaurant_id: str,
    query: str | None = None,
    diet: str | None = None,
    exclude_allergens: Sequence[str] | None = None,
    max_price_inr: int | None = None,
    spice_min: int | None = None,
    spice_max: int | None = None,
    eligible_only: bool = True,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    if spice_min is not None and spice_max is not None and spice_min > spice_max:
        raise AppError(
            "VALIDATION_ERROR",
            "spice_min cannot be greater than spice_max.",
            status_code=422,
        )

    rest = db.get(Restaurant, restaurant_id)
    if rest is None:
        raise AppError("NOT_FOUND", f"Restaurant '{restaurant_id}' not found.", status_code=404)

    profile, address = get_profile(db, user_id)
    if address is None:
        raise AppError("VALIDATION_ERROR", "No default address configured.", status_code=422)

    if rest.city != address.city:
        ref_lat, ref_lng = CITY_CENTROIDS[rest.city]
        using_centroid = True
    else:
        ref_lat, ref_lng = address.lat, address.lng
        using_centroid = address.is_synthetic_centroid

    dist_km = haversine_km(ref_lat, ref_lng, rest.lat, rest.lng)
    travel_min = travel_minutes_from_km(dist_km)
    accepts_orders = is_restaurant_accepting_orders(
        rest.is_open,
        rest.open_hours,
        mode=availability_mode,
        now_utc=clock.now(),
    )

    eff_diet = effective_diet(profile.diet, diet)
    excluded_canonical, unsupported = merge_excluded_allergens(profile, exclude_allergens)

    d_filters: list[Any] = [Dish.restaurant_id == restaurant_id]
    if query is not None and query.strip():
        d_filters.append(Dish.name.ilike(f"%{query.strip()}%"))
    if max_price_inr is not None:
        d_filters.append(Dish.price_paise <= max_price_inr * 100)
    if spice_min is not None:
        d_filters.append(Dish.spice_level >= spice_min)
    if spice_max is not None:
        d_filters.append(Dish.spice_level <= spice_max)

    dishes = (
        db.execute(
            select(Dish)
            .where(*d_filters)
            .order_by(Dish.name.asc(), Dish.price_paise.asc(), Dish.id.asc())
        )
        .scalars()
        .all()
    )
    allergens_map = _load_allergens_by_dish(db, [d.id for d in dishes])

    items: list[dict[str, Any]] = []
    for dish in dishes:
        dish_allergens = allergens_map.get(dish.id, [])
        reasons = dish_ineligibility_reasons(
            dish,
            dish_allergens,
            eff_diet=eff_diet,
            excluded_canonical=excluded_canonical,
            unsupported_allergens=unsupported,
        )
        eligible = len(reasons) == 0
        if eligible_only and not eligible:
            continue
        items.append(
            _serialize_dish_summary(
                dish,
                dish_allergens,
                travel_minutes=travel_min,
                eligible=eligible,
                ineligible_reasons=reasons,
            )
        )

    total_count = len(items)
    page = items[offset : offset + limit]
    name_counts = Counter(item["name"] for item in page)
    duplicate_name_notice = any(cnt > 1 for cnt in name_counts.values())

    # Note: restaurants.description is intentionally omitted (untrusted catalogue data).
    return {
        "restaurant": {
            "id": rest.id,
            "name": rest.name,
            "city": rest.city,
            "cuisine": rest.cuisine,
            "rating": rest.rating,
            "price_band": rest.price_band,
            "is_open": rest.is_open,
            "accepts_orders": accepts_orders,
            "open_hours": rest.open_hours,
            "distance_km": round(dist_km, 2),
            "travel_minutes": travel_min,
            "using_city_centroid": using_centroid,
        },
        "dishes": page,
        "total_count": total_count,
        "duplicate_name_notice": duplicate_name_notice,
        "availability_mode": availability_mode,
        "allergen_disclaimer": ALLERGEN_DISCLAIMER,
    }
