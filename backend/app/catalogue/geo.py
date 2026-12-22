"""Geospatial distance, ETA, basket pricing, and Asia/Kolkata schedule helpers."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time
from typing import Literal
from zoneinfo import ZoneInfo

EARTH_RADIUS_KM = 6371.0
TRAVEL_SPEED_KMH = 25.0
IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class BasketPricing:
    subtotal_paise: int
    delivery_fee_paise: int
    tax_paise: int
    total_paise: int


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c


def travel_minutes_from_km(distance_km: float) -> int:
    if distance_km <= 0.0:
        return 0
    return math.ceil((distance_km / TRAVEL_SPEED_KMH) * 60.0)


def estimate_eta_minutes(prep_minutes: int, travel_minutes: int) -> int:
    return prep_minutes + travel_minutes


def estimate_basket_prep_minutes(item_prep_minutes: Sequence[int]) -> int:
    if not item_prep_minutes:
        raise ValueError("Cannot compute basket prep time for an empty basket.")
    return max(item_prep_minutes)


def calculate_basket_pricing(line_items: Sequence[tuple[int, int]]) -> BasketPricing:
    """Calculate exact integer-paise basket pricing from (unit_price_paise, quantity) pairs."""
    subtotal = 0
    for unit_price_paise, quantity in line_items:
        if unit_price_paise <= 0 or quantity <= 0:
            raise ValueError("Unit price and quantity must both be positive.")
        subtotal += unit_price_paise * quantity
    delivery_fee_paise = 0
    tax_paise = 0
    return BasketPricing(
        subtotal_paise=subtotal,
        delivery_fee_paise=delivery_fee_paise,
        tax_paise=tax_paise,
        total_paise=subtotal + delivery_fee_paise + tax_paise,
    )


def _parse_hhmm(raw: str) -> time:
    hh_str, mm_str = raw.strip().split(":", 1)
    return time(hour=int(hh_str), minute=int(mm_str))


def is_within_open_hours(open_hours: str, now_utc: datetime) -> bool:
    """Return True if now_utc converted to Asia/Kolkata lies within open_hours ('HH:MM-HH:MM')."""
    start_str, end_str = open_hours.strip().split("-", 1)
    start = _parse_hhmm(start_str)
    end = _parse_hhmm(end_str)
    local_time = now_utc.astimezone(IST).time()

    if start == end:
        return True
    if start < end:
        return start <= local_time < end
    # Overnight window (e.g., 18:00-02:00)
    return local_time >= start or local_time < end


def is_restaurant_accepting_orders(
    is_open: bool,
    open_hours: str,
    *,
    mode: Literal["challenge", "schedule"],
    now_utc: datetime,
) -> bool:
    if not is_open:
        return False
    if mode == "challenge":
        return True
    return is_within_open_hours(open_hours, now_utc)
