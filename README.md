# Twiggy Genie

Policy-constrained food ordering backend and authenticated remote MCP server (`Streamable HTTP` at `/mcp`) for simulated ordering across six Indian cities.

> **Current status:** **M0–M4 complete** (dataset audit, frozen contracts/ADRs, Python 3.12 + PostgreSQL scaffold, auth/profile, SQL-first catalogue discovery/ranking/conflicts, central policy engine, cart/checkout/orders/simulator, and verified `/mcp` server). **M5–M10** (LangGraph Genie agent, web UI, LLM evaluations, live SSE, deployment) are not yet built. No real payments or orders: simulation only.

## Local Setup

Prerequisites: Docker (with Compose), `uv`, Python `3.12`, and the supplied `twiggy_genie_v1` dataset zip (excluded from git via `.gitignore` pending redistribution permission).

```bash
# 1. Start PostgreSQL 16 (host port 5439; creates twiggy_genie and twiggy_genie_test)
docker compose up -d --wait

# 2. Configure environment (copy template and set a strong local JWT secret)
cp .env.example .env

# 3. Install locked Python 3.12 backend dependencies
cd backend
uv sync --python 3.12

# 4. Run database migrations
DATABASE_URL="postgresql+psycopg://twiggy:twiggy@localhost:5439/twiggy_genie" uv run alembic upgrade head
DATABASE_URL="postgresql+psycopg://twiggy:twiggy@localhost:5439/twiggy_genie_test" uv run alembic upgrade head

# 5. Seed the catalogue deterministically (SHA-256 verified, idempotent)
uv run python ../scripts/seed.py --archive ../1797832421911-twiggy_genie_v1.zip

# 6. Run the API + MCP server
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Run checks at any time:

```bash
cd backend
uv run ruff check . ../scripts/seed.py
uv run mypy app
uv run pytest -v
```

## Authentication & Eval Token Contract

Obtain a fresh isolated synthetic user and Bearer JWT (valid for `/mcp` and user-scoped commerce REST routes):

```bash
curl -sS -X POST http://127.0.0.1:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Response:

```json
{"token": "<signed-jwt>"}
```

Normal user signup/login live at `POST /api/auth/signup` and `POST /api/auth/login`. Eval tokens carry `aud: ["twiggy-mcp"]` and `scope: "mcp:trade"` and **cannot** mutate persistent diet/allergen profile settings (`PATCH /api/profile` returns `403 FORBIDDEN`).

## Remote MCP Server (`/mcp`)

- **Endpoint:** `http://127.0.0.1:8000/mcp` (both `/mcp` and `/mcp/` accepted directly with zero `307` redirect)
- **Transport:** Streamable HTTP (`stateless_http=True`, `json_response=True`) via official Python `mcp==1.30.0` SDK
- **Auth:** `Authorization: Bearer <token>` required on every request (`401 UNAUTHENTICATED` on missing/invalid/expired tokens; max body `262144` bytes)
- **Safety:** Every tool derives identity from the verified JWT (`user_id` is never a tool parameter). `restaurants.description` is omitted from default tool payloads.

### Available Tools (14 total)

- **Mandatory 8:** `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`
- **Extended 6:** `update_cart_item`, `remove_from_cart`, `replace_cart_item`, `clear_cart`, `get_profile`, `approve_high_value_order`

**Expected order flow:**
1. Discover: `search_restaurants` / `get_menu` (pass `restaurant_id`, e.g. `R001`).
2. Mutate cart: `add_to_cart` (pass `dish_id`, e.g. `D0001`), `update_cart_item`, `replace_cart_item`, `remove_from_cart`, `view_cart`.
3. Preview: `preview_order` returns an authoritative snapshot, `confirmation_id` (`5`-minute TTL), and `requires_high_value_approval`.
4. High-value orders (`total > ₹2,000`): call `approve_high_value_order(confirmation_id, acknowledged_total_inr)` first.
5. Place: `place_order(confirmation_id, idempotency_key?)` atomically consumes the confirmation and creates one simulated order.
6. Post-order: `track_order(order_id)` and `cancel_order(order_id)` (allowed strictly before `PREPARING`).

### Verified Client Compatibility

**Tested end-to-end over TCP loopback** (in [test_mcp_http_integration.py](backend/tests/test_mcp_http_integration.py)): official Python `mcp==1.30.0` `ClientSession` + `streamable_http_client`:

```python
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as hc:
    async with streamable_http_client("http://127.0.0.1:8000/mcp", http_client=hc) as (r, w, _):
        async with ClientSession(r, w) as session:
            await session.initialize()
            tools = await session.list_tools()
            res = await session.call_tool("search_restaurants", {"max_price_inr": 350})
```

For **MCP Inspector** (untested locally in M4 — verify manually when launching UI): select **Streamable HTTP**, URL `http://127.0.0.1:8000/mcp`, and set header `Authorization: Bearer <token>`. Third-party GUI clients (Cursor/Claude Desktop) have not yet been tested against this server.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — topology, PostgreSQL schema, state machines, availability/ETA/pricing, dataset-inconsistency handling
- [docs/contracts.md](docs/contracts.md) — REST & MCP tool schemas, annotations, and error codes
- [docs/policy-and-confirmation.md](docs/policy-and-confirmation.md) — central policy decision table, confirmation & `>₹2,000` protocol, external client trust boundary
- [docs/threat-model.md](docs/threat-model.md) — prompt-injection & security mitigations
- [docs/dataset-audit.md](docs/dataset-audit.md) — factual audit of `twiggy_genie_v1`
- [docs/eval-plan.md](docs/eval-plan.md) — zero-leakage splits, independent suites, metrics, `$10.00` approved eval budget cap (`$0.00` spent)
- [docs/PROGRESS.md](docs/PROGRESS.md) — milestone-wise execution log and measured checks
- [docs/adr/](docs/adr/) — architecture decision records (`ADR-0001`–`ADR-0005`)
