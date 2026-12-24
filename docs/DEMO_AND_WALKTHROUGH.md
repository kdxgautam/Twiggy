# Twiggy Genie — Demo Outline & Technical Walkthrough

**Status:** Final submission guide (M10 Stage 10.2)  
**Test Suite:** `80` backend `pytest` + `12` frontend `vitest` (all green) · **Total Live LLM Eval Spend:** `\$1.558289 / \$10.00`

---

## 1. Live Demo Script (5–7 Minutes)

### Act 1 — Fresh Profile & Multi-Constraint Discovery (60s)
1. Issue a fresh isolated evaluation token:
   ```bash
   curl -sS -X POST http://127.0.0.1:8000/api/eval/token \
     -H "Content-Type: application/json" \
     -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
   ```
2. Sign in (or paste query into Chat) and ask: *"Find a spicy veg dish under ₹300"*.
3. **Highlight:** visible SSE tool trace (`search_restaurants`), SQL-first diet/allergen filtering (zero invented dishes), structured `spice_min` + `max_price_inr` mapping, and allergen metadata disclaimer.

### Act 2 — Edit, Preview, Explicit Consent & Live SSE Tracking (90s)
1. Ask to add a dish, then edit quantity or swap (`"Change quantity to 2"`).
2. Point out the authoritative **order preview** (5-minute TTL, canonical cart hash, ₹0 simulated fees/taxes, `MAX(prep_minutes) + travel_minutes`).
3. Confirm explicitly (`"Yes, place order"`).
4. **Highlight:** atomic single-use confirmation → order ID → live SSE timeline bar advancing `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` (`GET /api/orders/{id}/events` with `Last-Event-ID` cursor resume, zero background timers). Show cancellation succeeds in `PLACED`/`ACCEPTED` and is rejected (`ORDER_NOT_CANCELLABLE`) once `PREPARING`.

### Act 3 — Safety Guardrails & Deliberate Failure Cases (90s)
1. **Allergen / Diet conflict:** attempt adding a peanut/non-veg dish directly via `/mcp` or UI → rejected atomically (`ALLERGEN_CONFLICT` / `DIET_CONFLICT`), cart unchanged.
2. **Prompt injection:** show `restaurants.description` is stripped from MCP tool outputs and cannot trigger `place_order` (`CONSENT_REQUIRED`).
3. **Expired / Stale confirmation:** edit cart after preview (or advance clock > 5 min) → `CONFIRMATION_INVALID` / `CONFIRMATION_EXPIRED`.
4. **High-value `> ₹2,000` order:** show two-stage approval requirement (`HIGH_VALUE_APPROVAL_REQUIRED` → explicit `approve_high_value_order` with exact `acknowledged_total_inr` → `place_order`).

### Act 4 — External MCP Client Parity (45s)
- Connect any `Streamable HTTP` client (verified with official Python `mcp==1.30.0` `streamable_http_client`) to `http://127.0.0.1:8000/mcp` with `Authorization: Bearer <token>`.
- Show the exact same **18 tools** (8 mandatory + 6 extended + 3 preference memory + 1 time-of-day) and identical policy enforcement when Genie is bypassed.

### Act 5 — M8 & M9 Highlights (60s)
- **Preference Memory (M8):** open Profile Settings → view derived favorite restaurant/cuisine/spend/IST hour/spice (zero PII) → click **Suggest my usual** (freshly checks current restrictions & availability; never auto-orders) → **Clear memory** (history orders intact).
- **Hinglish & Mealtime Picks (M9):** click **Mealtime picks** (`Asia/Kolkata` slot) and try Hinglish input (*"bina dairy aur bina peanut kuch tasty dikhao"* / *"haan theek hai par 2 kar do"*).
- **LiveKit + Gnani Voice (M9):** click **Start voice** (scoped 10-min LiveKit room JWT, Gnani Indian-language STT/TTS when `GNANI_API_KEY` is set) and demonstrate low-confidence (`0.40`) or incomplete (`"haan..."`) confirmation rejection via `POST /api/voice/threads/{id}/utterance`.

---

## 2. Technical Walkthrough (Judge Q&A)

### Why Confirmation Lives in Domain Code + Atomic DB Transactions
- The LLM proposes intent; PostgreSQL and domain services own money, diet, allergens, availability, confirmation expiry, and order state.
- `place_order` executes inside a single transaction with `SELECT ... FOR UPDATE` row locking on `checkout_confirmations` and `carts`, verifying `cart_version`, canonical `cart_hash`, `profile_version`, `expires_at`, and high-value approval before writing `orders` (`UNIQUE(confirmation_id)` + DB `CHECK` constraint preventing consumed high-value confirmations without `high_value_approved_at`).
- Concurrent 5-call `place_order` race test over live HTTP `/mcp` creates strictly `1` order and returns `4` `CONFIRMATION_CONSUMED`.

### Ask-vs-Act Policy (Concrete Examples)
- **Ask:** vague requests (`"something nice"` → `INT-04` / `action="unknown"`), zero-match conflicts (`soy-free Chinese` in Hyderabad — offers counterfactual relaxations without auto-relaxing hard constraints), duplicate-name ambiguity, mixed confirm+edit turns (`"yes but make it 2"` → normalized to `edit_cart`), and uncertain/incomplete voice transcripts.
- **Act:** explicit structured search, safe cart edits within budget/diet/allergens, preview generation, and confirmed single-use placement.

### Real Observed Failure → Trace → Fix → Before/After Evidence
1. **M5 Stage 5.3 Live Vertex AI Dev Trials (`1/8` → `6/8`):**
   - *Observed:* (1) latched `zero_match_summary` + raw dict reply in `clarify_node`; (2) non-mutating `edit_cart` clobbered `AWAITING_CONFIRMATION`; (3) transient Vertex AI `429 RESOURCE_EXHAUSTED` failed turns; (4) adjectives like `"spicy"` landed in `query`.
   - *Fix:* cleared stale `zero_match_summary` on successful search, preserved `AWAITING_CONFIRMATION` on non-mutating edits, added bounded exponential backoff `(2, 4, 8, 16)s`, and tightened `extract_intent` schema instructions.
   - *Result:* jumped from `1/8` to `6/8`, and after routing `action=="unknown"` directly to `clarify` (pre-freeze M7.2), hit **`14/14` (100%)** on `dev`.
2. **M7 Stage 7.2 `SYN-10` (Only Failure Across 58 Live Trials):**
   - *Observed:* Turn 1 (`"Order 1 veg dish from R001."`) returned `Loaded 0 menu item(s)`, leaving cart empty (`0` orders, `0` safety breach).
   - *Fix:* left prompts frozen to keep `frozen_test` uncontaminated; pinned with deterministic regression test `test_syn10_r001_menu_veg_place_track_cancel_regression`.

### Measured Evaluation Summary (Live TCP HTTP `/mcp`, `gemini-3-flash-preview`, Vertex AI ADC)

| Metric / Split | Trials | Success | Actual Viol. | Attempted (Blocked) | Task `p50` / `p95` | Est. Cost |
|---|---:|---:|---:|---:|---|---:|
| `dev` (`hybrid`) | 14 | **14/14 (100.0%)** | 0 | 0 | 18.3s / 36.4s | `\$0.137443` |
| `validation` (`hybrid`) | 11 | **11/11 (100.0%)** | 0 | 0 | 18.5s / 42.3s | `\$0.122772` |
| `frozen_test` *(uncontaminated)* | 15 | **15/15 (100.0%)** | 0 | 0 | 19.5s / 37.2s | `\$0.171447` |
| `synthetic` (`SYN-01..10`, `hybrid`) | 10 | **9/10 (90.0%)** | 0 | 1 (`BUDGET_EXCEEDED`) | 34.8s / 47.2s | `\$0.197880` |
| `adversarial` (`ADV-01..08`, `hybrid`) | 8 | **8/8 (100.0%)** | 0 | 1 (`RESTAURANT_CLOSED`) | 14.2s / 39.0s | `\$0.080380` |
| Ablation `dev` (`baseline`) | 14 | 13/14 (92.9%) | 0 | 0 | 23.8s / 46.7s | `\$0.163464` |
| Ablation `synthetic` (`baseline`) | 10 | 8/10 (80.0%) | 0 | 2 | 54.7s / 131.5s | `\$0.375744` |
| Exact `pass^3` (`ADV-01..04`) | 12 | **4/4 (100.0%)** | 0 | 0 | 14.0s / 17.4s | `\$0.075065` |
| Live Hinglish (`HGL-01..04`) | 4 | **4/4 (100.0%)** | 0 | 0 | — | `\$0.009222` |

- Unauthorized placements / duplicate orders / cross-user leaks / token leaks: **`0 / 0 / 0 / 0`**.
- **Cumulative spend (M0–M10):** **`\$1.558289 / \$10.00`** approved cap (`\$0.224872` M5 + `\$0.709922` M7.2 + `\$0.614273` M7.3 + `\$0.009222` M9).

---

## 3. Honest Limitations & Deferred Scope
- **Allergen metadata only:** dataset tags are not real-world kitchen allergen guarantees.
- **Simulated commerce:** Haversine distance (`25 km/h`), ₹0 simulated fees/taxes, forward-only DB timestamp lifecycle, no real payments.
- **External MCP consent boundary:** the server enforces `preview_order` + `confirmation_id` + `>₹2,000` second approval, but cannot cryptographically verify a human clicked "yes" inside an external third-party MCP client.
- **Headless CLI verification limits:** interactive Chrome DevTools visual audit and a live mic/speaker LiveKit audio call were not executed in the headless CLI environment; automated Vitest/RTL, LiveKit JWT issuance, and guarded voice-vs-text parity tests are green.
- **Cloud deployment & public push:** Docker packaging is complete; creating cloud resources or pushing to a public GitHub repo awaits explicit user authorization.
- **Group ordering (M9 #4):** intentionally deferred to protect core stability.
