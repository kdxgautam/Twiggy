"""Transcription safety guards and concise readback formatting for voice ordering."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from app.agent.workflow import GenieTurnResult

_SENSITIVE_TERM_RE = re.compile(
    r"\b("
    r"peanut|peanuts|nut|nuts|tree\s*nut|dairy|milk|cheese|paneer|egg|eggs|"
    r"gluten|wheat|soy|soya|shellfish|shrimp|prawn|sesame|jain|allerg\w*|bina|"
    r"no\s+\w+|without\s+\w+"
    r")\b",
    re.IGNORECASE,
)

_QTY_OR_CONFIRM_RE = re.compile(
    r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|ek|do|teen|char|paanch|"
    r"yes|confirm|place|order|haan|ha|theek|ok|okay|kar\s*do)\b",
    re.IGNORECASE,
)

_MUTATION_OR_CONFIRM_PHASES = frozenset(
    {"CART_EDIT", "AWAITING_CONFIRMATION", "AWAITING_HIGH_VALUE_APPROVAL"}
)


class VoiceTranscriptAssessment(BaseModel):
    safe_to_commit: bool
    reason: str | None = None
    requires_readback: bool = False
    sanitized_text: str = ""
    confidence: float | None = None
    is_final: bool = True


def assess_voice_transcript(
    text: str,
    *,
    confidence: float | None = None,
    is_final: bool = True,
    phase: str = "INTAKE",
    min_confidence: float = 0.75,
) -> VoiceTranscriptAssessment:
    cleaned = " ".join(text.strip().split())

    if not cleaned or not is_final or cleaned.endswith(("...", "…", "-")):
        return VoiceTranscriptAssessment(
            safe_to_commit=False,
            reason="INCOMPLETE_TRANSCRIPTION",
            requires_readback=True,
            sanitized_text=cleaned,
            confidence=confidence,
            is_final=is_final,
        )

    if confidence is not None and confidence < min_confidence:
        return VoiceTranscriptAssessment(
            safe_to_commit=False,
            reason="LOW_TRANSCRIPTION_CONFIDENCE",
            requires_readback=True,
            sanitized_text=cleaned,
            confidence=confidence,
            is_final=is_final,
        )

    has_sensitive_term = bool(_SENSITIVE_TERM_RE.search(cleaned))
    has_qty_or_confirm = phase in _MUTATION_OR_CONFIRM_PHASES and bool(
        _QTY_OR_CONFIRM_RE.search(cleaned)
    )
    return VoiceTranscriptAssessment(
        safe_to_commit=True,
        reason=None,
        requires_readback=has_sensitive_term or has_qty_or_confirm,
        sanitized_text=cleaned,
        confidence=confidence,
        is_final=is_final,
    )


def build_voice_readback(result: GenieTurnResult, *, requires_readback: bool = False) -> str:
    preview = result.preview_snapshot
    if preview is not None:
        rest = preview.get("restaurant") or {}
        rest_name = str(rest.get("name", "the restaurant"))
        items = preview.get("items") or []
        parts = [f"{it.get('quantity', 1)} {it.get('name', 'item')}" for it in items[:4]]
        if len(items) > 4:
            parts.append(f"and {len(items) - 4} more item(s)")
        items_text = ", ".join(parts) if parts else "your selected items"
        pricing = preview.get("pricing") or {}
        total_inr = float(pricing.get("total_inr", 0.0))
        if result.requires_high_value_approval:
            return (
                f"Preview ready from {rest_name}: {items_text}. "
                f"Total is INR {total_inr:.2f}. "
                "Because this exceeds INR 2,000, please first confirm the high-value approval, "
                "then confirm to place the order. Allergen info is metadata only."
            )
        return (
            f"Preview ready from {rest_name}: {items_text}. "
            f"Total is INR {total_inr:.2f}. "
            "Allergen info is metadata only. Please confirm explicitly to place this order."
        )

    if requires_readback and result.cart_snapshot and result.cart_snapshot.get("items"):
        total_inr = float((result.cart_snapshot.get("pricing") or {}).get("total_inr", 0.0))
        return f"{result.reply} (Current cart total: INR {total_inr:.2f}.)"

    return result.reply
