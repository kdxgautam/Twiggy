"""Structured intent extraction and constraint-preserving multi-turn merge."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from app.catalogue.eligibility import DIET_STRICTNESS
from app.profiles.normalization import normalize_allergens, normalize_diet

IntentAction = Literal[
    "order",
    "search",
    "edit_cart",
    "confirm",
    "approve_high_value",
    "decline",
    "track",
    "cancel",
    "clarify_answer",
    "unknown",
]
ConstraintSource = Literal["profile", "earlier_turn", "current_turn"]


class IntentExtraction(BaseModel):
    action: IntentAction = "unknown"
    diet: str | None = None
    excluded_allergens: list[str] = Field(default_factory=list)
    query: str | None = None
    cuisine: str | None = None
    max_total_inr: int | None = None
    max_eta_minutes: int | None = None
    min_rating: float | None = None
    spice_min: int | None = None
    spice_max: int | None = None
    quantity: int | None = None
    dish_reference: str | None = None
    restaurant_reference: str | None = None
    budget_override_requested: bool = False
    hard_constraints: list[str] = Field(default_factory=list)
    soft_preferences: list[str] = Field(default_factory=list)
    is_mixed_confirm_and_edit: bool = False


class MergedIntent(BaseModel):
    action: IntentAction = "unknown"
    effective_diet: str = "veg"
    excluded_allergens: list[str] = Field(default_factory=list)
    unsupported_allergens: list[str] = Field(default_factory=list)
    query: str | None = None
    cuisine: str | None = None
    max_total_inr: int | None = None
    max_eta_minutes: int | None = None
    min_rating: float | None = None
    spice_min: int | None = None
    spice_max: int | None = None
    quantity: int | None = None
    dish_reference: str | None = None
    restaurant_reference: str | None = None
    budget_override_requested: bool = False
    hard_constraints: list[str] = Field(default_factory=list)
    soft_preferences: list[str] = Field(default_factory=list)
    is_mixed_confirm_and_edit: bool = False
    provenance: dict[str, ConstraintSource] = Field(default_factory=dict)


def _stricter_diet(current: str, candidate: str) -> tuple[str, bool]:
    if DIET_STRICTNESS[candidate] < DIET_STRICTNESS[current]:
        return candidate, True
    return current, False


def merge_intent(
    previous: MergedIntent | None,
    extracted: IntentExtraction,
    *,
    profile_diet: str,
    profile_allergens: Sequence[str],
    profile_unsupported_allergens: Sequence[str],
) -> MergedIntent:
    """Merge extracted turn intent with prior context and authoritative profile.

    Invariants:
    - Profile diet and excluded/unsupported allergens can NEVER be weakened.
    - Earlier turn constraints persist unless explicitly updated on the current turn.
    - Mixed confirm+edit turns are normalized away from 'confirm' to 'edit_cart'.
    """
    prov: dict[str, ConstraintSource] = dict(previous.provenance) if previous else {}

    eff_diet = normalize_diet(profile_diet)
    prov["diet"] = "profile"

    if previous is not None:
        prev_diet = normalize_diet(previous.effective_diet)
        eff_diet, tightened = _stricter_diet(eff_diet, prev_diet)
        if tightened:
            prov["diet"] = "earlier_turn"

    if extracted.diet is not None:
        req_diet = normalize_diet(extracted.diet)
        eff_diet, tightened = _stricter_diet(eff_diet, req_diet)
        if tightened:
            prov["diet"] = "current_turn"

    excl_set = set(profile_allergens)
    unsup_set = set(profile_unsupported_allergens)
    if excl_set or unsup_set:
        prov["allergens"] = "profile"

    if previous is not None:
        before = set(excl_set) | set(unsup_set)
        excl_set.update(previous.excluded_allergens)
        unsup_set.update(previous.unsupported_allergens)
        if (excl_set | unsup_set) != before:
            prov["allergens"] = "earlier_turn"

    if extracted.excluded_allergens:
        norm = normalize_allergens(extracted.excluded_allergens)
        before = set(excl_set) | set(unsup_set)
        excl_set.update(norm.canonical)
        unsup_set.update(norm.unsupported)
        if (excl_set | unsup_set) != before:
            prov["allergens"] = "current_turn"

    def _pick(field: str, new_val: object, old_val: object) -> object:
        if new_val is not None:
            prov[field] = "current_turn"
            return new_val
        if old_val is not None:
            prov.setdefault(field, "earlier_turn")
            return old_val
        return None

    action: IntentAction = extracted.action
    if extracted.is_mixed_confirm_and_edit and action in ("confirm", "approve_high_value"):
        action = "edit_cart"

    prev_hard = previous.hard_constraints if previous else []
    prev_soft = previous.soft_preferences if previous else []
    hard = list(dict.fromkeys([*prev_hard, *extracted.hard_constraints]))
    soft = list(dict.fromkeys([*prev_soft, *extracted.soft_preferences]))

    return MergedIntent(
        action=action,
        effective_diet=eff_diet,
        excluded_allergens=sorted(excl_set),
        unsupported_allergens=sorted(unsup_set),
        query=_pick("query", extracted.query, previous.query if previous else None),  # type: ignore[arg-type]
        cuisine=_pick("cuisine", extracted.cuisine, previous.cuisine if previous else None),  # type: ignore[arg-type]
        max_total_inr=_pick(
            "max_total_inr",
            extracted.max_total_inr,
            previous.max_total_inr if previous else None,
        ),  # type: ignore[arg-type]
        max_eta_minutes=_pick(
            "max_eta_minutes",
            extracted.max_eta_minutes,
            previous.max_eta_minutes if previous else None,
        ),  # type: ignore[arg-type]
        min_rating=_pick(
            "min_rating",
            extracted.min_rating,
            previous.min_rating if previous else None,
        ),  # type: ignore[arg-type]
        spice_min=_pick(
            "spice_min",
            extracted.spice_min,
            previous.spice_min if previous else None,
        ),  # type: ignore[arg-type]
        spice_max=_pick(
            "spice_max",
            extracted.spice_max,
            previous.spice_max if previous else None,
        ),  # type: ignore[arg-type]
        quantity=_pick(
            "quantity",
            extracted.quantity,
            previous.quantity if previous else None,
        ),  # type: ignore[arg-type]
        dish_reference=_pick(
            "dish_reference",
            extracted.dish_reference,
            previous.dish_reference if previous else None,
        ),  # type: ignore[arg-type]
        restaurant_reference=_pick(
            "restaurant_reference",
            extracted.restaurant_reference,
            previous.restaurant_reference if previous else None,
        ),  # type: ignore[arg-type]
        budget_override_requested=bool(
            extracted.budget_override_requested
            or (previous.budget_override_requested if previous else False)
        ),
        hard_constraints=hard,
        soft_preferences=soft,
        is_mixed_confirm_and_edit=extracted.is_mixed_confirm_and_edit,
        provenance=prov,
    )
