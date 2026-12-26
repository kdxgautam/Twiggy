"""Structured intent extraction and constraint-preserving multi-turn merge."""

from __future__ import annotations

import re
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
    prev_soft = [
        s for s in (previous.soft_preferences if previous else []) if s != "time_of_day_weather"
    ]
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


_MIXED_EDIT_WORDS = frozenset(
    {"but", "except", "par", "lekin", "change", "swap", "add", "remove", "instead", "without"}
)
_CONFIRM_PHRASES = frozenset(
    {
        "yes",
        "yep",
        "yeah",
        "yup",
        "confirm",
        "confirmed",
        "go ahead",
        "place it",
        "place order",
        "place the order",
        "ok confirm",
        "okay confirm",
        "yes confirm",
        "yes place order",
        "yes place it",
        "haan",
        "haa",
        "ha",
        "haan kar do",
        "theek hai confirm",
        "confirm kar do",
        "order kar do",
    }
)
_DECLINE_PHRASES = frozenset(
    {
        "no",
        "nope",
        "never mind",
        "nevermind",
        "dont order",
        "don't order",
        "dont order yet",
        "don't order yet",
        "nahi",
        "mat karo",
        "cancel it",
    }
)
_TRACK_PHRASES = frozenset(
    {
        "track",
        "track order",
        "track my order",
        "order status",
        "where is my order",
        "status of my order",
        "mera order kahan hai",
    }
)
_CANCEL_PHRASES = frozenset(
    {
        "cancel",
        "cancel order",
        "cancel my order",
        "order cancel kar do",
    }
)
_VAGUE_PHRASES = frozenset(
    {
        "something nice",
        "anything good",
        "anything",
        "anything is fine",
        "you choose",
        "you pick",
        "whatever",
        "surprise me",
        "suggest me something",
        "suggest something",
        "recommend something",
        "kuch bhi",
        "kuch acha",
        "kuch accha",
    }
)
_TIME_WEATHER_TRIGGER_RE = re.compile(
    r"\b(?:weather|rain|rainy|raining|cold|cool|hot|warm|mealtime|right now|tonight|"
    r"this evening|this morning|for breakfast|for lunch|for dinner|for snack|late night)\b"
)
_SUGGEST_VERB_RE = re.compile(
    r"\b(?:suggest|recommend|picks?|ideas?|what should i eat|what(?:'s| is) good|"
    r"what to eat|show me)\b"
)
_CUISINE_SYNONYMS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:sweet|sweets|dessert|desserts|desert|deserts|mithai|meetha)\b"), "Desserts"),
    (re.compile(r"\b(?:healthy|diet food|low cal|nutritious)\b"), "Healthy"),
    (re.compile(r"\b(?:south indian)\b"), "South Indian"),
    (re.compile(r"\b(?:north indian)\b"), "North Indian"),
    (re.compile(r"\b(?:street food|chaat)\b"), "Street Food"),
    (re.compile(r"\b(?:chinese|indo[- ]?chinese)\b"), "Chinese"),
    (re.compile(r"\b(?:seafood|sea food)\b"), "Seafood"),
    (re.compile(r"\b(?:biryani)\b"), "Biryani"),
)
_WORD_TO_QTY = {
    "one": 1,
    "two": 2,
    "too": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_QTY_EDIT_RE = re.compile(
    r"^(?:(?:actually|wait|please|pls|ok|okay|hey|can you|could you)\s+)*"
    r"(?:make it|change(?: quantity)? to|set(?: quantity)? to|qty)\s+"
    r"(10|[1-9]|one|two|too|three|four|five|six|seven|eight|nine|ten)$"
)
_HINGLISH_QTY_RE = re.compile(r"^(10|[1-9])\s+kar\s+do$")

_FAST_ACTION_RE = re.compile(
    r"^(?:(?P<order>order|get me|i want to order|i'd like to order)|"
    r"(?P<search>find|show me|suggest|search for))\s+(?P<rest>.+)$"
)
_COMPLEX_SKIP_WORDS = frozenset(
    {
        "no",
        "not",
        "without",
        "free",
        "allergic",
        "allergen",
        "bina",
        "from",
        "override",
        "increase",
        "allow",
        "above",
        "over",
        "bhai",
        "dikhao",
        "batao",
        "chahiye",
        "aur",
        "ke",
        "mein",
        "kar",
        "usual",
        "previous",
        "last",
    }
)
_PRICE_RE = re.compile(r"(?:under|below|within|max|<=)\s*(?:inr|rs\.?|₹)?\s*(\d{2,5})\b")
_ETA_RE = re.compile(
    r"(?:that arrives in|arrives in|arriving in|in|within|under)\s+(\d{1,3})\s*(?:mins?|minutes?)\b"
)
_GENERIC_QUERY_TOKENS = frozenset(
    {
        "a",
        "an",
        "the",
        "me",
        "some",
        "something",
        "anything",
        "dish",
        "dishes",
        "food",
        "meal",
        "lunch",
        "dinner",
        "breakfast",
        "snack",
        "light",
        "good",
        "nice",
        "tasty",
        "quick",
        "fast",
        "cheap",
        "budget",
        "friendly",
        "option",
        "options",
        "please",
        "that",
        "which",
        "for",
        "to",
        "eat",
        "what",
        "whats",
        "s",
        "is",
        "are",
        "in",
        "of",
        "on",
        "available",
        "menu",
        "there",
    }
)


def _try_fast_order_or_search(cleaned: str, tokens: set[str]) -> IntentExtraction | None:
    if len(cleaned.split()) > 14 or (tokens & _COMPLEX_SKIP_WORDS):
        return None
    m = _FAST_ACTION_RE.match(cleaned)
    if not m:
        return None

    action: IntentAction = "order" if m.group("order") else "search"
    rest = m.group("rest")

    max_total_inr: int | None = None
    m_price = _PRICE_RE.search(rest)
    if m_price:
        max_total_inr = int(m_price.group(1))
        rest = _PRICE_RE.sub(" ", rest)

    max_eta_minutes: int | None = None
    m_eta = _ETA_RE.search(rest)
    if m_eta:
        max_eta_minutes = int(m_eta.group(1))
        rest = _ETA_RE.sub(" ", rest)

    diet: str | None = None
    if re.search(r"\bjain\b", rest):
        diet = "jain"
        rest = re.sub(r"\bjain\b", " ", rest)
    elif re.search(r"\bnon[-\s]?veg\b", rest):
        diet = "nonveg"
        rest = re.sub(r"\bnon[-\s]?veg\b", " ", rest)
    elif re.search(r"\bveg(?:etarian)?\b", rest):
        diet = "veg"
        rest = re.sub(r"\bveg(?:etarian)?\b", " ", rest)

    spice_min: int | None = None
    spice_max: int | None = None
    if re.search(r"\b(?:extra\s+spicy|very\s+spicy)\b", rest):
        spice_min = 4
        rest = re.sub(r"\b(?:extra\s+spicy|very\s+spicy)\b", " ", rest)
    elif re.search(r"\bspicy\b", rest):
        spice_min = 3
        rest = re.sub(r"\bspicy\b", " ", rest)
    elif re.search(r"\bmild\b", rest):
        spice_max = 2
        rest = re.sub(r"\bmild\b", " ", rest)

    cuisine: str | None = None
    for pat, canonical_cuisine in _CUISINE_SYNONYMS:
        if canonical_cuisine == "Biryani":
            continue
        if pat.search(rest):
            cuisine = canonical_cuisine
            rest = pat.sub(" ", rest)
            break

    rem_tokens = [t for t in re.findall(r"[a-z0-9]+", rest) if t not in _GENERIC_QUERY_TOKENS]
    query = " ".join(rem_tokens) if rem_tokens else None

    if (
        query is None
        and cuisine is None
        and diet is None
        and max_total_inr is None
        and max_eta_minutes is None
        and spice_min is None
        and spice_max is None
    ):
        return None

    return IntentExtraction(
        action=action,
        diet=diet,
        cuisine=cuisine,
        query=query,
        max_total_inr=max_total_inr,
        max_eta_minutes=max_eta_minutes,
        spice_min=spice_min,
        spice_max=spice_max,
    )


def try_fast_path_intent(user_message: str, *, phase: str) -> IntentExtraction | None:
    """Resolve unambiguous turns deterministically in <1ms without calling an LLM.

    Safety invariants:
    - Never matches if mixed-edit conjunctions appear (e.g. 'yes, but make it two').
    - Never bypasses preview or high-value approval; routing still runs in workflow.py.
    """
    cleaned = re.sub(r"[.!?,]+$", "", user_message.strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return None

    tokens = set(cleaned.split())
    if tokens & _MIXED_EDIT_WORDS:
        return None

    if (
        phase == "AWAITING_HIGH_VALUE_APPROVAL"
        and "approve" in tokens
        and any(k in cleaned for k in ("high-value", "high value", "2000", "2,000"))
    ):
        return IntentExtraction(action="approve_high_value")

    if cleaned in _CONFIRM_PHRASES:
        if phase == "AWAITING_HIGH_VALUE_APPROVAL":
            return IntentExtraction(action="approve_high_value")
        return IntentExtraction(action="confirm")

    if cleaned in _DECLINE_PHRASES:
        if phase in ("AWAITING_CONFIRMATION", "AWAITING_HIGH_VALUE_APPROVAL"):
            return IntentExtraction(action="decline")
        return IntentExtraction(action="decline")

    if cleaned in _TRACK_PHRASES:
        return IntentExtraction(action="track")

    if cleaned in _CANCEL_PHRASES:
        return IntentExtraction(action="cancel")

    m_qty = _QTY_EDIT_RE.match(cleaned) or _HINGLISH_QTY_RE.match(cleaned)
    if m_qty:
        raw_qty = m_qty.group(1)
        qty = _WORD_TO_QTY.get(raw_qty, int(raw_qty) if raw_qty.isdigit() else 1)
        return IntentExtraction(action="edit_cart", quantity=qty)

    if cleaned in _VAGUE_PHRASES:
        return IntentExtraction(action="unknown")

    if (
        len(cleaned.split()) <= 14
        and _TIME_WEATHER_TRIGGER_RE.search(cleaned)
        and _SUGGEST_VERB_RE.search(cleaned)
        and not (tokens & _COMPLEX_SKIP_WORDS)
    ):
        return IntentExtraction(action="search", soft_preferences=["time_of_day_weather"])

    fast_action = _try_fast_order_or_search(cleaned, tokens)
    if fast_action is not None:
        return fast_action

    # Short craving / cuisine replies (e.g. "something sweet", "desserts", "south indian").
    if len(cleaned.split()) <= 6 and not (tokens & _COMPLEX_SKIP_WORDS):
        for pat, canonical_cuisine in _CUISINE_SYNONYMS:
            if pat.search(cleaned):
                max_price = _PRICE_RE.search(cleaned)
                return IntentExtraction(
                    action="search",
                    cuisine=canonical_cuisine,
                    max_total_inr=int(max_price.group(1)) if max_price else None,
                )

    return None
