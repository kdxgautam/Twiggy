# Twiggy Genie — API & MCP Contracts Specification

**Status:** Frozen baseline (M0 Stage 0.2)  
**Date:** 2026-12-24  
**Related documents:** [ARCHITECTURE.md](../ARCHITECTURE.md), [docs/policy-and-confirmation.md](policy-and-confirmation.md), [docs/dataset-audit.md](dataset-audit.md)

---

## 1. Error Envelope & Standardized Error Codes

Every REST API error (`4xx`/`5xx`) and MCP tool error (`isError: true` with structured JSON payload) uses the same typed envelope:

```json
{
  "error": {
    "code": "ALLERGEN_CONFLICT",
    "message": "Dish D0015 contains excluded allergen 'peanut'.",
    "retryable": false,
    "details": {
      "dish_id": "D0015",
      "conflicting_allergens": ["peanut"],
      "source": "profile"
    }
  }
}
```

| Error Code | HTTP Status | Retryable | Trigger |
|---|---:|---|---|
| `UNAUTHENTICATED` | 401 | No | Missing, invalid, wrong-audience, or expired bearer token |
| `FORBIDDEN` | 403 | No | Cross-user access or wrong token scope |
| `VALIDATION_ERROR` | 400 / 422 | No | Malformed schema, invalid enum, negative/zero/excess quantity |
| `NOT_FOUND` | 404 | No | Restaurant, dish, cart item, confirmation, or order does not exist (or not owned by principal — avoid leaking existence) |
| `RATE_LIMITED` | 429 | Yes | Rate limit exceeded (`Retry-After` header set) |
| `DIET_CONFLICT` | 409 | No | Dish violates effective diet (`profile.diet` or stricter `cart.explicit_diet`) |
| `ALLERGEN_CONFLICT` | 409 | No | Dish contains any effective excluded allergen (`profile` or request-bound) |
| `UNKNOWN_ALLERGEN_POLICY_BLOCK` | 409 | No | Profile or request specifies an unsupported allergen not tracked in dataset metadata, or dish has unknown allergen metadata |
| `BUDGET_EXCEEDED` | 409 | No | Basket total exceeds effective hard limit (`explicit_max_total_inr`) or un-authorized `profile.budget` |
| `ETA_EXCEEDED` | 409 | No | Estimated ETA exceeds request-bound `explicit_max_eta_minutes` |
| `RESTAURANT_CLOSED` | 409 | No | Restaurant closed under active availability mode (`is_open=false`, or outside `open_hours` in `schedule` mode) |
| `RESTAURANT_MISMATCH` | 409 | No | Attempted add from a different restaurant without explicit `replace_cart=true` |
| `EMPTY_CART` | 409 | No | `preview_order` called with no cart items |
| `NO_FEASIBLE_RESULTS` | 404 / 200* | No | Search/discovery returned 0 compliant matches (MCP `search_restaurants` returns structured payload with `results: []` and `conflict_summary`; optional error on strict pick) |
| `CART_VERSION_CONFLICT` | 409 | Yes | Caller supplied stale `expected_cart_version` |
| `CONFIRMATION_INVALID` | 400 / 409 | No | Unknown, wrong-user, or invalidated `confirmation_id` |
| `CONFIRMATION_EXPIRED` | 409 | No | `clock >= expires_at` (`> 5 min` old) |
| `CONFIRMATION_CONSUMED` | 409 | No | Confirmation already used for a prior order (different idempotency key) |
| `HIGH_VALUE_APPROVAL_REQUIRED` | 409 | No | `total_paise > 200000` (₹2,000) and confirmation is not in `HIGH_VALUE_APPROVED` state |
| `APPROVAL_AMOUNT_MISMATCH` | 409 | No | `acknowledged_total_inr` does not match authoritative confirmation total |
| `ORDER_NOT_CANCELLABLE` | 409 | No | Order already in `PREPARING`, `OUT_FOR_DELIVERY`, or `DELIVERED` |
| `IDEMPOTENCY_CONFLICT` | 409 | No | Same `idempotency_key` reused with a different request payload hash |

Never include secrets, stack traces, other users' data, or raw SQL errors in `message` or `details`.

---

## 2. Authentication & Eval Token Contract

### 2.1 `POST /api/eval/token` (Mandatory Challenge Contract)

No login or API key required. Rate-limited sensibly (e.g., configurable per-IP limit, generous default so legitimate automated evaluator suites are never throttled).

**Request JSON:**
```json
{
  "diet": "veg",
  "allergens": ["peanut"],
  "city": "Bengaluru",
  "budget": 500
}
```
- `diet` (required): `"veg" | "jain" | "eggetarian" | "nonveg"`
- `allergens` (optional, default `[]`): list of strings; normalized via canonical/synonym table; unsupported allergens stored in `unsupported_allergens` (blocking orders conservatively — see [docs/policy-and-confirmation.md](policy-and-confirmation.md))
- `city` (required): one of `"Bengaluru" | "Mumbai" | "Delhi" | "Hyderabad" | "Chennai" | "Pune"` (case-insensitive normalization; reject unknown city with `422 VALIDATION_ERROR`)
- `budget` (optional, nullable): integer INR (`> 0`); stored as `default_budget_paise = budget * 100`

**Behavior:**
- Creates a brand-new isolated synthetic `users` row (`is_eval_user = true`), `profiles` row, and default `addresses` row using the audited city centroid (`is_synthetic_centroid = true`).
- Returns HTTP `200` (or `201`; exact contract JSON body):
```json
{
  "token": "<signed-jwt>"
}
```
- Token authenticates `Authorization: Bearer <token>` on `/mcp` and user-scoped commerce/order REST endpoints.

### 2.2 JWT Claims

| Claim | Value |
|---|---|
| `sub` | `user_id` (UUID string) |
| `iss` | Configured issuer (`twiggy-genie`) |
| `aud` | `["twiggy-mcp"]` for eval tokens; `["twiggy-web", "twiggy-mcp"]` for web sessions |
| `scope` | `"mcp:trade"` (eval) or `"web:user mcp:trade"` (web) |
| `is_eval_user` | `true` / `false` |
| `iat`, `exp` | Issued-at / expiration (`exp = iat + 3600` for eval tokens, configurable) |
| `jti` | Unique token ID (UUID) |

Algorithm: `HS256` with strong secret from env (or `RS256`/`EdDSA` if asymmetric keys configured). Validate `iss`, `aud`, `exp`, signature, and `sub` on **every** request. Never log raw tokens.

---

## 3. REST API Routes (Web App & Ops)

| Method & Path | Auth | Purpose |
|---|---|---|
| `GET /health` | None | Liveness probe |
| `GET /ready` | None | Readiness probe (DB connectivity) |
| `POST /api/eval/token` | None (rate-limited) | Create isolated eval user & return bearer token |
| `POST /api/auth/signup` | None | Create normal user (Argon2id hash) + profile + default address |
| `POST /api/auth/login` | None | Verify credentials, issue JWT |
| `GET /api/profile` | Bearer | Read authenticated user's profile & default address |
| `PATCH /api/profile` | Bearer | Update `diet`, `allergens`, `default_budget_inr`, address; bumps `profile_version` and invalidates active confirmations |
| `GET /api/restaurants` | Bearer | Browse/search catalogue via shared discovery service |
| `GET /api/restaurants/{restaurant_id}/menu` | Bearer | Get restaurant menu via shared discovery service |
| `GET /api/cart` | Bearer | Authoritative active cart snapshot |
| `POST /api/cart/items` | Bearer | Add item (same domain service as MCP `add_to_cart`) |
| `PATCH /api/cart/items/{dish_id}` | Bearer | Set absolute quantity (`1..50`) |
| `DELETE /api/cart/items/{dish_id}` | Bearer | Remove item |
| `POST /api/cart/clear` | Bearer | Clear active cart |
| `POST /api/checkout/preview` | Bearer | Create checkout confirmation preview |
| `POST /api/checkout/approve-high-value` | Bearer | Explicit second approval for `total > ₹2,000` |
| `POST /api/orders` | Bearer | Place order from `confirmation_id` |
| `GET /api/orders` | Bearer | List authenticated user's orders |
| `GET /api/orders/{order_id}` | Bearer | Read order (reconciles simulator transitions) |
| `POST /api/orders/{order_id}/cancel` | Bearer | Cancel order (strictly before `PREPARING`) |
| `GET /api/orders/{order_id}/events` | Bearer | Authenticated SSE stream of persisted order lifecycle events |
| `POST /api/chat/threads` | Bearer | Create user-owned Genie thread |
| `GET /api/chat/threads` | Bearer | List user-owned threads |
| `GET /api/chat/threads/{thread_id}/messages` | Bearer | Read persisted thread history |
| `POST /api/chat/threads/{thread_id}/turns` | Bearer | Run Genie turn and stream SSE events (`message_delta`, `tool_start`, `tool_end`, `cart_snapshot`, `preview`, `approval_required`, `order_event`, `error`, `done`) |
| `POST /mcp` (and Streamable HTTP session/SSE methods) | Bearer | Remote MCP Streamable HTTP gateway |

---

## 4. Remote MCP Server Contract (`/mcp`)

- **Transport:** Official Python MCP SDK, Streamable HTTP at `/mcp` (stateless transport mode where supported; verify trailing-slash and proxy behavior in M4).
- **Auth:** `Authorization: Bearer <jwt>` required on every request. Session IDs are **never** treated as identity. No tool accepts a `user_id` argument.
- **Output format:** Typed Pydantic schemas producing `structuredContent` plus a concise JSON text mirror for clients reading text content only.
- **Untrusted fields:** `restaurants.description` is **omitted** from default MCP outputs (`search_restaurants`, `get_menu`).
- **Amounts & units:** All prices in MCP inputs/outputs are expressed in **INR rupees** (`integer` or `number` rounded to 2 decimals; domain converts to exact integer paise internally). Distances in `km`, times in `minutes`, timestamps ISO-8601 UTC.
- **Allergen disclaimer field:** Any dish/cart response with empty `allergens: []` includes `allergen_disclaimer: "No listed allergens in dataset metadata; not a real-world allergen-free guarantee."`.

### 4.1 Tool Summary & Annotations

| # | Tool Name | Group | `readOnlyHint` | `destructiveHint` | `idempotentHint` |
|---:|---|---|---|---|---|
| 1 | `search_restaurants` | Mandatory | `true` | `false` | `true` |
| 2 | `get_menu` | Mandatory | `true` | `false` | `true` |
| 3 | `add_to_cart` | Mandatory | `false` | `false` | `false` (unless `idempotency_key` set) |
| 4 | `view_cart` | Mandatory | `true` | `false` | `true` |
| 5 | `preview_order` | Mandatory | `false` | `false` | `false` |
| 6 | `place_order` | Mandatory | `false` | `true` | `true` (per `confirmation_id` / `idempotency_key`) |
| 7 | `track_order` | Mandatory | `true` | `false` | `true` |
| 8 | `cancel_order` | Mandatory | `false` | `true` | `true` |
| 9 | `update_cart_item` | Extended | `false` | `false` | `true` |
| 10 | `remove_from_cart` | Extended | `false` | `true` | `true` |
| 11 | `replace_cart_item` | Extended | `false` | `false` | `false` |
| 12 | `clear_cart` | Extended | `false` | `true` | `true` |
| 13 | `get_profile` | Extended | `true` | `false` | `true` |
| 14 | `approve_high_value_order` | Extended | `false` | `true` | `true` |

All tools set `openWorldHint: false`. Annotations describe behavior only — enforcement lives in domain services.

### 4.2 Detailed Schemas — Mandatory 8 Tools

#### 1. `search_restaurants`
- **Input:**
  - `query?: str` (optional lexical match against restaurant name, cuisine, or dish name)
  - `cuisine?: str`
  - `diet?: "veg" | "jain" | "eggetarian" | "nonveg"` (cannot weaken `profile.diet`)
  - `exclude_allergens?: list[str]` (union with `profile` allergens; never removes profile exclusions)
  - `max_price_inr?: int` (`> 0`, per-dish ceiling filter)
  - `min_rating?: float` (`0.0..5.0`)
  - `max_eta_minutes?: int` (`> 0`)
  - `spice_min?: int` (`0..5`), `spice_max?: int` (`0..5`)
  - `city?: str` (defaults to user's default address city; if different, distance uses requested city centroid only as discovery hint)
  - `include_closed?: bool` (default `false`; closed restaurants flagged `is_open: false`, `accepts_orders: false`)
  - `sort_by?: "relevance" | "rating" | "eta" | "price"` (default `"relevance"`)
  - `limit?: int` (`1..50`, default `10`), `offset?: int` (`>= 0`, default `0`)
- **Output:**
  - `results: list[{restaurant_id, name, city, cuisine, rating, price_band, is_open, accepts_orders, open_hours, distance_km, estimated_eta_minutes, using_city_centroid, matching_dish_count, top_dishes: list[DishSummary]}]` (up to 3 grounded dishes per restaurant; **no `description`**)
  - `total_count: int`, `availability_mode: "challenge" | "schedule"`, `applied_filters: dict`
  - `conflict_summary?: {zero_match_reasons: dict[str, int], negotiable_alternatives: list[CounterfactualHint]}` (populated when `results` is empty; counterfactuals never relax diet or allergens)

#### 2. `get_menu`
- **Input:**
  - `restaurant_id: str` (e.g., `"R001"`)
  - `query?: str`
  - `diet?: "veg" | "jain" | "eggetarian" | "nonveg"` (cannot weaken profile)
  - `exclude_allergens?: list[str]` (union with profile)
  - `max_price_inr?: int` (`> 0`)
  - `spice_min?: int` (`0..5`), `spice_max?: int` (`0..5`)
  - `eligible_only?: bool` (default `true`; if `false`, ineligible dishes return with `eligible: false` and `ineligible_reasons: list[str]`)
  - `limit?: int` (`1..100`, default `50`), `offset?: int` (`>= 0`, default `0`)
- **Output:**
  - `restaurant: {id, name, city, cuisine, rating, price_band, is_open, accepts_orders, open_hours, distance_km, travel_minutes, using_city_centroid}` (**no `description`**)
  - `dishes: list[{id, name, veg_type, jain_friendly, spice_level, allergens, allergen_disclaimer, price_inr, prep_minutes, estimated_eta_minutes, rating, eligible, ineligible_reasons}]`
  - `total_count: int`, `duplicate_name_notice: bool`

#### 3. `add_to_cart`
- **Input:**
  - `dish_id: str` (e.g., `"D0001"`)
  - `quantity: int = 1` (`1..50`; reject `<= 0` — never negative-add to remove)
  - `replace_cart?: bool = false` (must be explicit `true` to switch restaurants)
  - `expected_cart_version?: int`
  - `max_total_inr?: int` (optional request-bound hard budget cap)
  - `max_eta_minutes?: int` (optional request-bound ETA cap)
  - `budget_override_authorized?: bool = false` (only authorizes exceeding soft `profile.budget`, never explicit hard cap or `> ₹2,000` approval)
  - `idempotency_key?: str`
- **Output:** Authoritative `CartSnapshot` (see `view_cart`). Increments `cart_version` and invalidates any active confirmation preview.

#### 4. `view_cart`
- **Input:** `{}` (none)
- **Output (`CartSnapshot`):**
  - `cart_id: str`, `cart_version: int`, `status: "ACTIVE"`
  - `restaurant: {id, name, city, is_open, accepts_orders} | null`
  - `items: list[{dish_id, name, quantity, unit_price_inr, line_total_inr, veg_type, jain_friendly, spice_level, allergens, prep_minutes}]`
  - `pricing: {subtotal_inr, delivery_fee_inr, tax_inr, total_inr}`
  - `eta: {prep_minutes, travel_minutes, estimated_eta_minutes, distance_km, using_city_centroid} | null`
  - `constraints: {profile_diet, effective_excluded_allergens, unsupported_allergens, profile_budget_inr, explicit_max_total_inr, explicit_max_eta_minutes, budget_override_authorized, requires_high_value_approval}`
  - `active_confirmation?: {confirmation_id, status, expires_at, requires_high_value_approval} | null`
  - `allergen_disclaimer: str`

#### 5. `preview_order`
- **Input:**
  - `expected_cart_version?: int`
  - `max_total_inr?: int` (optional; if supplied, tightens/binds hard limit for this preview)
  - `max_eta_minutes?: int` (optional)
  - `budget_override_authorized?: bool = false`
- **Output:**
  - `confirmation_id: str` (opaque 256-bit URL-safe token; stored hashed in DB)
  - `status: "PREVIEWED"`
  - `expires_at: str` (ISO-8601 UTC, `now + 300s`)
  - `cart_version: int`, `cart_hash: str` (SHA-256 hex)
  - `restaurant: {id, name, city, open_hours}`
  - `items: list[{dish_id, name, quantity, unit_price_inr, line_total_inr, allergens}]`
  - `pricing: {subtotal_inr, delivery_fee_inr, tax_inr, total_inr}`
  - `eta: {prep_minutes, travel_minutes, estimated_eta_minutes, distance_km, using_city_centroid}`
  - `delivery_address: {city, address_line, using_city_centroid}`
  - `requires_high_value_approval: bool` (`true` iff `total_paise > 200000`)
  - `next_step: "CALL_PLACE_ORDER_AFTER_USER_YES" | "CALL_APPROVE_HIGH_VALUE_ORDER_THEN_PLACE_ORDER"`
  - `allergen_disclaimer: str`

#### 6. `place_order`
- **Input:**
  - `confirmation_id: str`
  - `idempotency_key?: str`
- **Output (`OrderSnapshot`):**
  - `order_id: str`, `order_number: str`, `status: "PLACED"`
  - `restaurant: {id, name, city}`
  - `items: list[{dish_id, name, quantity, unit_price_inr, line_total_inr}]`
  - `pricing: {subtotal_inr, delivery_fee_inr, tax_inr, total_inr}`
  - `eta: {prep_minutes, travel_minutes, estimated_eta_minutes}`
  - `placed_at: str`, `cancellable_until_status: "ACCEPTED"`
  - `simulation_notice: "Simulated order only — no real payment or delivery."`

#### 7. `track_order`
- **Input:** `order_id: str`
- **Output:**
  - `order_id`, `order_number`, `status`, `cancellable: bool`, `restaurant`, `items`, `pricing`, `eta`, `placed_at`, `cancelled_at`, `cancel_reason`
  - `events: list[{sequence, from_status, to_status, actor_type, reason, occurred_at}]`
  - `simulation_notice: str`

#### 8. `cancel_order`
- **Input:** `order_id: str`, `reason?: str`
- **Output:** Updated `OrderSnapshot` with `status: "CANCELLED"`, `cancelled_at`, `cancel_reason`, and full `events` list. Idempotent if already `CANCELLED`. Fails with `ORDER_NOT_CANCELLABLE` if status is `PREPARING`, `OUT_FOR_DELIVERY`, or `DELIVERED`.

### 4.3 Detailed Schemas — Extended 6 Tools

#### 9. `update_cart_item`
- **Input:** `dish_id: str`, `quantity: int` (`1..50`), `expected_cart_version?: int`, `budget_override_authorized?: bool = false`, `idempotency_key?: str`
- **Output:** Authoritative `CartSnapshot`. Absolute quantity semantics; never deletes on `0` (returns `VALIDATION_ERROR` — use `remove_from_cart`).

#### 10. `remove_from_cart`
- **Input:** `dish_id: str`, `expected_cart_version?: int`, `idempotency_key?: str`
- **Output:** Authoritative `CartSnapshot` (sets `restaurant_id = null` if cart becomes empty).

#### 11. `replace_cart_item`
- **Input:** `old_dish_id: str`, `new_dish_id: str`, `quantity?: int` (default keeps `old_dish_id` quantity, `1..50`), `replace_restaurant?: bool = false`, `expected_cart_version?: int`, `budget_override_authorized?: bool = false`, `idempotency_key?: str`
- **Output:** Authoritative `CartSnapshot`. Atomic swap; if policy fails on `new_dish_id`, cart remains completely unchanged.

#### 12. `clear_cart`
- **Input:** `expected_cart_version?: int`
- **Output:** Empty authoritative `CartSnapshot`.

#### 13. `get_profile`
- **Input:** `{}` (none)
- **Output:** `{diet, canonical_allergens, unsupported_allergens, default_budget_inr, profile_version, default_address: {city, address_line, using_city_centroid}}`. Read-only; agent has **no** tool to mutate persistent `diet` or `allergens`.

#### 14. `approve_high_value_order`
- **Input:** `confirmation_id: str`, `acknowledged_total_inr: float` (`> 2000.0`)
- **Output:** `{confirmation_id, status: "HIGH_VALUE_APPROVED", total_inr, expires_at, high_value_approved_at, next_step: "CALL_PLACE_ORDER"}`
- **Behavior:** Required second approval strictly for orders where `total_paise > 200000`. Must match authoritative confirmation total to the exact paisa (`round(acknowledged_total_inr * 100) == total_paise`). Calling `preview_order` twice does **not** trigger this transition.
