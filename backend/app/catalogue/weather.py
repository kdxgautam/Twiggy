"""Live city weather lookup and soft food-suggestion mapping (Open-Meteo, fail-open).

Invariants:
- Uses existing CITY_CENTROIDS coordinates (no extra user location permissions required).
- Cached in memory per city (default 20 min TTL) so repeat calls add ~0ms.
- Strict fail-open with short timeout (1.5s): network failures return None without
  blocking or breaking time-of-day suggestions.
- Weather preferences are strictly soft ranking boosts — never relax diet/allergen rules.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from app.profiles.normalization import CITY_CENTROIDS

WeatherCondition = Literal["rainy", "hot", "cool", "pleasant"]

_RAIN_WMO_CODES = frozenset(
    {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
)

_OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
_WEATHER_CACHE: dict[str, tuple[float, WeatherSnapshot]] = {}


@dataclass(frozen=True)
class WeatherSnapshot:
    city: str
    temperature_c: float
    weather_code: int
    condition: WeatherCondition
    label: str
    preferred_cuisines: tuple[str, ...]
    note: str
    source: str = "open-meteo"

    def to_dict(self) -> dict[str, Any]:
        return {
            "city": self.city,
            "temperature_c": round(self.temperature_c, 1),
            "weather_code": self.weather_code,
            "condition": self.condition,
            "label": self.label,
            "preferred_cuisines": list(self.preferred_cuisines),
            "note": self.note,
            "source": self.source,
        }


def classify_weather(
    *, city: str, temperature_c: float, weather_code: int
) -> WeatherSnapshot:
    temp_round = round(float(temperature_c), 1)
    temp_display = f"{int(round(temp_round))}°C"
    if weather_code in _RAIN_WMO_CODES:
        return WeatherSnapshot(
            city=city,
            temperature_c=temp_round,
            weather_code=weather_code,
            condition="rainy",
            label=f"Rainy · {temp_display}",
            preferred_cuisines=("Street Food", "Cafe", "North Indian", "Biryani", "Chinese"),
            note=f"Cozy comfort picks for rainy weather ({temp_display} in {city}).",
        )
    if temp_round >= 33.0:
        return WeatherSnapshot(
            city=city,
            temperature_c=temp_round,
            weather_code=weather_code,
            condition="hot",
            label=f"Hot · {temp_display}",
            preferred_cuisines=("South Indian", "Cafe", "Healthy", "Desserts", "Beverages"),
            note=f"Light, refreshing picks for warm weather ({temp_display} in {city}).",
        )
    if temp_round <= 20.0:
        return WeatherSnapshot(
            city=city,
            temperature_c=temp_round,
            weather_code=weather_code,
            condition="cool",
            label=f"Cool · {temp_display}",
            preferred_cuisines=("North Indian", "Mughlai", "Biryani", "Chinese", "Cafe"),
            note=f"Warm, hearty picks for cool weather ({temp_display} in {city}).",
        )
    return WeatherSnapshot(
        city=city,
        temperature_c=temp_round,
        weather_code=weather_code,
        condition="pleasant",
        label=f"Pleasant · {temp_display}",
        preferred_cuisines=(),
        note=f"Pleasant weather ({temp_display} in {city}).",
    )


def fetch_city_weather(
    city: str,
    *,
    timeout_seconds: float = 1.5,
    cache_ttl_seconds: float = 1200.0,
) -> WeatherSnapshot | None:
    """Fetch current city weather from Open-Meteo with in-memory TTL cache (fail-open)."""
    coords = CITY_CENTROIDS.get(city)
    if coords is None:
        return None

    now_mono = time.monotonic()
    cached = _WEATHER_CACHE.get(city)
    if cached is not None and (now_mono - cached[0]) < cache_ttl_seconds:
        return cached[1]

    lat, lng = coords
    try:
        resp = httpx.get(
            _OPEN_METEO_URL,
            params={
                "latitude": lat,
                "longitude": lng,
                "current": "temperature_2m,weather_code",
                "timezone": "Asia/Kolkata",
            },
            timeout=timeout_seconds,
        )
        resp.raise_for_status()
        payload = resp.json()
        current = payload.get("current") if isinstance(payload, dict) else None
        if not isinstance(current, dict):
            return None
        temp = current.get("temperature_2m")
        code = current.get("weather_code")
        if temp is None or code is None:
            return None
        snap = classify_weather(
            city=city,
            temperature_c=float(temp),
            weather_code=int(code),
        )
        _WEATHER_CACHE[city] = (now_mono, snap)
        return snap
    except Exception:
        return None
