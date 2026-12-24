"""Deterministic multi-factor relevance ranking with grounded recommendation reasons."""

from __future__ import annotations

from collections.abc import Sequence

from app.db.models import Dish, Restaurant

WEIGHT_RATING = 0.30
WEIGHT_LEXICAL = 0.25
WEIGHT_ETA = 0.20
WEIGHT_AFFORDABILITY = 0.15
WEIGHT_SPICE = 0.10


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def score_dish(
    dish: Dish,
    restaurant: Restaurant,
    *,
    eta_minutes: int,
    query: str | None = None,
    cuisine: str | None = None,
    max_price_inr: int | None = None,
    profile_budget_inr: int | None = None,
    max_eta_minutes: int | None = None,
    spice_min: int | None = None,
    spice_max: int | None = None,
    favorite_restaurant_id: str | None = None,
    favorite_cuisine: str | None = None,
    preferred_spice_level: int | None = None,
) -> tuple[float, list[str]]:
    """Return deterministic relevance score in [0, 1] and grounded reason codes."""
    reasons: list[str] = []

    # 1. Rating (0.30): blend dish rating and restaurant rating on [3.0, 5.0].
    dish_r_norm = _clamp01((dish.rating - 3.0) / 2.0)
    rest_r_norm = _clamp01((restaurant.rating - 3.0) / 2.0)
    rating_score = 0.65 * dish_r_norm + 0.35 * rest_r_norm
    if dish.rating >= 4.4 or restaurant.rating >= 4.4:
        reasons.append("HIGH_RATING")

    # 2. Lexical / cuisine relevance (0.25).
    q = query.strip().lower() if query and query.strip() else None
    c = cuisine.strip().lower() if cuisine and cuisine.strip() else None
    dish_name_l = dish.name.lower()
    rest_name_l = restaurant.name.lower()
    rest_cuisine_l = restaurant.cuisine.lower()

    lexical_score = 0.50
    if q is not None:
        words = dish_name_l.split()
        if dish_name_l == q or rest_name_l == q:
            lexical_score = 1.0
            reasons.append("EXACT_QUERY_MATCH")
        elif dish_name_l.startswith(q) or any(w.startswith(q) for w in words):
            lexical_score = 0.85
            reasons.append("QUERY_MATCH")
        elif q in dish_name_l:
            lexical_score = 0.70
            reasons.append("QUERY_MATCH")
        elif q in rest_name_l or q in rest_cuisine_l:
            lexical_score = 0.60
            reasons.append("QUERY_MATCH")
    elif c is not None:
        if rest_cuisine_l == c:
            lexical_score = 1.0
        elif c in rest_cuisine_l:
            lexical_score = 0.75

    if c is not None and (rest_cuisine_l == c or c in rest_cuisine_l):
        reasons.append("CUISINE_MATCH")

    # 3. ETA speed (0.20).
    if max_eta_minutes is not None and max_eta_minutes > 0:
        eta_score = _clamp01(1.0 - (eta_minutes / max_eta_minutes) * 0.5)
    else:
        eta_score = _clamp01(1.0 - (eta_minutes - 10.0) / 50.0)
    if eta_minutes <= 25:
        reasons.append("FAST_ETA")

    # 4. Affordability (0.15).
    price_inr = dish.price_paise / 100.0
    budget_cap = max_price_inr if max_price_inr is not None else profile_budget_inr
    if budget_cap is not None and budget_cap > 0:
        afford_score = _clamp01(1.0 - (price_inr / budget_cap) * 0.5)
        if price_inr <= budget_cap:
            reasons.append("UNDER_BUDGET")
    else:
        afford_score = _clamp01(1.0 - (price_inr - 90.0) / 620.0)

    # 5. Spice preference (0.10).
    if spice_min is not None or spice_max is not None:
        lo = spice_min if spice_min is not None else 0
        hi = spice_max if spice_max is not None else 5
        if lo <= dish.spice_level <= hi:
            mid = (lo + hi) / 2.0
            span = max(1.0, (hi - lo) / 2.0)
            spice_score = _clamp01(1.0 - abs(dish.spice_level - mid) / (span + 1.0) * 0.3)
            reasons.append("SPICE_MATCH")
        else:
            dist = lo - dish.spice_level if dish.spice_level < lo else dish.spice_level - hi
            spice_score = _clamp01(0.5 - dist * 0.2)
    else:
        spice_score = 0.50

    total = (
        WEIGHT_RATING * rating_score
        + WEIGHT_LEXICAL * lexical_score
        + WEIGHT_ETA * eta_score
        + WEIGHT_AFFORDABILITY * afford_score
        + WEIGHT_SPICE * spice_score
    )

    # Soft, bounded bonus from preference memory (max +0.06). Explicit current
    # filters always take precedence over historical preferences.
    memory_bonus = 0.0
    if favorite_restaurant_id is not None and restaurant.id == favorite_restaurant_id:
        memory_bonus += 0.03
        reasons.append("PAST_FAVORITE_RESTAURANT")
    if (
        favorite_cuisine is not None
        and cuisine is None
        and restaurant.cuisine.lower() == favorite_cuisine.lower()
    ):
        memory_bonus += 0.02
        reasons.append("PAST_FAVORITE_CUISINE")
    if (
        preferred_spice_level is not None
        and spice_min is None
        and spice_max is None
        and abs(dish.spice_level - preferred_spice_level) <= 1
    ):
        memory_bonus += 0.01
        reasons.append("PAST_SPICE_PREFERENCE")

    total = _clamp01(total + memory_bonus)
    return round(total, 4), sorted(set(reasons))


def score_restaurant(top_dish_scores: Sequence[float], restaurant_rating: float) -> float:
    """Aggregate top dish scores with restaurant rating into [0, 1]."""
    rest_norm = _clamp01((restaurant_rating - 3.0) / 2.0)
    if not top_dish_scores:
        return round(rest_norm, 4)
    avg_dishes = sum(top_dish_scores) / len(top_dish_scores)
    return round(0.75 * avg_dishes + 0.25 * rest_norm, 4)
