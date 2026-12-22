"""Shared dietary and allergen eligibility rules (never weaken profile restrictions)."""

from __future__ import annotations

from collections.abc import Sequence

from app.db.models import Dish, Profile
from app.profiles.normalization import normalize_allergens, normalize_diet

ALLERGEN_DISCLAIMER = (
    "No listed allergens in dataset metadata; not a real-world allergen-free guarantee."
)

DIET_STRICTNESS: dict[str, int] = {
    "jain": 0,
    "veg": 1,
    "eggetarian": 2,
    "nonveg": 3,
}


def effective_diet(profile_diet: str, requested_diet: str | None) -> str:
    """Return the stricter of profile_diet and requested_diet (never weakens profile)."""
    if requested_diet is None:
        return profile_diet
    norm_req = normalize_diet(requested_diet)
    if DIET_STRICTNESS[norm_req] < DIET_STRICTNESS[profile_diet]:
        return norm_req
    return profile_diet


def allowed_veg_types_for_diet(diet: str) -> tuple[str, ...]:
    if diet in ("jain", "veg"):
        return ("veg",)
    if diet == "eggetarian":
        return ("veg", "egg")
    return ("veg", "egg", "nonveg")


def merge_excluded_allergens(
    profile: Profile,
    extra_allergens: Sequence[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Union profile exclusions with normalized request-level exclusions."""
    canonical = set(profile.canonical_allergens)
    unsupported = set(profile.unsupported_allergens)
    if extra_allergens:
        norm = normalize_allergens(extra_allergens)
        canonical.update(norm.canonical)
        unsupported.update(norm.unsupported)
    return sorted(canonical), sorted(unsupported)


def dish_matches_diet(dish: Dish, eff_diet: str) -> bool:
    if eff_diet == "jain":
        return dish.veg_type == "veg" and dish.jain_friendly
    return dish.veg_type in allowed_veg_types_for_diet(eff_diet)


def dish_ineligibility_reasons(
    dish: Dish,
    dish_allergens: Sequence[str],
    *,
    eff_diet: str,
    excluded_canonical: Sequence[str],
    unsupported_allergens: Sequence[str],
) -> list[str]:
    reasons: set[str] = set()
    has_allergen_restriction = bool(excluded_canonical) or bool(unsupported_allergens)

    if unsupported_allergens or (has_allergen_restriction and not dish.allergens_metadata_known):
        reasons.add("UNKNOWN_ALLERGEN_POLICY_BLOCK")

    if not dish_matches_diet(dish, eff_diet):
        reasons.add("DIET_CONFLICT")

    if excluded_canonical and set(excluded_canonical).intersection(dish_allergens):
        reasons.add("ALLERGEN_CONFLICT")

    return sorted(reasons)


def allergen_disclaimer_for(dish_allergens: Sequence[str]) -> str | None:
    return ALLERGEN_DISCLAIMER if not dish_allergens else None
