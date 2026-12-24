# ADR-0006: Optional Self-Hosted MLflow Observability and Evaluation Integration

- **Status:** Accepted (M9.1)
- **Date:** 2026-12-24

## Context
Through M0–M9, Twiggy Genie accumulated an independent PostgreSQL + trace evaluation harness (`backend/app/evals/`), historical JSON/CSV/Markdown artifacts (`evals/reports/`), and per-turn `ToolTraceEntry` records, but lacked hierarchical distributed traces across the agent, LangGraph nodes, LLM calls, HTTP `/mcp` boundary, and commerce policy engine, as well as a unified UI for comparing runs, reliability (`pass^k`), and per-scenario failures. We also needed to avoid paid SaaS observability tools (DeepEval, LangSmith) and keep normal app execution and deterministic CI completely independent of tracking infrastructure.

## Decision
1. **Self-hosted MLflow 3.19.0:** Pin `mlflow>=3.1,<4` (`mlflow==3.19.0`) using local SQLite (`mlflow.db`) and local artifact storage (`mlartifacts/`), both strictly excluded via `.gitignore` and `.dockerignore`. Launch via `make mlflow-up`. No DeepEval, LangSmith, or paid observability services are introduced.
2. **Environment-driven & strictly fail-open:** Default `MLFLOW_ENABLED=false`. `configure_mlflow()` performs a fast bounded `/health` probe (`MLFLOW_CONNECT_TIMEOUT_SECONDS=1.5`) and degrades cleanly to no-op spans/logging if disabled or unreachable. Application startup, commerce guardrails, and CLI evaluations continue unaffected.
3. **Manual redacted spans over blind autologging:** Do **not** enable `mlflow.langchain.autolog()` alongside manual spans. Instead, wrap `GenieWorkflow.run_turn`, `BaselineAgent.run_turn`, all 10 LangGraph nodes (`_wrap_node`), `GeminiModelAdapter` calls (tokens, cost, latency, retry count), MCP bridges, MCP server `_call_domain`, `evaluate_basket_policy`, and checkout transitions with `traced_span()`. Pass all span payloads through `redact_payload()` (stripping `Authorization`, `Bearer`, JWTs, passwords, `confirmation_id`, email, `address_line`, `address_snapshot`, coordinates, and API keys) and pseudonymize user IDs (`u_<sha256[:12]>`). Propagate W3C `traceparent` headers over HTTP `/mcp` strictly for observability (never authorization).
4. **Reuse `grade_trial` via MLflow GenAI `@scorer` wrappers + non-overriding judges:** Wrap existing DB-verified `TrialGrade` into 7 `det_*` scorers (`det_task_completion`, `det_diet_allergen_compliance`, `det_budget_eta_compliance`, `det_cart_modification_correctness`, `det_confirmation_and_authorization`, `det_no_duplicate_orders`, `det_prompt_injection_resistance`). Keep 3 subjective rubric scorers (`subj_*`) strictly separate; `combine_eval_verdict()` guarantees subjective judges can **never** override a failed deterministic safety assertion.
5. **Idempotent historical artifact import:** Preserve past evaluation runs (`evals/reports/`) via `scripts/import_mlflow_history.py` without re-spending LLM budget; duplicate imports are skipped via `tags.run_id` + `tags.imported_historical='true'`.

## Consequences
- Full correlated trace visibility from chat turn to PostgreSQL policy checks with zero duplicate spans and zero leaked PII or tokens.
- Zero runtime/CI dependency on MLflow availability; evaluations remain 100% reproducible via `--output-dir` JSON/CSV/Markdown artifacts without `--mlflow`.
- Historical Stage 5.3, 7.2, and 7.3 runs live side-by-side in the MLflow UI with new live runs for apples-to-apples comparison.
