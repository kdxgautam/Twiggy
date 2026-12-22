# ADR-0002: Availability Modes, ETA Travel Model, and v1 Pricing

- **Status:** Accepted (M0 Stage 0.2)
- **Date:** 2026-12-24

## Context
In the audited dataset, `111` restaurants have `is_open: true` (`99` with `10:00-23:00`, `12` with overnight `18:00-02:00`) and `9` have `is_open: false` (all `10:00-23:00`). `POST /api/eval/token` accepts `city` without street coordinates, and the dataset has no fee or tax schedule while `intents.json` specifies tight `max_total` values (`150`, `300`, `350`).

## Decision
1. **Availability modes:**
   - Default `AVAILABILITY_MODE=challenge`: `restaurant.is_open` is authoritative so automated evaluations are deterministic regardless of wall-clock hour.
   - Optional `AVAILABILITY_MODE=schedule`: enforces `is_open AND within(open_hours, now_ist)` using an injectable clock in `Asia/Kolkata`, supporting overnight windows (`end < start`).
2. **Distance & ETA model:**
   - Haversine great-circle distance (`R = 6371.0 km`) from restaurant `(lat, lng)` to delivery address `(lat, lng)`.
   - When only `city` is supplied (no coordinates), fall back to the audited per-city arithmetic centroid (`docs/dataset-audit.md`), flagged `is_synthetic_centroid = true`.
   - Simulated travel speed: `25.0 km/h`, with `travel_minutes = ceil((distance_km / 25.0) * 60)` and `0` fixed overhead in v1.
   - Basket prep time: `max(item.prep_minutes)` across items in the single-restaurant cart (parallel preparation).
   - `eta_minutes = prep_minutes + travel_minutes` (always labeled an estimate).
3. **Pricing model:**
   - All money stored as integer **paise** (`INR * 100`).
   - v1 simulated `delivery_fee_paise = 0` and `tax_paise = 0`. Schema retains `subtotal_paise`, `delivery_fee_paise`, `tax_paise`, and `total_paise` so fees/taxes can be enabled later without migration.

## Consequences
- Automated tests using `challenge` mode behave identically at any time of day, while schedule logic is still testable deterministically with a fake `Asia/Kolkata` clock.
- ETA math is transparent and reproducible; city-centroid usage is surfaced honestly rather than hidden.
- Zero simulated fees avoid distorting tight `max_total` sample intents (`150`/`300`/`350`) while keeping fee-inclusive policy paths active and tested.
