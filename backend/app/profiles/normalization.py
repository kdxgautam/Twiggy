"""City, diet, and conservative allergen normalization helpers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.errors import AppError

VALID_DIETS: frozenset[str] = frozenset({"jain", "veg", "eggetarian", "nonveg"})

# Audited arithmetic centroids from docs/dataset-audit.md (twiggy_genie_v1).
CITY_CENTROIDS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.96801, 77.58710),
    "Chennai": (13.06893, 80.27467),
    "Delhi": (28.62248, 77.21457),
    "Hyderabad": (17.38923, 78.48036),
    "Mumbai": (19.05897, 72.87822),
    "Pune": (18.51159, 73.87447),
}

_CITY_LOOKUP: dict[str, str] = {name.lower(): name for name in CITY_CENTROIDS}

# Exact and ambiguous allergen mappings per docs/policy-and-confirmation.md.
_EXACT_ALLERGEN_SYNONYMS: dict[str, frozenset[str]] = {
    "dairy": frozenset({"dairy"}),
    "milk": frozenset({"dairy"}),
    "lactose": frozenset({"dairy"}),
    "dairy products": frozenset({"dairy"}),
    "egg": frozenset({"egg"}),
    "eggs": frozenset({"egg"}),
    "gluten": frozenset({"gluten"}),
    "wheat": frozenset({"gluten"}),
    "gluten-containing": frozenset({"gluten"}),
    "peanut": frozenset({"peanut"}),
    "peanuts": frozenset({"peanut"}),
    "groundnut": frozenset({"peanut"}),
    "groundnuts": frozenset({"peanut"}),
    "shellfish": frozenset({"shellfish"}),
    "prawn": frozenset({"shellfish"}),
    "prawns": frozenset({"shellfish"}),
    "shrimp": frozenset({"shellfish"}),
    "crab": frozenset({"shellfish"}),
    "lobster": frozenset({"shellfish"}),
    "crustacean": frozenset({"shellfish"}),
    "crustaceans": frozenset({"shellfish"}),
    "soy": frozenset({"soy"}),
    "soya": frozenset({"soy"}),
    "soybean": frozenset({"soy"}),
    "soybeans": frozenset({"soy"}),
    "tree_nut": frozenset({"tree_nut"}),
    "tree nut": frozenset({"tree_nut"}),
    "tree nuts": frozenset({"tree_nut"}),
    "treenut": frozenset({"tree_nut"}),
    "almond": frozenset({"tree_nut"}),
    "almonds": frozenset({"tree_nut"}),
    "cashew": frozenset({"tree_nut"}),
    "cashews": frozenset({"tree_nut"}),
    "walnut": frozenset({"tree_nut"}),
    "pistachio": frozenset({"tree_nut"}),
    # Ambiguous terms map conservatively to the union of peanut and tree_nut.
    "nut": frozenset({"peanut", "tree_nut"}),
    "nuts": frozenset({"peanut", "tree_nut"}),
    "mixed nuts": frozenset({"peanut", "tree_nut"}),
}


@dataclass(frozen=True)
class NormalizedAllergens:
    canonical: list[str]
    raw: list[str]
    unsupported: list[str]


def normalize_city(city: str) -> str:
    cleaned = city.strip()
    canonical = _CITY_LOOKUP.get(cleaned.lower())
    if canonical is None:
        raise AppError(
            "VALIDATION_ERROR",
            f"Unsupported city '{cleaned}'.",
            status_code=422,
            details={"city": cleaned, "supported_cities": sorted(CITY_CENTROIDS)},
        )
    return canonical


def normalize_diet(diet: str) -> str:
    cleaned = diet.strip().lower()
    if cleaned not in VALID_DIETS:
        raise AppError(
            "VALIDATION_ERROR",
            f"Unsupported diet '{diet}'.",
            status_code=422,
            details={"diet": diet, "supported_diets": sorted(VALID_DIETS)},
        )
    return cleaned


def normalize_allergens(raw_allergens: Sequence[str]) -> NormalizedAllergens:
    raw_cleaned: list[str] = []
    canonical_set: set[str] = set()
    unsupported_set: set[str] = set()

    for item in raw_allergens:
        cleaned = item.strip()
        if not cleaned:
            continue
        raw_cleaned.append(cleaned)
        key = " ".join(cleaned.lower().split())
        mapped = _EXACT_ALLERGEN_SYNONYMS.get(key)
        if mapped is not None:
            canonical_set.update(mapped)
        else:
            unsupported_set.add(key)

    return NormalizedAllergens(
        canonical=sorted(canonical_set),
        raw=raw_cleaned,
        unsupported=sorted(unsupported_set),
    )
