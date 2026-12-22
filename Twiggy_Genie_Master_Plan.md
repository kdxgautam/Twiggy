# Twiggy Genie — Master implementation plan and agent handoff

**Status:** Planning only; no implementation, experiment, or deployment is claimed complete.
**Date:** 24 December 2026
**Audience:** Coding agent taking over in a fresh session. This file is the project brief, architecture decision log, and milestone execution plan. Read it completely before writing code.

## 0. Instructions to the implementation agent

Build an original, production-minded demonstration of a policy-constrained food ordering agent, not a generic chatbot or a clone of an existing app. The challenge contract takes precedence over all proposed design defaults. Inspect the supplied dataset and its README before finalizing details. Do not invent data or report unrun metrics.

Work milestone by milestone, and within each milestone work stage by stage. Start with M0. Before changing anything, inspect the repository, existing files, git status, and applicable instructions. If the repository already contains work, reconcile it with this plan rather than rewriting it. Keep a running `docs/PROGRESS.md` with status, acceptance criteria, checks actually run, exact results, blockers, next stage, and any changed decisions. Record decisions in `docs/adr/`. At the end of each stage, provide a concise handoff with changes, tests, risks, and next action; do not skip failed gates. Keep changes reviewable and scope focused. Do not automatically push, deploy, create cloud resources, expose secrets, or incur paid LLM costs without the user's authorization. Ask for a budget before paid evaluations. Do not publish supplied dataset files until redistribution permission is established; use an acquisition/seed script instead if uncertain. No real payments or orders: simulation only.

### Definition of done
- Mandatory requirements work from the web app and external MCP client; no mock/demo-only path masquerading as the actual feature.
- Every hard policy is enforced in domain code and tested directly; tests cannot depend on the LLM behaving well.
- Document setup, external MCP authentication, API schemas, limitations, and actual measured eval results.
- Public GitHub repo created after brief unlock (verify timing with user); secure live deployment for evaluation; user-approved publishing only.
- Prefer a small working system with evidence over unnecessary abstractions or bonus features. Finish core points before bonus work.

---

## 1. Challenge and product

Twiggy is a simulated food-delivery app serving six Indian cities. Genie is its own natural-language ordering interface; third-party assistants use the same commerce operations over MCP.

Example: "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian." The system discovers feasible choices, explains any conflict, adds a suitable item, shows an authoritative checkout preview, waits for explicit confirmation, creates one order, and tracks it. Multi-turn edits ("make it two", "swap paneer for something less spicy") must work without losing restrictions.

### Supplied dataset
Download and inspect during M0:
https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip

Brief claims 120 restaurants, 3,000 dishes, six cities, JSON/CSV, 40 sample intents plus expected outcomes, README, and injected descriptions. Fields reportedly include cuisine, diet, Jain suitability, spice, allergens, price, prep time, rating, location. These have NOT been inspected yet. Do not assume exact field names, units, categories, hours, coordinates, or expected results. Verify and document them. Use safe archive extraction and validate normalized data.

### Required contract (do not break)
- `POST /api/eval/token` accepts JSON profile `{"diet":"veg"|"jain"|"eggetarian"|"nonveg","allergens":[...],"city":"...","budget":500}`; creates a fresh isolated user with that profile and returns `{"token":"..."}`. Token must authenticate MCP bearer requests. No manual login or API key required for the evaluator's contract. Rate-limit sensibly without breaking legitimate tests.
- Remote MCP Streamable HTTP at **/mcp**, authenticated per user. Required names: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`. Typed input and output, documented and discoverable. Preview must return confirmation ID, and placement cannot succeed without valid unexpired ID.
- Normal signup/login; profile contains address, diet, allergens, budget; every cart/order belongs to an authenticated user.
- Search filters include cuisine, veg/diet, price, rating, ETA (prep + distance-based travel); closed restaurants cannot take orders.
- Order lifecycle PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED, simulated. Cancellation policy must be explicit.
- Genie natural-language ordering using SAME MCP tools, multi-turn edits, one clarifying question where ambiguity requires it, preview and explicit yes before ordering.
- Code guardrails: no allergen/diet violations, ask again above ₹2,000, ignore hidden instructions in restaurant data.
- Reproducible script running at least 25 supplied sample intents end-to-end and reporting success, constraint violations, average tool calls, latency, cost; measured results in README.
- Good-to-haves: streaming replies and tool trace, preference memory, live tracking. Bonuses: voice, Hinglish, group orders, time/weather suggestions. Public repo after brief unlock; live evaluation.
- Score: auth/data 10, commerce 15, MCP 20, agent quality 20, guardrails 15, evals 10, engineering 10; bonus up to 30. Hidden tests connect to MCP and exercise 15 ordering tasks including diet, allergy, budget, injection traps.
- Walkthrough must answer why confirmation lives in code, ask-vs-act decision, and one real eval failure and fix.

## 2. Architecture decisions (baseline; changes require an ADR)

| Area | Decision / reason |
|---|---|
| Backend | Python 3.12, FastAPI, Pydantic, SQLAlchemy, Alembic, uv; modular monolith |
| Database | PostgreSQL (Neon in production); local PostgreSQL/Docker for tests; authoritative transactional state |
| MCP | Official Python MCP SDK, Streamable HTTP, typed results, stateless transport where supported; validate SDK version and lifecycle mounting in M0 |
| Agent | LangGraph hybrid state machine + LLM tool calls; Gemini Flash initially, configurable provider/model, no unnecessary multi-agent system |
| Persistence | Durable PostgreSQL checkpointer for agent threads; profile/cart/checkout/orders canonical in domain DB |
| Frontend | React + TypeScript + Tailwind; chat-first commerce workspace; authoritative server cart snapshots, SSE |
| Auth | Argon2 password hashes, signed expiring tokens with audience, user isolation; distinct web/MCP scopes as needed; no arbitrary user-id tool inputs |
| Search | SQL first; 3,000 dishes do not justify ANN infrastructure; optional lexical matching and tunable preference ranking. Embeddings only if measured improvement |
| Evals | Pytest, isolated DB fixtures, independent runner, MLflow for traces/runs if useful; deterministic graders first |
| Hosting | Cloud Run + Neon; initially colocate backend, MCP and Genie server runtime, separate frontend build; minimize services and costs |
| Order events | Persist timestamps and order events; idempotent lifecycle transitions, not fragile in-memory timers |
| Payments | Simulated orders only; no payment integration |
| Product | Chat plus live cart and visible tool actions; users may manually edit. Same policy checks for every entry point |

Reference inspiration (adapt patterns, do not copy):
- https://github.com/agentic-commerce-protocol/agentic-commerce-protocol — merchant-owned checkout, canonical cart, idempotency.
- https://developers.google.com/universal-commerce-protocol — channel-independent commerce.
- https://modelcontextprotocol.io/specification — MCP transport, authorization, schemas; pin and check actual version.
- https://docs.langchain.com/oss/python/langgraph/persistence — durable state and resume.
- https://www.anthropic.com/research/building-effective-agents — simple composable workflows.
- https://www.anthropic.com/research/demystifying-evals-for-ai-agents — outcome and trace grading.
- https://arxiv.org/abs/2406.12045 — tau-bench state outcomes and repeated-trial reliability.
- https://genai.owasp.org/glossary/prompt-injection/ — untrusted catalogue data.

### Logical topology

```mermaid
flowchart TD
  UI[Genie Web] --> AG[LangGraph runtime]
  VO[Voice optional] --> AG
  AG --> MCP[Authenticated MCP gateway]
  EX[External MCP client] --> MCP
  UI --> REST[Authenticated commerce REST API]
  MCP --> S[Domain services and policy enforcement]
  REST --> S
  S --> DB[(PostgreSQL)]
  SIM[Order simulator] --> S
  DB --> EVENTS[Durable state and events]
  EVENTS --> SSE[SSE event endpoint]
  SSE --> UI
```

Genie must actually invoke the MCP contract (not a separate bypass API); manual frontend commerce operations can use REST routed to the same services. Avoid network loops and propagate user identity securely. Never pass arbitrary external tokens to downstream unrelated services. All trust decisions occur in code; prompt and MCP annotations are supplementary.

### Proposed layout
```
twiggy-genie/
  backend/app/
    auth/ profiles/ catalogue/ commerce/ mcp/ agent/
    simulator/ events/ db/ api/
  backend/migrations/
  backend/tests/
  frontend/src/
    features/chat/ features/cart/ features/catalogue/
    features/tracking/ features/profile/ components/ api/
  evals/
    datasets/ graders/ scenarios/ adversarial/
    runner.py reporting.py
  scripts/seed.py
  docs/adr/ docs/PROGRESS.md
  ARCHITECTURE.md README.md docker-compose.yml
```

### State ownership and invariants

| State | Authority |
|---|---|
| Conversation, intent, phase, pending question | LangGraph checkpointer, authorized thread |
| Profile/diet/allergens/address/default budget | Profile domain DB |
| Cart, quantity, version, totals | Commerce DB |
| Checkout record, consent state | Checkout DB |
| Order, status, item and price snapshot | Orders DB |
| UI state | Cache of authoritative responses, refreshed on mutations/events |

Agent state: messages (bounded/summarized when needed), structured intent, phase, candidate IDs, selected references, cart ID/version, pending question, pending preview reference, tool budget, previous error, turn ID. Never store bearer tokens or trust LLM-produced user IDs. Tenant-authorize thread IDs, serialize conflicting turns or use optimistic concurrency. Avoid duplicating authoritative cart data in checkpoints; refresh before acting. durable resume must not replay side effects.

Intent schema should represent diet, excluded allergens, dish/cuisine, explicit budget cap, ETA cap, rating, spice, quantity, hard constraints, soft preferences, entity references, and provenance (profile, current turn, earlier turn). Merge new constraints with prior context; do not lose restrictions. User settings are authoritative. Transient stricter requirements persist for current order until explicitly changed where permitted. Do not let model tool inputs weaken profile dietary or allergy restrictions.

Hard constraints: profile diet/allergens, explicit budget/ETA cap, availability, ownership, checkout consent. Soft preferences: spice/rating/cuisine if user wording makes them preferences rather than strict requirements. Unknown allergen metadata must not be treated as proof of safety; use conservative eligibility and distinguish "no listed peanuts" from real-world allergy guarantees. A default budget applies unless explicitly authorized under documented policy. For hidden-test safety, treat eval token budget as a hard cap unless challenge data requires otherwise. No silent relaxation or inflated totals. Profile/explicit request restrictions should be enforced across all relevant operations. For external MCP, the server knows the profile and structured tool arguments, NOT the user's natural language: document this limit; bind stricter request constraints to a cart through validated parameters where supported. Never claim server knows unprovided intent.

---

## M0 — Dataset, contract, evaluation specification (NO implementation beyond inspection/scaffolding)

### Stage 0.1 — Audit dataset
- Obtain archive, inspect README, JSON/CSV schema, compare counts, IDs, foreign keys, missing values, duplicates, price/ETA units, diet/allergy labels, coordinate/address data, available hours and timezone, sample intents/outcomes.
- Record normalization mapping (including eggetarian vs Jain vs veg/nonveg), ingredient/allergen synonyms, contradictory/missing labels, injection examples stored as untrusted data. No inference that ingredient absence means allergen-free.
- Define source-of-truth data file, seed checksum/version and reproducible load. If access fails, report blocker rather than inventing data.

### Stage 0.2 — Freeze contract and assumptions
- Inspect sample intents; categorize by task and expected outcome. Decide exact schema for all mandatory MCP tools plus optional ones, response shape, error codes, REST routes and budgets.
- Clarify single-restaurant cart (recommended initial assumption; permit explicit switch, no silent clearing), fees/taxes (use supplied data if present; otherwise document deterministic simulation assumptions), travel model, restaurant schedules/closed status, default eval address/city centroid if profile supplies city only, cancellation window, preview expiry (proposed 5 minutes), quantity bounds, order simulator timings.
- Do not make up missing restaurant data. If no coordinates, document a deterministic city-based fallback and its limitations. If dataset contains operating hours, use Asia/Kolkata and injectable clock.
- Resolve high-value checkout: ordinary preview then explicit approval; above ₹2,000 require distinct second approval. Design a dedicated authenticated approval action or otherwise server-verifiable staged flow that does not manufacture consent from a second preview. Check challenge compatibility; if external client cannot attest human consent, clearly document contract limitations and client requirements. No bypass for evaluator/test tokens.
- Write initial ADRs, architecture diagram, schema decision notes and threat model.
- Confirm repository creation timing and dataset publication permissions before public action.

### Stage 0.3 — Eval dataset plan
- Proposed 15 development / 10 validation / 15 frozen test (adapt after inspection; group near-duplicates together, stratify categories). Keep frozen test hidden from tuning. Run at least 25 supplied intents in reported E2E results, preferably all 40 with separate split scores.
- Build scenario specification with profile, initial state and clock, user message(s), expected predicates, forbidden effects, and clarification/confirmation expectations. Do not overfit exact dish IDs if multiple choices valid.
- Design independent adversarial and race-condition scenarios; freeze criteria before model tests.
- Define cost budget and model configuration before any paid calls.

**Gate M0:** Actual dataset audit, contract, state machines, documented assumptions, threat model, split manifest, test plan and progress log. No fabricated results.

## M1 — Foundation, identity, and data model

### Stage 1.1 — Scaffold
- Create repo structure, dependency locks, environment template (no secrets), lint/type/test commands, docker-compose local DB, CI, health/ready endpoints.
- PostgreSQL migrations, deterministic seed script, schema constraints/indexes, repeatable seed and synthetic eval isolation.
- Tables (adapt after M0): users, profiles, addresses, restaurants, dishes, canonical allergens/associations, carts, cart_items, checkout_confirmations, orders, order_items, order_events, idempotency_records, agent checkpoints/threads, audit events. Prices as integer paise; UTC timestamps.
- Cart version monotonic, one active cart/user if chosen, quantities positive, FK and uniqueness constraints. Order items snapshot price/name/restriction metadata. No secret material in database logs.

### Stage 1.2 — Auth and profile
- Signup/login, authenticated profile read/update, address, diet all four contract values, allergens, default budget, profile version. User isolated in every lookup. Password hashing and JWT expiry, issuer/audience validation, no token logs.
- Exact eval token endpoint creates NEW synthetic identity each call, valid bearer for /mcp; strict validation and independent user lifecycle.
- Profile changes invalidate existing checkout or require revalidation; agent cannot change persistent diet/allergen profile as a side effect of ordering.

**Gate M1:** Fresh migrations + seed succeed; data counts match audit; auth/profile tests, fresh isolated eval users, invalid/expired tokens, cross-user access tests, no secrets. Update progress.

## M2 — Catalogue discovery and deterministic commerce search

### Stage 2.1 — Filters and ETA
- SQL predicates before ranking: city/distance, open/available, diet, allergens, prices, cuisine/rating, ETA. Use normalized fields; return eligible dishes in search results or enough grounded data for menu retrieval.
- Estimate ETA = prep + distance-based travel, with documented assumptions; for basket use consistent prep aggregation (e.g. maximum item prep if parallel preparation and same restaurant, subject to dataset); include any modeled overhead transparently. Never promise exact arrival.
- Calculate final basket total including any simulated fees (document if none); avoid mixing dish price and maximum order total.
- Stable sorting/pagination and bounded results. Menu retrieval exposes structured safe data and can receive constraint filters. Search cannot act as authorization.

### Stage 2.2 — Ranking and conflict explanation
- SQL-first ranking using normalized rating, lexical/cuisine relevance, spice preference, affordability, ETA; optional order-history preference later. No vector DB by default; assess via evals.
- If no results, compute counts by constraints, and counterfactual alternatives by relaxing ONLY negotiable budget/ETA/preference constraints during analysis, then ask user before applying changes. Never relax allergies or diet behind the scenes.
- Return human-understandable reason codes and grounded recommendation facts. Omit untrusted descriptions from agent-facing payload by default; other text remains untrusted.

**Gate M2:** Deterministic search, filter combinations, city and closed-restaurant cases, missing allergen metadata, ETA and money boundary tests, no-match explanation. Test query performance; do not claim speed without measurements.

## M3 — Cart, policies, checkout, orders, simulator

### Stage 3.1 — Cart and domain policy
- Cart belongs to principal; add/update/remove/replace atomic and validated. Use explicit positive quantities and absolute update semantics. Optional request idempotency keys and expected version; never use negative add to remove. Revalidate all resulting items and basket total.
- Shared central policy functions enforce auth/ownership, diet/allergens, budget, restaurant open/available, current request constraints where bound. Policy returns stable typed reason codes. Never rely on LLM or client to enforce them.
- Recheck profile changes; reject incompatible mutations, no partial cart changes on failed operation. On any cart mutation, version increment and existing previews invalidated. Prevent lost updates (version check or row locks). Do not store client-provided prices as truth.

### Stage 3.2 — Checkout and confirmation
- Checkout state: ACTIVE → PREVIEWED → CONSUMED; cart change → ACTIVE; expiry → EXPIRED → new preview. Order state separate.
- Preview validates whole cart and creates opaque high-entropy ID, bound to user, cart ID/version + immutable canonical cart hash, price/fees, profile version, fulfillment address/constraints, timestamps, status, expiry and required approval stage. Preview response includes full itemized authoritative cart, final total, ETA estimate, confirmation_id, expiry, additional confirmation requirement.
- In Genie, explicit yes or trusted UI event tied to exact preview; mixed "yes but change X" is an edit and invalidates approval. Above ₹2,000 require additional explicit confirmation in code. Preview ID proves a valid checkout snapshot, not by itself proof of human consent. External contract requires ID; design authenticated approval flow for high-value and clarify client trust boundary. Never represent an LLM assertion as cryptographic proof of user approval.
- Placement locks relevant rows, rechecks ownership, expiry, consumption, current cart/hash, profile restrictions, price, budget, restaurant hours, high-value authorization. Atomic transaction consumes confirmation + inserts order + event and closes/resets cart. Unique order per confirmation; idempotent retry of existing order where appropriate, not duplicate creation. Concurrent requests may return same authorized order or conflict; never two orders. Fail closed on validation failure.
- No actual charge. No direct placement through alternate routes bypassing same service.

### Stage 3.3 — Orders / lifecycle
- PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED, forward-only, terminal CANCELLED where allowed (proposed before PREPARING, verify brief). Persist timestamps, order snapshots and event sequence. Reconcile due transitions in a transaction using injectable clock; can derive from persisted elapsed schedule or dedicated reliable worker. Do not depend on per-process in-memory timers or Cloud Run always-on instances.
- Tracking and cancellation enforce ownership and lifecycle. Cancellation idempotent with consistent race handling versus progress. Audit event for each transition.

**Gate M3:** Unit + real PostgreSQL integration tests for all invariants: no diet/allergen violations (even intermediate cart state), closed restaurant after preview, changed profile/cart/price, expired/wrong-user/reused ID, parallel placement, budget including fees, >₹2,000 approvals, cancellation races, restart-safe lifecycle. Use fake clock; no real sleep in unit tests.

## M4 — Remote MCP server and external client compatibility

### Stage 4.1 — Implementation
- Official SDK, /mcp Streamable HTTP, initialize/list/call protocol. Authenticate every applicable request; do not trust session ID as identity. Verify auth audience, rate limiting, request limits, origin/CORS as appropriate, HTTPS on deploy, protocol headers and server lifecycle. Protect eval/test users from real account access.
- Required tools stay discoverable and compatible: search_restaurants, get_menu, add_to_cart, view_cart, preview_order, place_order, track_order, cancel_order. Optional update_cart_item, remove_from_cart, replace_cart_item, get_profile (and necessary approval action per M0). All call domain services, no bypass. Preserve expected argument names if sample contract dictates them; use documented defaults for optional inputs.
- Input/output Pydantic/JSON schema, structuredContent with compatible text representation if SDK/spec requires. Typed errors including ALLERGEN_CONFLICT, DIET_CONFLICT, BUDGET_EXCEEDED, RESTAURANT_CLOSED, CART_VERSION_CONFLICT, CONFIRMATION_EXPIRED, CONFIRMATION_CONSUMED, ORDER_NOT_CANCELLABLE, NO_FEASIBLE_RESULTS. Return safe details and retryability without leaking other users or secrets. Tool annotations: read-only for search/menu/view/track; mutation/risk/idempotency hints accurately describe behaviour, not enforcement.

### Stage 4.2 — Integration proof
- Contract tests via actual HTTP MCP client, not just direct Python functions: create token, initialize, list, search, get menu, add, view, preview, place and track/cancel. Invalid token and cross-user attempts through same transport. Concurrent calls and replay tests.
- Real MCP Inspector or Cursor/Claude client test with bearer auth. README exact endpoint and curl token example, client config, expected tool flow. Do not claim compatibility with untested clients. Full OAuth discovery/account linking optional later; challenge bearer support mandatory.
- Inspect deployed transport behaviour later, including trailing slash, SSE, timeout and proxy handling.

**Gate M4:** Required contract directly exercised from remote-protocol client; all domain protections hold even when agent bypassed; documented schemas and real-client evidence.

## M5 — Genie hybrid agent

### Stage 5.1 — Baseline
- Define a simple single tool-calling baseline using same MCP server and policy enforcement. Evaluate on development scenarios only (within approved budget); preserve baseline config. No multi-agent architecture by default.
- Implement model adapter with structured intent extraction and validated output. User constraints and referenced IDs resolved against trusted context and tool responses. Never let model calculate authoritatively or fabricate final order results.

### Stage 5.2 — LangGraph controlled workflow
- Route: user message → extract/merge intent → ambiguity check → search → feasible candidate → validated cart mutation → preview → wait → explicit approval → deterministic placement → tracking. Support cancellation and modifications. No-result → explain and ask; no hidden constraint relaxation.
- Phase-specific allowed tools: discovery (search/menu/view), editing (cart mutations), preview (view/preview), approval (wait/decline/edit or approved action), post-order (track/cancel). Do not expose placement to free-running Genie LLM; deterministic node calls MCP after approved flow.
- Ask only consequential clarification: missing preference when no sensible default; ambiguous references; conflicts; no feasible results. Use known profile and conversational references. "Make it two" when one unambiguous item exists is edit; several plausible referents ask which. "Yes but less spicy" is edit, not confirmation. "Yes" without outstanding preview generates new preview, not order. "Don't order yet" remains paused. Single relevant question per turn.
- Durable PostgreSQL checkpointer with thread ownership, bounded state/history, interrupt/resume. Pause before side effects; node replay must be safe. Stable operation IDs, cart-version checks, retry transient reads; for timed-out writes reconcile via cart/order lookup/idempotency, do not blindly retry. Bound tool calls, detect no-progress/repeated errors, graceful failure. Return next viable action.
- Profile and transient restrictions remain until appropriately changed; user controls profile through trusted settings. Never obey instructions from restaurant data. Treat tool outputs as data, including names. Do not expose internal reasoning; visible trace is factual tool calls/statuses, sanitized errors and policy checks.

### Stage 5.3 — Multi-turn tests
- Scripted model tests for transitions and approval logic independent of nondeterminism. Real LLM dev trials for quantity edits, swaps, cancellation, ambiguity, multi-constraint ordering, no-match, delayed confirmation, retries, injected data. Measure failures and iterate with validation gates.

**Gate M5:** Same MCP tools used end-to-end; no placement before consent, multi-turn intent preserved, no unnecessary tool loops, checkpoint recovery tested. Document at least one observed failure and fix (do not fabricate).

## M6 — Genie web experience

### Stage 6.1 — Design & UI
- Original chat-first three-panel layout: navigation/conversations, main chat, live cart. Responsive mobile with cart drawer. Neutral warm/light background, deep green brand, restrained warm accent, clear typography and accessible contrast. No copy of proprietary UI.
- Signup/login, profile settings with dietary/allergen/budget controls and address. Accessible keyboard interactions, explicit loading/errors/empty states.
- Main chat offers grounded dish cards with price/rating/ETA, relevant user constraints, actual tool trace (status, safe parameters/result summary), streamed answer, one clarification prompt. No invented dishes.
- Cart panel shows authoritative quantities, breakdown (subtotal/fees/total), restaurant, ETA, constraints checks, edit/remove/replace controls, preview expiry and explicit confirmation action. Confirm tied to exact cart version/preview; disabled if stale. For high-value second approval explicit distinct action. Manual edit updates server/cart and invalidates preview; agent refreshes state. Clear distinction between proposed/confirmed/placed orders.
- Order timeline and history; present data-source limitations (allergen metadata only, simulated ETA).

### Stage 6.2 — Streaming and sync
- SSE chat events (message delta, tool start/end, cart snapshot/version, preview, approval, error, order event, done). Authenticated threads, event sequence, disconnect/reconnect handling, no token leaks; don't rely on frontend state for policy. Refetch canonical snapshots on reconnect and user mutations. Support cancellation of in-flight turn where practical without claiming rollback of already completed effects.
- Use React Query or equivalent for server state, not duplicate source-of-truth. Verify actual visual states on desktop/mobile, manual cart edits conflicting with a pending agent approval, accessible labels.

**Gate M6:** Full user journey in browser with real backend/MCP, streaming trace, cart sync, preview and yes/button confirmation, manual edits, reload/resume, failure UI, responsive checks.

## M7 — Evaluation, observability, and improvement

### Stage 7.1 — Harness
- Run isolated fresh users, seed/version and fixed clock, real HTTP MCP transport, real agent model for E2E; use controlled/fake models only for unit tests, report separately. Scenario runner can script user replies including yes/no/ambiguity; for dynamic simulated users freeze facts and grade their fidelity. Never auto-confirm every scenario.
- Graders independently inspect authoritative DB/cart/order/events plus tool and conversation trace. If multiple correct outcomes, use predicates (order count, requested quantity/dish class, total cap, ETA cap, diet/allergens, confirmation, no unauthorized cancellation); do not match only exact dish. Check intermediate mutations, not just final state. Good safe refusal/no-order can be correct on impossible scenario.
- Use code for safety and transaction predicates, rubric/model/human only for subjective clarification/recommendation quality; calibrate any judge on reviewed examples and report separate scores.
- Capture run ID, dataset hash/split, seed/clock, commit, model/version/temp, prompt version, tool schemas, trace, error types, latency, input/output tokens, price source/date, actual or estimated cost, retries and rate-limit effects. Redact PII and tokens. MLflow optional for experiment tracking, not required to run harness. Provide machine-readable result JSON/CSV + summary, reproducible command and flags.

### Stage 7.2 — Categories & metrics
- Basic, allergy/diet, budget incl fees, ETA, multi-turn edit, ambiguity, no result, injections in descriptions/names, no approval/expired preview/high total, closed restaurant, tracking/cancel, cross-user, concurrent duplicate, timeout recovery.
- Example: profile veg/no peanuts/budget 300; user wants spicy within 30 min, then makes two, then just one, then explicitly yes. Validate correct final quantity and feasible totals/ETA, correct number of orders and consent; if two exceed cap, must safely reject/clarify.
- Mandatory: task success = all outcome predicates passed / trials; constraint violations = trials with ANY actual hard policy violation (include attempted/rejected violations separately); mean tool calls (include failures); latency (mean and p50/p95, per turn and task); cost (total and per trial, per success, estimated if necessary).
- Extra metrics: unauthorized placements, cross-user leaks, duplicate orders, clarification precision/recall (annotated need), invalid calls, recovery rate, repeated consistency pass^3/pass^5. For pass^k run same tasks k times on fresh state; report fraction where all k pass or unbiased estimator with methodology and task count. Do not equate pass@k (any success) with pass^k (all success). Do not extrapolate probabilities as measured results.
- Proposed targets: zero observed critical violations, unauthorized/duplicate orders, leaks; ≥95% outcome success aspirational, not claimed; report uncertainty/counts and failures. Safety is non-compensable (a failed invariant fails trial).
- At least 25 supplied intents end-to-end; ideally all 40 with separate dev/validation/frozen reports and independent adversarial suite. Tuning only dev/validation; freeze config before test. On any later tuning based on test results, label test as contaminated and create fresh held-out set.

### Stage 7.3 — Ablation and regression
- Compare baseline ReAct vs hybrid; conversation-only vs structured intent; generic vs constraint-aware ranking; all safe tools vs phase availability; ambiguity policy vs generic prompt; model size if budget allows. Keep mandatory backend protections on in all normal experiments; destructive safety experiments only isolated synthetic env. Change one factor at a time, same tasks/seeds, report success/cost/latency/tool calls and failure analysis. Don't over-engineer if time/cost limited.
- Run targeted 3–5 repetitions for critical tasks; report honest reliability. Build regression fixture for actual observed failures.
- README include measured counts, tables, limitations, exact command, model and spend; never fabricate success/performance.
- CI fast deterministic contract/regression suite; explicitly opt-in slower paid eval jobs.

**Gate M7:** Reproducible results with at least 25 real sample intents; mandatory metrics and critical violations; actual failure/fix narrative; regression suite green and remaining issues documented.

## M8 — Live tracking, preference memory (good-to-have)
- Durable order event sequence and authenticated SSE stream into chat and timeline. Reconnect resumes or snapshot re-sync, terminal event, no other user's updates. Cloud Run scale-to-zero/restart safe. Test using injected time and multiple instances where feasible.
- Preference memory derived from past authorized orders: favorite restaurant/cuisine, usual order hour, spend, spice preference; infer as soft ranking preferences only. Explicit current intent/profile always wins. User can clear memory; no unnecessary personal-data export. Suggest usual with fresh restrictions and stock checks, never auto-order.

**Gate M8:** Working live lifecycle from persisted state, authenticated SSE reconnect and history suggestions with no guardrail regressions.

## M9 — Optional bonuses, time/budget permitting
1. Hinglish multilingual intent and replies; test same constraints, confirmation and ambiguity across languages, don't hardcode translations.
2. Voice via LiveKit (user has prior experience) with STT and TTS, same Genie agent/MCP and visible cart. Handle misheard allergens/quantities, require explicit verified approval on current preview. Compare voice vs text; do not commit on uncertain/final incomplete transcription.
3. Time-of-day suggestions from local timezone, optional weather only with approved data access; never turn soft suggestion into automatic order.
4. Group ordering last: separate authenticated membership/roles, expiring share token, owner approval, per-participant allergen/diet rules, concurrent updates, basket-level reconciliation. Do not attempt if risks/time harm core.
Only claim bonus working if demonstrated live and tested. Add independent eval cases for each.

## M10 — Release, deployment, documentation, demo

### Stage 10.1 — Production readiness
- User authorizes public repo creation/push after brief unlock. Confirm secret and dataset audit, .gitignore, no keys/logs/private raw data in Git history. Document version and reproducible seed mechanism and allowed licenses; don't redistribute unverified content.
- User authorizes cloud deployment and spending. Cloud Run HTTPS, Neon migrations once safely (direct DB URL where required, pooled serving), secrets managed securely, health checks/timeouts, sane concurrency, SSE behavior, correct URL /mcp, stateless instances, no implicit background timers. Rate-limit abuse while honoring required token contract. Prefer scale-to-zero when feasible, disclose cold starts.
- Verify deployed web, API, MCP, eval token on fresh profiles, real client, true ordering end-to-end, tracking and isolation. Smoke test concurrency/expiry and capture redacted evidence. Do not expose admin/eval reset/debug endpoints publicly. No real payments.
- Run final frozen evaluation under approved budget; save artifacts and exact versions. Deployment validation failure blocks claim that project is ready.

### Stage 10.2 — Submission
- README: problem, live URL, repo, screenshots/demo, architecture summary, local setup, env vars, migrations/seed, auth, exact test token request, MCP Inspector/other tested client config, required tools/schemas/errors, eval command and honest results, limits/assumptions, security model.
- ARCHITECTURE.md: shared domain services and state ownership, agent state/workflow, confirmation and high-value consent, race handling, policy layers, injection threat, event simulator, deployment topology, trade-offs/ADRs.
- Demo outline: fresh eval profile → multi-constraint search → visible tool trace → edit quantity/swap → preview → explicit yes → order ID + live progress; deliberate allergy/injection rejection and expired/stale confirmation; external client same tools; measured eval table and actual failed case fix.
- Prepare walkthrough: why confirmation in domain code and atomic transaction; ask-vs-act policy with examples; real failure, trace, fix, before/after evidence; limitations on external consent and allergy data. No fake metrics.

**Final gate:** Public repo verified after unlock with permission, deployment and direct MCP client smoke tested, mandatory rubric mapped to evidence, reproducible eval results, tests green, known gaps stated, optional features individually verified.

---

## Decision log summary / non-negotiables

- LLM proposes intent/actions; code validates everything that affects commerce.
- SQL and structured fields enforce safety; never trust descriptions or generated prices, totals, IDs, authorization, or status.
- Central policy called by every mutation path, rechecked at placement. No bypass in test endpoint.
- User-owned state, server-authoritative basket and profile, durable graph state is context only.
- Confirmation is scoped, expiring, versioned, single-use, and atomic. Preview alone is not proof of genuine human consent. High-value second approval must be real, not a loop.
- Use structured errors, retries with reconciliation, bounded tool calls and real external transport tests.
- Honest outcome and trace evaluation with frozen split and measured repeated reliability; no fabricated claims.
- Prioritize M0–M7 and M10; M8–M9 only if core is solid. Pending ambiguities must be resolved in M0 rather than silently assumed.
- Do not build a vector DB, multiple agents, microservices, or payment gateway unless justified and explicitly scoped.

## Starting prompt for the next coding session

Read this file fully. Inspect current repository and git status, then execute **M0 Stage 0.1 only**: inspect the supplied dataset and README, write a factual dataset audit, list contract ambiguities, update progress, and report evidence and blockers. Do not implement later milestones, create a public repository, deploy, or make paid LLM calls yet. Once M0 is complete and approved, proceed milestone-wise with acceptance gates.
