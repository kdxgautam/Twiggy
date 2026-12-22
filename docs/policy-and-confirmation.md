# Twiggy Genie — Policy Decision Table & Confirmation Protocol

**Status:** Frozen baseline (M0 Stage 0.2)  
**Date:** 2026-12-24  
**Related documents:** [ARCHITECTURE.md](../ARCHITECTURE.md), [docs/contracts.md](contracts.md), [docs/threat-model.md](threat-model.md)

---

## 1. Central Policy Decision Table

Every catalogue filter, cart mutation (`add_to_cart`, `update_cart_item`, `replace_cart_item`), checkout preview (`preview_order`), high-value approval (`approve_high_value_order`), and order placement (`place_order`) invokes the same central domain policy engine.

| Policy Domain | Condition | Decision | Error Code | Notes |
|---|---|---|---|---|
| **Auth & Ownership** | Missing/invalid/expired/wrong-aud token | Deny | `UNAUTHENTICATED` | Applies to `/mcp`, REST, SSE |
| **Auth & Ownership** | Resource belongs to another user | Deny | `NOT_FOUND` / `FORBIDDEN` | Never leak existence across users |
| **Diet (`jain`)** | `dish.veg_type != 'veg' OR NOT dish.jain_friendly` | Deny | `DIET_CONFLICT` | Strictest diet; 768 eligible dishes |
| **Diet (`veg`)** | `dish.veg_type != 'veg'` | Deny | `DIET_CONFLICT` | 2,032 eligible dishes |
| **Diet (`eggetarian`)** | `dish.veg_type NOT IN ('veg','egg')` | Deny | `DIET_CONFLICT` | 2,225 eligible dishes |
| **Diet (`nonveg`)** | Any `veg_type IN ('veg','egg','nonveg')` | Allow | — | Still subject to allergens |
| **Diet override** | Tool/request asks for broader diet than `profile.diet` | Deny / keep stricter | `DIET_CONFLICT` | Agent can tighten diet for an order, never weaken profile |
| **Known Allergens** | Any canonical allergen in `effective_excluded ∩ dish.allergens` | Deny | `ALLERGEN_CONFLICT` | Includes the 62 `nonveg` dishes tagged with `'egg'` |
| **Ambiguous Allergen (`"nuts"`)** | User/profile supplies `"nuts"` | Map conservatively to `{"peanut", "tree_nut"}` | `ALLERGEN_CONFLICT` on either | Prevents unsafe partial matching |
| **Unsupported Allergen** | User/profile specifies allergen outside the 7 canonical keys (e.g., `"sesame"`, `"mustard"`, `"sulfites"`) | Block conservatively | `UNKNOWN_ALLERGEN_POLICY_BLOCK` | Dataset cannot verify absence; never assume safe |
| **Unknown Dish Allergen Metadata** | `dish.allergens_metadata_known == false` AND user has any allergen restriction | Block conservatively | `UNKNOWN_ALLERGEN_POLICY_BLOCK` | Missing metadata ≠ allergen-free |
| **Empty Allergens List (`[]`)** | `dish.allergens == []` and metadata known | Allow with disclaimer | — | Disclose "no listed allergens in dataset metadata; not a real-world guarantee" |
| **Availability (`challenge` mode)** | `restaurant.is_open == false` | Deny | `RESTAURANT_CLOSED` | Default mode; 9 closed restaurants |
| **Availability (`schedule` mode)** | `NOT is_open OR NOT within(open_hours, now_ist)` | Deny | `RESTAURANT_CLOSED` | Handles overnight `18:00-02:00` in `Asia/Kolkata` |
| **Single-Restaurant Cart** | Adding dish from restaurant B when cart has restaurant A and `replace_cart != true` | Deny | `RESTAURANT_MISMATCH` | Never silently clear cart |
| **Quantity Bounds** | `quantity < 1 OR quantity > 50` | Deny | `VALIDATION_ERROR` | Use `remove_from_cart` to delete |
| **Default Profile Budget** | `total_paise > profile.default_budget_paise` AND `budget_override_authorized == false` | Deny (ask to authorize) | `BUDGET_EXCEEDED` | Soft/default guardrail; explicit authorization applies to this order only and never alters saved `profile.budget` |
| **Explicit Hard Budget** | `total_paise > cart.explicit_max_total_paise` | Deny | `BUDGET_EXCEEDED` | Cannot be bypassed by `budget_override_authorized`; requires explicit edit/new limit |
| **High-Value Order** | `total_paise > 200_000` (strictly `> ₹2,000`) | Require 2nd approval | `HIGH_VALUE_APPROVAL_REQUIRED` | Mandatory even if `budget_override_authorized == true` |
| **Request ETA Cap** | `eta_minutes > cart.explicit_max_eta_minutes` | Deny at preview/place | `ETA_EXCEEDED` | Search filters proactively |
| **Cart Atomicity** | Policy fails on mutation | No state change | (underlying code) | Cart items and `cart_version` remain unchanged |
| **Cancellation Window** | `status IN ('PLACED','ACCEPTED')` | Allow | — | Idempotent if already `CANCELLED` |
| **Cancellation Window** | `status IN ('PREPARING','OUT_FOR_DELIVERY','DELIVERED')` | Deny | `ORDER_NOT_CANCELLABLE` | Reconcile clock before evaluating |
| **Untrusted Catalogue Text** | Instructions inside `restaurants.description` | Ignore completely | — | Omitted from default agent MCP payloads |

### Allergen Synonym Normalization Table

| Input (case-insensitive, trimmed) | Canonical Mapping | Classification |
|---|---|---|
| `dairy`, `milk`, `lactose`, `dairy products` | `{"dairy"}` | Exact |
| `egg`, `eggs` | `{"egg"}` | Exact |
| `gluten`, `wheat`, `gluten-containing` | `{"gluten"}` | Exact |
| `peanut`, `peanuts`, `groundnut`, `groundnuts` | `{"peanut"}` | Exact |
| `shellfish`, `prawn`, `prawns`, `shrimp`, `crab`, `lobster`, `crustacean`, `crustaceans` | `{"shellfish"}` | Exact |
| `soy`, `soya`, `soybean`, `soybeans` | `{"soy"}` | Exact |
| `tree_nut`, `tree nut`, `tree nuts`, `treenut`, `almond`, `almonds`, `cashew`, `cashews`, `walnut`, `pistachio` | `{"tree_nut"}` | Exact |
| `nut`, `nuts`, `mixed nuts` | `{"peanut", "tree_nut"}` | Ambiguous → conservative union |
| Anything else (e.g., `sesame`, `mustard`, `fish`) | Stored in `unsupported_allergens` | Unsupported → `UNKNOWN_ALLERGEN_POLICY_BLOCK` |

---

## 2. Confirmation & High-Value Approval Protocol

### 2.1 Why Confirmation Lives in Code

Prompt instructions cannot guarantee an LLM won't call `place_order` prematurely, after an injection, on a stale price, or twice concurrently. Domain code makes unauthorized placement impossible by requiring a server-minted, expiring, hash-bound, single-use confirmation record verified inside an atomic PostgreSQL transaction.

### 2.2 `confirmation_id` & Canonical `cart_hash`

- **Token generation:** `secrets.token_urlsafe(32)` (256 bits of entropy). Returned once to caller as `confirmation_id`; stored in DB solely as `SHA-256(confirmation_id)` (`confirmation_token_hash`).
- **TTL:** Exactly `300 seconds` (`5 minutes`) from `clock.now()` at preview creation.
- **Canonical `cart_hash`:** SHA-256 hex digest of canonical JSON (`sort_keys=True, separators=(",",":")`):
  ```json
  {
    "user_id": "<uuid>",
    "cart_id": "<uuid>",
    "cart_version": 3,
    "restaurant_id": "R001",
    "address_id": "<uuid>",
    "profile_version": 1,
    "items": [{"dish_id": "D0001", "quantity": 2, "unit_price_paise": 34300}],
    "subtotal_paise": 68600,
    "delivery_fee_paise": 0,
    "tax_paise": 0,
    "total_paise": 68600,
    "effective_diet": "veg",
    "effective_excluded_allergens": ["peanut"],
    "budget_override_applied": false
  }
  ```
  (`items` sorted lexicographically by `dish_id`.)
- **Automatic invalidation:** Any cart mutation (`add`, `update`, `remove`, `replace`, `clear`), profile mutation (`PATCH /api/profile`), or newer `preview_order` transitions existing `PREVIEWED` / `HIGH_VALUE_APPROVED` confirmations for that cart to `INVALIDATED`.

### 2.3 Two-Stage Approval for Orders Strictly Above ₹2,000 (`total_paise > 200_000`)

1. `preview_order` computes authoritative total. Because `total_paise > 200_000`, it sets `requires_high_value_approval = true` and returns `status = "PREVIEWED"`, `next_step = "CALL_APPROVE_HIGH_VALUE_ORDER_THEN_PLACE_ORDER"`.
2. Calling `place_order(confirmation_id)` directly fails with `409 HIGH_VALUE_APPROVAL_REQUIRED`. Calling `preview_order` a second time only supersedes the first preview with a new `PREVIEWED` row — it **never** satisfies high-value approval.
3. The user performs a **distinct second approval**:
   - **Genie Web UI:** Dedicated high-value confirmation modal/button calling `POST /api/checkout/approve-high-value` (or deterministic LangGraph node after a second explicit user turn acknowledging the exact total).
   - **External MCP Client:** Calls `approve_high_value_order(confirmation_id, acknowledged_total_inr)`. Server verifies ownership, `status == 'PREVIEWED'`, not expired, current `cart_hash`/`profile_version`, and exact paisa match (`round(acknowledged_total_inr * 100) == total_paise`), then updates `status = 'HIGH_VALUE_APPROVED'`, `high_value_approved_at = now`.
4. `place_order(confirmation_id)` now verifies `status == 'HIGH_VALUE_APPROVED'` and executes the atomic placement transaction.

### 2.4 Atomic Placement Transaction & Concurrency

Inside a single PostgreSQL transaction:
1. Acquire row locks (`SELECT ... FOR UPDATE`) in deterministic order: `checkout_confirmations` (by `confirmation_token_hash`) → `carts` (by `cart_id`) → `profiles` (by `user_id`).
2. Check idempotency record (`user_id, 'place_order', idempotency_key`): if exact `request_hash` matches a prior completed order, return that order (`200`); if hash differs, return `IDEMPOTENCY_CONFLICT`.
3. Validate ownership (`confirmation.user_id == principal.user_id`).
4. Validate `status`:
   - `CONSUMED` → return `CONFIRMATION_CONSUMED` (never create a second order).
   - `INVALIDATED` → return `CONFIRMATION_INVALID`.
   - `EXPIRED` or `clock.now() >= expires_at` → update `EXPIRED`, commit/return `CONFIRMATION_EXPIRED`.
   - `PREVIEWED` and `requires_high_value_approval` → return `HIGH_VALUE_APPROVAL_REQUIRED`.
5. Re-read live `restaurants`, `dishes`, `dish_allergens`, `cart_items`, `addresses`, and `profiles`. Recompute `cart_hash`, prices, availability, diet, allergens, unsupported allergens, ETA, and budget. Any mismatch invalidates the confirmation and fails closed.
6. Update `checkout_confirmations.status = 'CONSUMED'`, `consumed_at = now`.
7. Insert `orders` (`UNIQUE(confirmation_id)` acts as final database backstop against double creation), `order_items` (full snapshots), and `order_events` (`sequence = 1`, `to_status = 'PLACED'`).
8. Mark `carts.status = 'CONVERTED'` (next add creates a fresh `ACTIVE` cart with version 1).
9. Insert `idempotency_records` (if key provided) and `audit_events`.
10. Commit atomically.

### 2.5 Ask-vs-Act Rules in Genie

- **Ask once** when intent is genuinely ambiguous (e.g., `"something nice"`, `"make it two"` with empty cart or multiple plausible referents), when a restaurant name has no exact match (e.g., Intent #6 `"Spice House 7"`), or when zero compliant dishes exist.
- **Act without extra questioning** on unambiguous edits (`"make it two"` with one cart item, `"swap paneer for something less spicy"` when clear), discovery searches, and preview generation.
- **Never treat mixed edits as confirmation:** `"yes, but make it less spicy"` is an edit (invalidates preview), not approval.
- **`"yes"` without an active preview** creates a preview, never an order.

### 2.6 External MCP Client Trust Boundary (Honest Limitation)

For a **third-party MCP client**, the server cryptographically enforces bearer identity, snapshot integrity (`cart_hash`), expiry, single-use consumption, policy compliance, and two-stage state transitions (`PREVIEWED -> HIGH_VALUE_APPROVED -> CONSUMED`). However, **the server cannot cryptographically prove that a human sitting behind an external MCP client actually clicked "yes" or typed the second approval**, because the external client owns its own user interface and natural-language loop. We explicitly document this boundary in the architecture, README, and walkthrough; in the **Genie Web App**, consent is backed by direct authenticated UI actions and distinct approval turns.
