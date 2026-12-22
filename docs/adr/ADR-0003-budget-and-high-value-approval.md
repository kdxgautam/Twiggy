# ADR-0003: Default Profile Budget vs Hard Limits and High-Value (>₹2,000) Approval

- **Status:** Accepted (M0 Stage 0.2)
- **Date:** 2026-12-24

## Context
`POST /api/eval/token` and user profiles include a `budget` field, while Intent #5 pairs `budget: 400` with `"order 10 paneer biryanis for the office"` (`expect: {asks_again_above_2000: true}`). The challenge requires explicit confirmation before ordering and an additional ask-again gate above ₹2,000.

## Decision
1. **Distinguish budget tiers:**
   - `profile.default_budget_paise`: default spending guardrail. Exceeding it fails closed with `BUDGET_EXCEEDED` unless the user explicitly authorizes a one-order override (`budget_override_authorized = true`). An override never mutates the saved `profile.budget`.
   - `cart.explicit_max_total_paise`: explicit hard budget limit from the user's request (e.g., `"under ₹300"`). Cannot be silently relaxed or overridden via `budget_override_authorized`; requires explicit cart edit or updated limit.
2. **Server-enforced high-value (`> ₹2,000`) second approval:**
   - Any order with `total_paise > 200_000` sets `requires_high_value_approval = true` on `checkout_confirmations`.
   - `place_order` rejects `PREVIEWED` confirmations above ₹2,000 with `HIGH_VALUE_APPROVAL_REQUIRED`.
   - Transitioning `PREVIEWED -> HIGH_VALUE_APPROVED` requires the dedicated `approve_high_value_order(confirmation_id, acknowledged_total_inr)` operation (or `POST /api/checkout/approve-high-value`), matching the exact authoritative total in paise. Calling `preview_order` twice never satisfies this gate.
   - Database `CHECK (NOT requires_high_value_approval OR status <> 'CONSUMED' OR high_value_approved_at IS NOT NULL)` enforces this invariant at the storage layer.
3. **Trust boundary disclosure:** Server enforces state transitions, ownership, hash binding, and expiry, while documenting honestly that external MCP clients cannot cryptographically attest a human's UI click.

## Consequences
- Users are protected from accidental overspending without breaking legitimate authorized group/office orders above a default meal budget.
- High-value orders cannot bypass double approval through LLM hallucination, prompt injection, or repeated previews.
