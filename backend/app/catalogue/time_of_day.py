"""Time-of-day meal-slot suggestions in Asia/Kolkata (IST).

Invariants:
- Reuses SQL-first search_restaurants so diet, canonical/unsupported allergens,
  city, and restaurant availability checks are enforced identically.
- Preferred cuisines per meal slot are strictly soft ranking priorities.
- Never auto-orders; always returns requires_user_confirmation=True.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.catalogue.eligibility import ALLERGEN_DISCLAIMER
from app.catalogue.service import AvailabilityMode, search_restaurants
from app.clock import Clock

IST = ZoneInfo("Asia/Kolkata")


def resolve_meal_slot(now_utc: datetime) -> tuple[str, list[str], str]:
    hour = now_utc.astimezone(IST).hour
    if 5 <= hour <= 10:
        return (
            "breakfast",
            ["South Indian", "Cafe", "Bakery", "Street Food"],
            "Good morning! Light breakfast picks for you.",
        )
    if 11 <= hour <= 15:
        return (
            "lunch",
            ["North Indian", "South Indian", "Biryani", "Chinese", "Hyderabadi"],
            "Lunchtime picks tailored to your profile.",
        )
    if 16 <= hour <= 18:
        return (
            "evening_snack",
            ["Street Food", "Cafe", "Bakery", "Fast Food"],
            "Evening snack ideas for right now.",
        )
    if 19 <= hour <= 22:
        return (
            "dinner",
            ["North Indian", "Mughlai", "Biryani", "Italian", "Chinese"],
            "Dinner recommendations for tonight.",
        )
    return (
        "late_night",
        ["Fast Food", "Street Food", "Biryani", "Chinese"],
        "Late-night open picks.",
    )


def suggest_time_of_day(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    limit: int = 5,
) -> dict[str, Any]:
    now_utc = clock.now()
    now_ist = now_utc.astimezone(IST)
    meal_slot, preferred_cuisines, greeting = resolve_meal_slot(now_utc)
    preferred_lower = {c.lower() for c in preferred_cuisines}

    search_res = search_restaurants(
        db,
        user_id=user_id,
        clock=clock,
        availability_mode=availability_mode,
        limit=50,
    )
    base: dict[str, Any] = {
        "meal_slot": meal_slot,
        "greeting": greeting,
        "local_time_ist": now_ist.isoformat(),
        "timezone": "Asia/Kolkata",
        "preferred_cuisines": preferred_cuisines,
        "auto_order": False,
        "requires_user_confirmation": True,
        "blocked_reason": search_res.get("blocked_reason"),
        "unsupported_allergens": search_res.get("unsupported_allergens", []),
        "allergen_disclaimer": search_res.get("allergen_disclaimer", ALLERGEN_DISCLAIMER),
    }

    results: list[dict[str, Any]] = list(search_res.get("results") or [])
    if not results:
        return {**base, "suggestions": []}

    preferred_hits = [r for r in results if str(r.get("cuisine", "")).lower() in preferred_lower]
    other_hits = [r for r in results if str(r.get("cuisine", "")).lower() not in preferred_lower]
    ordered = [*preferred_hits, *other_hits][:limit]

    suggestions: list[dict[str, Any]] = []
    for card in ordered:
        is_slot_match = str(card.get("cuisine", "")).lower() in preferred_lower
        suggestions.append(
            {
                **card,
                "meal_slot_match": is_slot_match,
            }
        )

    return {**base, "suggestions": suggestions}
