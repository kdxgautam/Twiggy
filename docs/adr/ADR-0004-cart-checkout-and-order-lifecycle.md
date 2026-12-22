# ADR-0004: Single-Restaurant Cart, 5-Minute Confirmation, and Cancellation Window

- **Status:** Accepted (M0 Stage 0.2)
- **Date:** 2026-12-24

## Context
Food-delivery orders normally fulfill from a single restaurant; ETA calculation (`max(prep_minutes) + travel_minutes`) and restaurant availability checks depend on one restaurant per basket. Checkout confirmations must prevent stale/replayed/concurrent placements, and order cancellation needs an explicit cutoff compatible with a simulated lifecycle.

## Decision
1. **Single-restaurant cart:** One `ACTIVE` cart per user (`UNIQUE(user_id) WHERE status = 'ACTIVE'`). Adding a dish from a second restaurant fails with `RESTAURANT_MISMATCH` unless `replace_cart = true` is explicitly passed; never silently clear an existing cart.
2. **5-minute confirmation expiry:** `checkout_confirmations` rows are minted with a 256-bit opaque token (stored hashed as `SHA-256`), bound to canonical `cart_hash` + `cart_version` + `profile_version` + `address_id`, expiring `300 seconds` after creation. Any cart or profile mutation invalidates existing unconsumed previews.
3. **Atomic single-use placement:** `place_order` locks confirmation → cart → profile (`SELECT FOR UPDATE`), re-verifies all live policies and hashes, marks confirmation `CONSUMED`, inserts `orders` (`UNIQUE(confirmation_id)`) + `order_items` + `order_events`, and converts the cart in one transaction.
4. **Cancellation before `PREPARING`:** Users may cancel orders only in `PLACED` or `ACCEPTED`. Cancellation reconciles due simulator transitions under row lock *before* checking status, is idempotent on already-`CANCELLED` orders, and fails with `ORDER_NOT_CANCELLABLE` at/after `PREPARING`.
5. **Simulated lifecycle without in-memory timers:** Order transitions (`PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED`) derive from elapsed `clock.now() - placed_at` and persist atomically to `order_events`.

## Consequences
- No multi-restaurant fee/ETA ambiguity in v1.
- Safe under Cloud Run scale-to-zero, restarts, and concurrent duplicate `place_order` / `cancel_order` requests.
- Clear UX for expired confirmations (re-preview required) and explicit restaurant switching.
