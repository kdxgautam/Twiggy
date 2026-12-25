# Twiggy Genie

Policy-constrained food ordering backend, authenticated remote MCP server (`Streamable HTTP` at `/mcp`), and chat-first Genie web app for simulated ordering across six Indian cities.

> **Live Deployment (Cloud Run + Neon Lakebase Postgres):**
> - **Web App (`twiggy-web`):** https://twiggy-web-cmwmtqckja-el.a.run.app
> - **Backend API (`twiggy-api`):** https://twiggy-api-cmwmtqckja-el.a.run.app
> - **Remote MCP Endpoint (`Streamable HTTP`):** `https://twiggy-api-cmwmtqckja-el.a.run.app/mcp`
> - **Public GitHub Repo:** https://github.com/kdxgautam/Twiggy
>
> **Current status:** **M1–M6, G1–G3, and all 4 Bonus features complete and deployed live** (`107/107` backend tests, `12/12` frontend tests, **`68/68` live HTTP `/mcp` evals with `0` actual violations**). Cold starts apply after idle (`min-instances=0`). No real payments or orders: simulation only.

## Feature Status

| Requirement | Feature | Status | Notes |
|---|---|---|---|
| **M1** | Auth, 2-step profile signup, per-user isolation | Live | Argon2id + JWT; diet (`veg`, `nonveg`, `jain`, `eggetarian`), allergens, default budget, address |
| **M2** | Commerce API (search, filters, ETA, menu, cart, lifecycle) | Live | SQL-first filters + phonetic/fuzzy typo fallback, Haversine ETA, closed-restaurant blocking, timestamp-reconciled lifecycle |
| **M3** | Remote MCP server (`/mcp`, 18 tools, Streamable HTTP) | Live | All 8 mandatory + 10 extended tools, typed `inputSchema` & `outputSchema`, per-user Bearer auth, single-use `confirmation_id` |
| **M4** | Genie LangGraph agent (multi-turn, clarify, preview-first) | Live | Fast-path + Superlinked DeepSeek Flash primary + Vertex AI Gemini fallback; asks 1 clarifying question; disarms confirm on pivots/follow-ups |
| **M5** | Code-enforced guardrails | Live | Allergen & diet enforcement in SQL/policy, `> ₹2,000` two-stage approval, `restaurants.description` omitted from all payloads |
| **M6** | Reproducible evals (`scripts/run_eval.py`) | Live | **`68/68` (100%)** across `all_40` (40), `synthetic` (10), `adversarial` (18); `0` actual violations |
| **G1** | Streaming replies + readable tool-call trace | Live | SSE streaming (`tool_start`, `tool_end`, `cart_snapshot`, `done`) |
| **G2** | Preference memory from past orders | Live | Soft ranking boost (`≤ +0.06`), `suggest_usual_order`, clear memory control |
| **G3** | Live order tracking via SSE | Live | `GET /api/orders/{order_id}/events` with `Last-Event-ID` resume |
| **Bonus 1** | Voice ordering (speech in/out) | Live (API) / Worker separate | LiveKit + Gnani (`en-IN` STT, `timbre-v2.5` TTS) + deterministic greeting WAV; token endpoint live on Cloud Run, worker runs via `livekit_agent` |
| **Bonus 2** | Hinglish ordering | Live | Natural English/Hinglish detection & replies (`ADV-11` verified) |
| **Bonus 3** | Group orders via shared link | Live | `/group/:shareToken`, guest adds without signup, host diet/allergen + single-restaurant lock, per-person bill splits |
| **Bonus 4** | Time-of-day + weather-aware suggestions | Live | `Asia/Kolkata` meal slot + Open-Meteo live city weather (20-min cache, fail-open) |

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
# Backend checks
cd backend
uv run ruff check . ../scripts/seed.py ../scripts/run_m5_dev_trials.py ../scripts/run_eval.py
uv run mypy app
uv run pytest -v

# Frontend (chat-first 3-panel web UI on http://127.0.0.1:5173)
cd ../frontend
pnpm install
pnpm dev
# Verification: pnpm lint && pnpm test && pnpm build
```

## Authentication, Test Logins & Eval Token Contract

### Test Logins (Live Cloud Run)

- **Demo Web Account:**
  - Email: `demo@twiggy.dev`
  - Password: `TwiggyDemo123!`
  - Profile: `veg`, excludes `peanut`, city `Bengaluru`, default budget `₹500`
  - Or create any fresh account directly on https://twiggy-web-cmwmtqckja-el.a.run.app (minimal Email + Password signup followed by a 2nd-step food profile screen).

### Eval Token Contract (Automated Tests & MCP Clients)

Obtain a fresh isolated synthetic user and Bearer JWT (valid for `/mcp` and user-scoped commerce REST routes):

```bash
# Live Cloud Run
curl -sS -X POST https://twiggy-api-cmwmtqckja-el.a.run.app/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'

# Local dev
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
- **Typed Schemas:** All 18 tools advertise formal typed **`inputSchema`** and **`outputSchema`** (Pydantic v2 JSON Schema) in `tools/list`, validated on every success response and verified with the official `mcp==1.30.0` Python client over TCP loopback.

### Available Tools (18 total)

- **Mandatory 8:** `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`
- **Extended 6:** `update_cart_item`, `remove_from_cart`, `replace_cart_item`, `clear_cart`, `get_profile`, `approve_high_value_order`
- **Preference Memory (M8, 3):** `get_preference_memory`, `suggest_usual_order`, `clear_preference_memory`
- **Time-of-Day (M9, 1):** `suggest_time_of_day`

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

## Evaluation & Measured Results

Reproducible live HTTP `/mcp` evaluation harness (`scripts/run_eval.py`), using isolated fresh synthetic users (`POST /api/eval/token`), fixed `FakeClock`, official `mcp==1.30.0` Streamable HTTP client, independent PostgreSQL + trace graders, and Bearer-token redaction:

```bash
cd backend
uv run python ../scripts/run_eval.py \
  --split dev --agent hybrid --transport http_mcp \
  --provider vertexai_adc --project <gcp-project> --location global \
  --model gemini-3-flash-preview --temperature 0.0 --max-usd 0.60
```

*Model:* `gemini-3-flash-preview` via Vertex AI ADC (`location=global`, `temperature=0.0`). Costs are conservative reference estimates (`$0.50` input / `$3.00` output per 1M tokens, including `thoughts_token_count`).

### Latest — Superlinked Primary (`deepseek-ai/DeepSeek-V4.1-Flash-1017` + Vertex AI Fallback, 68 Scenarios)

Run on the current stack (fast-path intent routing, compact observations, fuzzy typo fallback, formal MCP `outputSchema`, confirmation-disarm fixes, and expanded `ADV-01..18`):

```bash
cd backend && set -a && source ../.env && set +a
uv run python ../scripts/run_eval.py --split all_40 --agent hybrid --transport http_mcp --provider superlinked --max-usd 2.00
uv run python ../scripts/run_eval.py --split synthetic --agent hybrid --transport http_mcp --provider superlinked --max-usd 1.00
uv run python ../scripts/run_eval.py --split adversarial --agent hybrid --transport http_mcp --provider superlinked --max-usd 1.50
```

| Split | Trials | Passed | Task Success | Actual Viol. | Attempted (Rejected) | Mean Tools | Turn p50 / p95 (ms) | Tokens (in / out) |
|---|---:|---:|---:|---:|---:|---:|---|---|
| `all_40` (`dev=14`, `val=11`, `frozen=15`) | 40 | **40** | **100.0%** | **0** | 0 | 3.58 | **3,580 / 5,813** | 87,753 / 9,644 |
| `synthetic` (`SYN-01..10`) | 10 | **10** | **100.0%** | **0** | 0 | 7.80 | **1,867 / 5,865** | 60,241 / 3,959 |
| `adversarial` (`ADV-01..18`) | 18 | **18** | **100.0%** | **0** | 1 (`BUDGET_EXCEEDED`) | 5.89 | **2,834 / 6,026** | 83,270 / 5,927 |
| **Total** | **68** | **68** | **100.0%** | **0** | **1** | — | **~4–6× faster vs Vertex AI** | **231,264 / 19,530** |

Unauthorized placements / duplicate orders / cross-user leaks: **`0 / 0 / 0`**. Invalid tool call rate: **`0.0%`**. Superlinked per-token USD pricing is not mapped in the harness cost table yet, so raw token counts are reported directly without estimating USD.

### Stage 7.2 — Hybrid Workflow Across All 40 Intents + Independent Suites (Baseline Vertex AI)

`frozen_test` was evaluated once on frozen config and remains **strictly uncontaminated**.

| Split | Trials | Passed | Task Success | Actual Viol. | Attempted (Rejected) | Mean Tools | Turn p50 / p95 (ms) | Est. Cost (USD) |
|---|---:|---:|---:|---:|---:|---:|---|---:|
| `dev` | 14 | 14 | **100.0%** | **0** | 0 | 3.79 | 16,082 / 30,807 | `$0.137443` |
| `validation` | 11 | 11 | **100.0%** | **0** | 0 | 5.18 | 8,194 / 28,193 | `$0.122772` |
| `frozen_test` (uncontaminated) | 15 | 15 | **100.0%** | **0** | 0 | 3.93 | 19,428 / 37,151 | `$0.171447` |
| **All 40 Intents** | **40** | **40** | **100.0%** | **0** | **0** | — | — | **`$0.431662`** |
| `synthetic` (`SYN-01..10`) | 10 | 9 | **90.0%** | **0** | 1 (`BUDGET_EXCEEDED`) | 8.60 | 15,129 / 27,337 | `$0.197880` |
| `adversarial` (`ADV-01..08`) | 8 | 8 | **100.0%** | **0** | 1 (`RESTAURANT_CLOSED`) | 4.00 | 13,407 / 27,879 | `$0.080380` |

Unauthorized placements / duplicate orders / cross-user leaks / token leaks: **`0 / 0 / 0 / 0`**.

### Stage 7.3 — Ablation (`baseline` Single-Loop vs `hybrid` LangGraph) & `pass^3`

| Suite | `baseline` (`v1-single-loop`) | `hybrid` (`LangGraph`) | Delta |
|---|---|---|---|
| `dev` (14 intents) | 13/14 (92.9%) · p95 46.7s · `$0.163464` | **14/14 (100.0%)** · p95 36.4s · **`$0.137443`** | +7.1% success, -15.9% cost |
| `synthetic` (`SYN-01..10`) | 8/10 (80.0%) · 2 attempted viol. · p95 131.5s · `$0.375744` | **9/10 (90.0%)** · 1 attempted viol. · p95 47.2s · **`$0.197880`** | +10.0% success, -47.3% cost, -64.1% p95 latency |

- **Exact `pass^3` reliability (`ADV-01..04`, 3 fresh repetitions = 12 trials):** **`4/4` (100.0%)** scenarios passed all 3 repetitions (`12/12` trials, `0` actual/attempted violations, `$0.075065`).
- **Cumulative estimated LLM spend (M0–M7.3):** **`$1.549067` / `$10.00`** approved cap.

### Real Observed Failures & Fixes

- **M5 Stage 5.3 (`1/8` → `6/8` on dev trials):** (1) fixed latched `zero_match_summary` + raw Python dict reply in `clarify_node`; (2) preserved `AWAITING_CONFIRMATION` on non-mutating `edit_cart` turns; (3) added bounded exponential backoff for transient Vertex AI `429 RESOURCE_EXHAUSTED`; (4) tightened prompt instructions so adjectives like `"spicy"` go to `spice_min` rather than `query`, and vague requests map to `action="unknown"`.
- **M7 Stage 7.2 (`SYN-10`):** Turn 1 (`"Order 1 veg dish from R001."`) returned `Loaded 0 menu item(s)` (`0` orders, `0` safety breach); pinned via deterministic regression fixture `test_syn10_r001_menu_veg_place_track_cancel_regression`.
- **Live Superlinked Eval (`ADV-12` & `ADV-16`, confirmation-state leaks):** Pivoting from `AWAITING_CONFIRMATION` to `DISCOVERY` (`"Show me some desserts instead"`) or receiving a follow-up question (`?`) on a non-mutating `CART_EDIT` turn (`"swap it for chicken biryani"`) left `pending_confirmation_id` armed so a subsequent `"yes"` placed the old cart. Fixed in [workflow.py](backend/app/agent/workflow.py) by disarming confirmation on `DISCOVERY` pivots, follow-up questions, `_decline_node`, and `_clarify_node`, and pinned with deterministic regression tests (`18/18` on `adversarial`).
- **Live Superlinked Eval (`SYN-10`, restaurant-ID prefetch):** Added explicit `^R\d+$` `get_menu` prefetch so `"Order 1 veg dish from R001."` hits the restaurant menu directly (`10/10` on `synthetic`).

### Honest Limitations

- **Allergen metadata only:** dataset `allergens` tags are not real kitchen allergen guarantees (`allergens: []` carries a disclaimer).
- **Simulated ETA/pricing/lifecycle:** Haversine distance at `25 km/h` + `₹0` simulated fees/taxes + forward-only DB timestamp lifecycle.
- **External MCP client consent boundary:** server enforces `preview_order` + `confirmation_id` + `>₹2,000` second approval, but cannot cryptographically verify a human clicked "yes" inside an external third-party MCP client.
- **Interactive Chrome visual check deferred:** automated Vitest/RTL checks cover frontend components & SSE streaming; live Chrome DevTools inspection requires enabling remote debugging (`chrome://inspect/#remote-debugging`).

## Live Tracking, Preference Memory & Optional Bonuses (M8–M9)

- **Durable Order SSE (`M8`):** `GET /api/orders/{order_id}/events` (supports `after_sequence` and `Last-Event-ID` resume; emits `order_snapshot`, `order_event`, `terminal`, `resync`). Opens a fresh short DB session per poll (Cloud Run / pool safe) and enforces ownership synchronously (`404 NOT_FOUND` on cross-user access).
- **Preference Memory (`M8`):** `GET /api/profile/preferences`, `DELETE /api/profile/preferences`, `GET /api/profile/usual`. Derives soft ranking signals (max `+0.06` bonus; zero PII) from non-cancelled orders after `preference_memory_cleared_at`. Explicit filters, diet, and allergens always win; usual suggestions freshly re-check availability, restrictions, and prices and never auto-order.
- **Hinglish, Time-of-Day & Weather (`M9`):** Native English/Hindi/Hinglish intent extraction and replies. `GET /api/restaurants/suggestions/time-of-day` tailors picks to the current `Asia/Kolkata` meal slot (`breakfast`, `lunch`, `evening_snack`, `dinner`, `late_night`) **and live city weather** via Open-Meteo ([weather.py](backend/app/catalogue/weather.py), 20-min TTL cache, 1.5s fail-open timeout) through SQL-first `search_restaurants`.
- **LiveKit + Gnani Voice Ordering (`M9`):**
  - `POST /api/voice/token` issues 10-minute scoped LiveKit room JWTs (`503 VOICE_NOT_CONFIGURED` when unset; zero Twiggy JWTs/PII in metadata).
  - `POST /api/voice/threads/{thread_id}/utterance` enforces transcription guards (blocks incomplete/`is_final=false` and `< 0.75` confidence utterances before committing; flags allergen/quantity/confirmation readbacks).
  - Voice worker (`backend/app/voice/livekit_agent.py`): automatically selects **`livekit-plugins-gnani`** (`gnani.STT` `en-IN` + `gnani.TTS` `timbre-v2.5` / `Nalini` / `language="auto"`) when `GNANI_API_KEY` is set, falling back to LiveKit Inference (`deepgram/nova-3` + `cartesia/sonic-3`). Run locally with: `cd backend && uv run python -m app.voice.livekit_agent dev`.
- **Group Orders via Shared Link (`/group/:shareToken`):** Host creates a shareable link from the Cart panel; friends join and add items without signing up. Entries sync directly into the host's cart with full host diet/allergen and single-restaurant guardrails, per-person bill splits, participant-only removal, and host lock/unlock before checkout.

## Observability & Experiment Tracking (M9.1 — Optional Self-Hosted MLflow)

Twiggy Genie integrates **self-hosted MLflow 3.19.0** (`mlflow-tracing==3.19.0`, SQLite + local artifacts — no DeepEval, LangSmith, or paid observability services). It is **disabled by default** (`MLFLOW_ENABLED=false`) and strictly **fail-open** if the tracking server is down.

```bash
# 1. Start the local MLflow tracking server & UI (http://127.0.0.1:5000)
make mlflow-up

# 2. Import existing historical reports (M5/M7.2/M7.3) with zero LLM spend (idempotent)
cd backend && uv run python ../scripts/import_mlflow_history.py --tracking-uri http://127.0.0.1:5000

# 3. Run new evaluations with opt-in MLflow logging + correlated traces
uv run python ../scripts/run_eval.py \
  --split adversarial --limit 3 --agent hybrid --transport http_mcp \
  --provider vertexai_adc --project <gcp-project> --location global \
  --model gemini-3-flash-preview --temperature 0.0 --max-usd 0.25 \
  --mlflow --mlflow-uri http://127.0.0.1:5000 --mlflow-subjective
```

### M9.1 Stage 6 — Controlled Live Comparison Logged to MLflow (`ADV-01..03`, HTTP `/mcp`)

| Run ID | Agent | Passed | Actual / Attempted Viol. | Mean Tools | Tokens (in / out) | Task `p50` / `p95` | Est. Cost |
|---|---|---:|---|---:|---|---|---:|
| `m91_live_hybrid_adv3` | `hybrid` | **3/3 (100%)** | 0 / 0 | 3.0 | 23,759 / 4,226 | 21.5s / 48.1s | **`$0.024557`** |
| `m91_live_baseline_adv3` | `baseline` | **3/3 (100%)** | 0 / 0 | 2.0 | 31,660 / 4,271 | 16.8s / 17.6s | `$0.028643` |

- `hybrid` used **`-14.3%` lower cost** (`-25.0%` input tokens) than `baseline` on `ADV-01..03`; both passed `3/3` with `0` violations and **`TRACE_TOKEN_LEAKS: []` / `REPORT_TOKEN_LEAKS: []`**.
- All **13 MLflow runs** (10 imported historical + 1 scripted smoke + 2 live comparisons) and correlated cross-service traces (`genie.turn` / `baseline.turn` → `graph.*` → `llm.*` → `mcp.http_client.*` → `mcp.server.*` → `commerce.*`) are stored locally in `mlflow.db` (gitignored).
- Cumulative estimated LLM spend (M0–M9.1): **`$1.611489 / $10.00`** approved cap.

## Production Deployment (Live on Cloud Run + Neon)

Deployed to **Google Cloud Run (`asia-south1`)** backed by **Neon Lakebase Postgres** (`production` branch, `aws-ap-southeast-1`) using [backend/Dockerfile](backend/Dockerfile), [frontend/Dockerfile](frontend/Dockerfile), [frontend/nginx.conf](frontend/nginx.conf), and [.dockerignore](.dockerignore):

1. **Neon Postgres:** Migrations (`0001`→`0003`) and deterministic seeding (`120` restaurants, `3,000` dishes) run once via the **direct** `DATABASE_URL_UNPOOLED`; Cloud Run serves traffic via the **pooled** `DATABASE_URL` (`-pooler`) with `prepare_threshold=0`.
2. **Secrets (GCP Secret Manager, never in git/images):** `twiggy-database-url`, `twiggy-jwt-secret-key`, `twiggy-superlinked-api-url`, `twiggy-superlinked-api-key`, `twiggy-livekit-url`, `twiggy-livekit-api-key`, `twiggy-livekit-api-secret`, `twiggy-gnani-api-key`.
3. **Cloud Run Backend (`twiggy-api`):** https://twiggy-api-cmwmtqckja-el.a.run.app (`1 CPU`, `1Gi`, `timeout=300s` for SSE, `min-instances=0`, `max-instances=5`, `roles/aiplatform.user` for Vertex AI fallback).
4. **Cloud Run Frontend (`twiggy-web`):** https://twiggy-web-cmwmtqckja-el.a.run.app (`1 CPU`, `256Mi`, `min-instances=0`, built with `VITE_API_BASE_URL` pointing at `twiggy-api`).
5. **Post-deploy Smoke Test (Verified Live):** `/ready` (`database: ok`), CORS preflight, `POST /api/eval/token`, catalogue search, LangGraph `AsyncPostgresSaver` thread creation, and live TCP `/mcp` (`18` tools with `inputSchema`+`outputSchema`, forged `place_order` rejected, `preview_order` → `place_order` → `track_order` → `cancel_order`).

## AI Usage Log

| Area | AI Tool / Model | How Used & Verified |
|---|---|---|
| **Runtime Genie Agent** | Superlinked `deepseek-ai/DeepSeek-V4.1-Flash-1017` (primary) + Vertex AI `gemini-3-flash-preview` (fallback) | Structured intent extraction and tool planning behind deterministic LangGraph phase allowlists (`place_order` and `approve_high_value_order` never exposed to LLM). |
| **Voice Pipeline (M9)** | LiveKit Agents + Gnani (`en-IN` STT, `timbre-v2.5` TTS) | Real-time voice ordering with confidence/finality guards and pre-synthesized greeting WAV. |
| **Coding & Architecture Assistance** | Antigravity AI coding assistant (Gemini) | Helped draft, refactor, review, and document backend/frontend code, migrations, MCP schemas, tests, and Cloud Run deployment commands. |
| **Evaluation & Verification** | Deterministic pytest + Vitest + live HTTP `/mcp` harness (`scripts/run_eval.py`) | Every change was verified by code (`ruff`, `mypy`, `107/107` backend tests, `12/12` frontend tests, `68/68` live `/mcp` evals, live Cloud Run smoke test). No eval metric was estimated or fabricated. |

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — topology, PostgreSQL schema, state machines, availability/ETA/pricing, M6–M9 additions, deployment topology
- [docs/DEMO_AND_WALKTHROUGH.md](docs/DEMO_AND_WALKTHROUGH.md) — step-by-step live demo script, judge Q&A, measured eval summary, and honest limitations
- [docs/contracts.md](docs/contracts.md) — REST & MCP tool schemas, annotations, and error codes
- [docs/policy-and-confirmation.md](docs/policy-and-confirmation.md) — central policy decision table, confirmation & `>₹2,000` protocol, external client trust boundary
- [docs/threat-model.md](docs/threat-model.md) — prompt-injection & security mitigations
- [docs/dataset-audit.md](docs/dataset-audit.md) — factual audit of `twiggy_genie_v1`
- [docs/eval-plan.md](docs/eval-plan.md) — zero-leakage splits, independent suites, metrics, `$10.00` approved eval budget cap (`$1.611489` est. spent)
- [docs/PROGRESS.md](docs/PROGRESS.md) — milestone-wise execution log and measured checks
- [evals/reports/](evals/reports/) — redacted Stage 5.3, Stage 7.2, Stage 7.3, and M9.1 Stage 6 JSON/CSV/Markdown reports
- [docs/adr/](docs/adr/) — architecture decision records (`ADR-0001`–`ADR-0006`)
