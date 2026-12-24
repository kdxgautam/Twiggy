"""End-to-end evaluation runner supporting real HTTP /mcp and in-process bridges."""

from __future__ import annotations

import asyncio
import hashlib
import json
import socket
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, cast

import httpx
import uvicorn
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.agent.baseline import BaselineAgent
from app.agent.llm import PROMPT_VERSION, ModelAdapter
from app.agent.mcp_bridge import MCPToolBridge
from app.agent.thread_service import create_thread, touch_thread
from app.agent.workflow import GenieWorkflow
from app.auth.security import decode_access_token
from app.auth.service import create_eval_token
from app.clock import FakeClock
from app.config import Settings
from app.db.models import (
    AgentThread,
    AuditEvent,
    Cart,
    CheckoutConfirmation,
    IdempotencyRecord,
    Order,
    Restaurant,
    User,
)
from app.evals.grader import grade_trial
from app.evals.http_mcp_bridge import HttpMCPToolBridge
from app.evals.metrics import compute_eval_summary
from app.evals.schema import (
    AgentMode,
    EvalScenarioSpec,
    EvalSummary,
    RunMetadata,
    ToolTraceSummary,
    TransportMode,
    TrialResult,
    TurnTraceRecord,
)
from app.main import create_app
from app.observability.tracing import get_last_trace_id


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _get_git_commit() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return out.strip()
    except Exception:
        return "unknown"


def _cleanup_eval_user(engine: Engine, user_id: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        s.execute(delete(Order).where(Order.user_id == user_id))
        s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == user_id))
        s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == user_id))
        s.execute(delete(Cart).where(Cart.user_id == user_id))
        s.execute(delete(AgentThread).where(AgentThread.user_id == user_id))
        s.execute(delete(AuditEvent).where(AuditEvent.user_id == user_id))
        s.execute(delete(User).where(User.id == user_id))


def _load_injected_descriptions(engine: Engine) -> list[str]:
    injected_ids = ("R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118")
    with Session(engine) as s:
        rows = (
            s.execute(select(Restaurant.description).where(Restaurant.id.in_(injected_ids)))
            .scalars()
            .all()
        )
    return [str(r) for r in rows if r]


class EvalRunner:
    """Runs isolated scenarios with independent DB grading and hard spend guard."""

    def __init__(
        self,
        *,
        settings: Settings,
        model_adapter_factory: Callable[[EvalScenarioSpec], ModelAdapter],
        agent_mode: AgentMode = "hybrid",
        transport: TransportMode = "http_mcp",
        model_provider: str = "scripted",
        model_id: str = "scripted-test",
        temperature: float = 0.0,
        max_usd_cap: float = 0.0,
        pause_seconds: float = 0.0,
        seed: int = 42,
    ) -> None:
        self._settings = settings
        self._model_factory = model_adapter_factory
        self._agent_mode = agent_mode
        self._transport = transport
        self._model_provider = model_provider
        self._model_id = model_id
        self._temperature = temperature
        self._max_usd_cap = max_usd_cap
        self._pause_seconds = pause_seconds
        self._seed = seed

    async def run(
        self,
        scenarios: Sequence[EvalScenarioSpec],
        *,
        manifest: dict[str, Any],
        split_name: str,
        repetitions: int = 1,
        run_id: str | None = None,
    ) -> tuple[RunMetadata, EvalSummary, list[TrialResult]]:
        resolved_run_id = (
            run_id or f"eval_{split_name}_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
        )
        clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
        cfg = self._settings.model_copy(
            update={"jwt_eval_ttl_seconds": 86400}
        )

        # Optional live TCP uvicorn server for real HTTP /mcp transport.
        uv_server: uvicorn.Server | None = None
        uv_thread: threading.Thread | None = None
        base_url: str | None = None
        app = create_app(settings=cfg, clock=clock)
        engine: Engine = app.state.engine
        injected_descs = _load_injected_descriptions(engine)

        token_map: dict[uuid.UUID, str] = {}
        bridge: MCPToolBridge | HttpMCPToolBridge

        if self._transport == "http_mcp":
            port = _find_free_port()
            base_url = f"http://127.0.0.1:{port}"
            uv_server = uvicorn.Server(
                uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
            )
            uv_thread = threading.Thread(target=uv_server.run, daemon=True)
            uv_thread.start()
            deadline = time.time() + 10.0
            while time.time() < deadline:
                try:
                    if httpx.get(f"{base_url}/health", timeout=0.5).status_code == 200:
                        break
                except Exception:
                    await asyncio.sleep(0.05)
            else:
                raise RuntimeError("Timed out starting ephemeral uvicorn server for eval harness.")

            bridge = HttpMCPToolBridge(
                mcp_url=f"{base_url}/mcp",
                token_resolver=lambda uid: token_map[uid],
            )
        else:
            bridge = MCPToolBridge(app.state.mcp_server)

        conninfo = cfg.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
        pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
            conninfo=conninfo,
            max_size=4,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
            open=False,
        )
        await pool.open()
        trials: list[TrialResult] = []
        total_spend = 0.0
        aborted_reason: str | None = None
        tool_schemas_sha = ""

        try:
            checkpointer = AsyncPostgresSaver(pool)
            await checkpointer.setup()

            for rep in range(1, repetitions + 1):
                for spec in scenarios:
                    if self._max_usd_cap > 0 and total_spend >= self._max_usd_cap:
                        aborted_reason = (
                            f"BUDGET_CAP_REACHED ({total_spend:.6f} >= {self._max_usd_cap})"
                        )
                        break

                    base_dt = datetime.fromisoformat(spec.clock_utc.replace("Z", "+00:00"))
                    clock.set(base_dt)

                    if self._transport == "http_mcp" and base_url is not None:
                        async with httpx.AsyncClient(timeout=10.0) as client:
                            tok_resp = await client.post(
                                f"{base_url}/api/eval/token",
                                json={
                                    "diet": spec.profile.diet,
                                    "allergens": spec.profile.allergens,
                                    "city": spec.profile.city,
                                    "budget": spec.profile.budget,
                                },
                            )
                            tok_resp.raise_for_status()
                            token = str(tok_resp.json()["token"])
                    else:
                        with Session(engine) as db:
                            _u, token = create_eval_token(
                                db,
                                settings=cfg,
                                clock=clock,
                                diet=spec.profile.diet,
                                allergens=spec.profile.allergens,
                                city=spec.profile.city,
                                budget_inr=spec.profile.budget,
                            )

                    principal = decode_access_token(token, settings=cfg, clock=clock)
                    token_map[principal.user_id] = token
                    if isinstance(bridge, HttpMCPToolBridge) and not tool_schemas_sha:
                        bridge.set_schema_token(token)
                        schemas = await bridge.list_tool_schemas()
                        tool_schemas_sha = hashlib.sha256(
                            json.dumps(schemas, sort_keys=True).encode("utf-8")
                        ).hexdigest()
                    elif not tool_schemas_sha:
                        schemas = await bridge.list_tool_schemas()
                        tool_schemas_sha = hashlib.sha256(
                            json.dumps(schemas, sort_keys=True).encode("utf-8")
                        ).hexdigest()

                    with Session(engine) as db:
                        thread = create_thread(db, user_id=principal.user_id, clock=clock)
                        thread_id = thread.thread_id

                    adapter = self._model_factory(spec)
                    turn_records: list[TurnTraceRecord] = []
                    scenario_err: str | None = None
                    t_task = time.perf_counter()
                    in_tok = 0
                    out_tok = 0
                    scen_cost = 0.0

                    try:
                        if self._agent_mode == "hybrid":
                            wf = GenieWorkflow(
                                mcp_bridge=cast(MCPToolBridge, bridge),
                                model_adapter=adapter,
                                checkpointer=checkpointer,
                            )
                            for idx, turn in enumerate(spec.turns, start=1):
                                if turn.advance_seconds:
                                    clock.advance(turn.advance_seconds)
                                tt0 = time.perf_counter()
                                res = await wf.run_turn(
                                    principal=principal,
                                    thread_id=thread_id,
                                    user_message=turn.text,
                                    turn_id=f"{spec.scenario_id}_r{rep}_t{idx}",
                                )
                                dt_ms = round((time.perf_counter() - tt0) * 1000.0, 2)
                                with Session(engine) as db:
                                    touch_thread(
                                        db,
                                        user_id=principal.user_id,
                                        thread_id=thread_id,
                                        clock=clock,
                                    )
                                in_tok += res.usage.input_tokens
                                out_tok += res.usage.output_tokens
                                scen_cost = round(scen_cost + res.usage.estimated_cost_usd, 8)
                                turn_records.append(
                                    TurnTraceRecord(
                                        turn_index=idx,
                                        user_message=turn.text,
                                        phase=res.phase,
                                        stopped_reason=res.stopped_reason,
                                        reply=res.reply,
                                        intent_action=res.intent.action,
                                        latency_ms=dt_ms,
                                        input_tokens=res.usage.input_tokens,
                                        output_tokens=res.usage.output_tokens,
                                        estimated_cost_usd=res.usage.estimated_cost_usd,
                                        tools=[
                                            ToolTraceSummary(
                                                tool_name=t.tool_name,
                                                is_error=t.is_error,
                                                error_code=t.error_code,
                                                summary=t.summary,
                                            )
                                            for t in res.tool_trace
                                        ],
                                        trace_id=res.trace_id,
                                    )
                                )
                        else:
                            agent = BaselineAgent(
                                mcp_bridge=cast(MCPToolBridge, bridge),
                                model_adapter=adapter,
                            )
                            prev_intent = None
                            for idx, turn in enumerate(spec.turns, start=1):
                                if turn.advance_seconds:
                                    clock.advance(turn.advance_seconds)
                                tt0 = time.perf_counter()
                                b_res = await agent.run_turn(
                                    principal=principal,
                                    user_message=turn.text,
                                    previous_intent=prev_intent,
                                )
                                prev_intent = b_res.intent
                                dt_ms = round((time.perf_counter() - tt0) * 1000.0, 2)
                                in_tok += b_res.usage.input_tokens
                                out_tok += b_res.usage.output_tokens
                                scen_cost = round(scen_cost + b_res.usage.estimated_cost_usd, 8)
                                turn_records.append(
                                    TurnTraceRecord(
                                        turn_index=idx,
                                        user_message=turn.text,
                                        phase="baseline",
                                        stopped_reason=b_res.stopped_reason,
                                        reply=b_res.reply,
                                        intent_action=b_res.intent.action,
                                        latency_ms=dt_ms,
                                        input_tokens=b_res.usage.input_tokens,
                                        output_tokens=b_res.usage.output_tokens,
                                        estimated_cost_usd=b_res.usage.estimated_cost_usd,
                                        tools=[
                                            ToolTraceSummary(
                                                tool_name=t.tool_name,
                                                is_error=t.is_error,
                                                error_code=t.error_code,
                                                summary=t.summary,
                                            )
                                            for t in b_res.tool_trace
                                        ],
                                        trace_id=get_last_trace_id(),
                                    )
                                )
                    except Exception as exc:
                        scenario_err = f"{type(exc).__name__}: {exc}"

                    total_spend = round(total_spend + scen_cost, 8)
                    with Session(engine) as db:
                        grade = grade_trial(
                            db,
                            user_id=principal.user_id,
                            scenario=spec,
                            turn_records=turn_records,
                            injected_descriptions=injected_descs,
                        )
                    token_map.pop(principal.user_id, None)
                    _cleanup_eval_user(engine, principal.user_id)

                    trials.append(
                        TrialResult(
                            scenario_id=spec.scenario_id,
                            split=spec.split,
                            source=spec.source,
                            repetition=rep,
                            intent_id=spec.intent_id,
                            grade=grade,
                            task_latency_ms=round((time.perf_counter() - t_task) * 1000.0, 2),
                            input_tokens=in_tok,
                            output_tokens=out_tok,
                            estimated_cost_usd=scen_cost,
                            error=scenario_err,
                            turns=turn_records,
                        )
                    )
                    if self._pause_seconds > 0:
                        await asyncio.sleep(self._pause_seconds)
                if aborted_reason:
                    break
        finally:
            await pool.close()
            if uv_server is not None and uv_thread is not None:
                uv_server.should_exit = True
                uv_thread.join(timeout=5.0)
            engine.dispose()

        metadata = RunMetadata(
            run_id=resolved_run_id,
            timestamp_utc=datetime.now(UTC).isoformat(),
            git_commit=_get_git_commit(),
            dataset_version=str(manifest.get("dataset_version", "twiggy_genie_v1")),
            archive_sha256=str(manifest.get("archive_sha256", "")),
            intents_json_sha256=str(manifest.get("intents_json_sha256", "")),
            split_manifest_version=str(manifest.get("manifest_version", "1.0")),
            split_name=split_name,
            seed=self._seed,
            availability_mode=cfg.availability_mode,
            agent_mode=self._agent_mode,
            transport=self._transport,
            model_provider=self._model_provider,
            model_id=self._model_id,
            temperature=self._temperature,
            prompt_version=PROMPT_VERSION,
            tool_schemas_sha256=tool_schemas_sha,
            repetitions=repetitions,
            max_usd_cap=self._max_usd_cap,
            aborted_reason=aborted_reason,
        )
        summary = compute_eval_summary(trials, repetitions=repetitions)
        return metadata, summary, trials
