"""Time-of-day (IST) and live weather-aware meal suggestions.

Invariants:
- Reuses SQL-first search_restaurants so diet, canonical/unsupported allergens,
  city, and restaurant availability checks are enforced identically.
- Preferred cuisines per meal slot and weather condition are strictly soft ranking priorities.
- Weather lookup is fail-open (falls back to time-of-day-only if unavailable).
- Never auto-orders; always returns requires_user_confirmation=True.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalogue.eligibility import ALLERGEN_DISCLAIMER
from app.catalogue.service import AvailabilityMode, search_restaurants
from app.catalogue.weather import WeatherSnapshot, fetch_city_weather
from app.clock import Clock
from app.db.models import Address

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
    weather_fetcher: Callable[[str], WeatherSnapshot | None] | None = None,
) -> dict[str, Any]:
    now_utc = clock.now()
    now_ist = now_utc.astimezone(IST)
    meal_slot, slot_cuisines, greeting = resolve_meal_slot(now_utc)
    slot_lower = {c.lower() for c in slot_cuisines}

    search_res = search_restaurants(
        db,
        user_id=user_id,
        clock=clock,
        availability_mode=availability_mode,
        limit=50,
    )
    results: list[dict[str, Any]] = list(search_res.get("results") or [])

    user_city: str | None = (
        str(results[0]["city"]) if results and results[0].get("city") else None
    )
    if not user_city:
        addr = db.execute(
            select(Address).where(Address.user_id == user_id, Address.is_default.is_(True))
        ).scalar_one_or_none()
        if addr is not None and addr.city:
            user_city = str(addr.city)

    fetcher = weather_fetcher if weather_fetcher is not None else fetch_city_weather
    weather_snap = fetcher(user_city) if user_city else None
    weather_cuisines = list(weather_snap.preferred_cuisines) if weather_snap else []
    weather_lower = {c.lower() for c in weather_cuisines}

    combined_cuisines = list(dict.fromkeys([*slot_cuisines, *weather_cuisines]))
    full_greeting = f"{greeting} {weather_snap.note}" if weather_snap else greeting

    base: dict[str, Any] = {
        "meal_slot": meal_slot,
        "greeting": full_greeting,
        "local_time_ist": now_ist.isoformat(),
        "timezone": "Asia/Kolkata",
        "preferred_cuisines": combined_cuisines,
        "weather": weather_snap.to_dict() if weather_snap else None,
        "auto_order": False,
        "requires_user_confirmation": True,
        "blocked_reason": search_res.get("blocked_reason"),
        "unsupported_allergens": search_res.get("unsupported_allergens", []),
        "allergen_disclaimer": search_res.get("allergen_disclaimer", ALLERGEN_DISCLAIMER),
    }

    if not results:
        return {**base, "suggestions": []}

    both_hits: list[dict[str, Any]] = []
    slot_only_hits: list[dict[str, Any]] = []
    weather_only_hits: list[dict[str, Any]] = []
    other_hits: list[dict[str, Any]] = []
    for r in results:
        c = str(r.get("cuisine", "")).lower()
        in_slot = c in slot_lower
        in_weather = c in weather_lower
        if in_slot and in_weather:
            both_hits.append(r)
        elif in_slot:
            slot_only_hits.append(r)
        elif in_weather:
            weather_only_hits.append(r)
        else:
            other_hits.append(r)

    ordered = [*both_hits, *slot_only_hits, *weather_only_hits, *other_hits][:limit]

    suggestions: list[dict[str, Any]] = []
    for card in ordered:
        c = str(card.get("cuisine", "")).lower()
        suggestions.append(
            {
                **card,
                "meal_slot_match": c in slot_lower,
                "weather_match": c in weather_lower,
            }
        )

    return {**base, "suggestions": suggestions}
