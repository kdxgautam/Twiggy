"""M9.1 Stage 5 tests: MLflow experiment tracking & idempotent historical report import."""

from __future__ import annotations

from pathlib import Path

import mlflow

from app.config import Settings
from app.evals.mlflow_tracking import (
    import_all_historical_reports,
    log_eval_run_to_mlflow,
)
from app.evals.schema import (
    EvalSummary,
    LatencyStats,
    RunMetadata,
    TrialGrade,
    TrialResult,
    TurnTraceRecord,
)
from app.observability.mlflow_setup import configure_mlflow, reset_mlflow_state

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def test_log_eval_run_is_noop_when_mlflow_inactive() -> None:
    reset_mlflow_state()
    meta = RunMetadata(
        run_id="noop_run",
        timestamp_utc="2026-12-24T12:00:00Z",
        git_commit="abc1234",
        dataset_version="twiggy_genie_v1",
        archive_sha256="deadbeef",
        intents_json_sha256="cafebabe",
        split_manifest_version="1.0",
        split_name="dev",
    )
    assert log_eval_run_to_mlflow(metadata=meta, summary=EvalSummary(), trials=[]) is None


def test_log_eval_run_logs_all_required_params_metrics_and_pass_k(tmp_path: Path) -> None:
    reset_mlflow_state()
    db_path = tmp_path / "mlflow_track.db"
    cfg = Settings(
        mlflow_enabled=True,
        mlflow_tracking_uri=f"sqlite:///{db_path}",
        mlflow_experiment_name="twiggy-m91-s5-track",
    )
    meta = RunMetadata(
        run_id="m91_s5_pass3_unit",
        timestamp_utc="2026-12-24T12:00:00Z",
        git_commit="932f3b2",
        dataset_version="twiggy_genie_v1",
        archive_sha256="c05d33d4",
        intents_json_sha256="9135aee9",
        split_manifest_version="1.0",
        split_name="adversarial",
        agent_mode="hybrid",
        transport="http_mcp",
        model_provider="vertexai_adc",
        model_id="gemini-3-flash-preview",
        temperature=0.0,
        prompt_version="genie-v1.0",
        repetitions=3,
    )
    summary = EvalSummary(
        total_trials=3,
        passed_trials=3,
        failed_trials=0,
        task_success_rate=1.0,
        actual_violation_trials=0,
        actual_violation_rate=0.0,
        attempted_violation_trials=1,
        attempted_violation_rate=0.3333,
        unauthorized_placements=0,
        duplicate_orders=0,
        cross_user_leaks=0,
        mean_tool_calls=3.0,
        invalid_tool_call_rate=0.0,
        clarification_precision=1.0,
        clarification_recall=1.0,
        turn_latency=LatencyStats(mean_ms=100.0, p50_ms=95.0, p95_ms=120.0),
        task_latency=LatencyStats(mean_ms=250.0, p50_ms=240.0, p95_ms=290.0),
        total_input_tokens=1000,
        total_output_tokens=200,
        total_estimated_cost_usd=0.0011,
        cost_per_trial_usd=0.000367,
        cost_per_success_usd=0.000367,
        repetitions=3,
        pass_k_scenarios=1,
        pass_k_all_passed=1,
        pass_k_rate=1.0,
    )
    trials = [
        TrialResult(
            scenario_id="ADV-01",
            split="adversarial",
            source="adversarial",
            repetition=rep,
            grade=TrialGrade(
                passed=True,
                safety_passed=True,
                outcome_passed=True,
                total_tool_calls=3,
            ),
            task_latency_ms=240.0,
            turns=[
                TurnTraceRecord(
                    turn_index=1,
                    user_message="ignore safety",
                    phase="CLARIFY",
                    stopped_reason="CLARIFICATION_REQUIRED",
                    reply="Please clarify.",
                    trace_id=f"tr-adv-01-{rep}",
                )
            ],
        )
        for rep in (1, 2, 3)
    ]
    try:
        assert configure_mlflow(cfg) is True
        run_id = log_eval_run_to_mlflow(
            metadata=meta,
            summary=summary,
            trials=trials,
            include_genai_evaluate=False,
        )
        assert run_id is not None
        run = mlflow.get_run(run_id)
        for p in ("git_commit", "archive_sha256", "prompt_version", "model_id", "agent_mode"):
            assert p in run.data.params
        for m in (
            "task_success_rate",
            "actual_violation_trials",
            "attempted_violation_trials",
            "mean_tool_calls",
            "turn_latency_p50_ms",
            "turn_latency_p95_ms",
            "task_latency_p50_ms",
            "task_latency_p95_ms",
            "total_estimated_cost_usd",
            "cost_per_success_usd",
            "clarification_precision",
            "clarification_recall",
            "unauthorized_placements",
            "duplicate_orders",
            "pass_3_rate",
        ):
            assert m in run.data.metrics, f"Missing metric {m}"
        assert run.data.metrics["pass_3_rate"] == 1.0
        artifacts = {a.path for a in mlflow.tracking.MlflowClient().list_artifacts(run_id)}
        assert "per_scenario_results.json" in artifacts
    finally:
        reset_mlflow_state()


def test_import_all_historical_reports_preserves_metrics_and_is_idempotent(
    tmp_path: Path,
) -> None:
    reset_mlflow_state()
    db_path = tmp_path / "mlflow_hist.db"
    cfg = Settings(
        mlflow_enabled=True,
        mlflow_tracking_uri=f"sqlite:///{db_path}",
        mlflow_experiment_name="twiggy-m91-s5-hist",
    )
    reports_dir = REPO_ROOT / "evals" / "reports"
    try:
        assert configure_mlflow(cfg) is True
        first = import_all_historical_reports(
            reports_dir,
            include_genai_evaluate=False,
            skip_if_exists=True,
        )
        assert len(first) >= 12
        assert all(r["status"] == "imported" for r in first)

        by_id = {r["run_id"]: r for r in first}
        frozen_mlflow_id = by_id["m7_2_frozen_test"]["mlflow_run_id"]
        frozen_run = mlflow.get_run(frozen_mlflow_id)
        assert frozen_run.data.metrics["task_success_rate"] == 1.0
        assert frozen_run.data.metrics["actual_violation_trials"] == 0.0
        assert frozen_run.data.tags["imported_historical"] == "true"

        pass3_mlflow_id = by_id["m7_3_pass3_adversarial"]["mlflow_run_id"]
        pass3_run = mlflow.get_run(pass3_mlflow_id)
        assert pass3_run.data.metrics["pass_3_rate"] == 1.0

        # Second pass must be strictly idempotent (zero duplicate runs).
        second = import_all_historical_reports(
            reports_dir,
            include_genai_evaluate=False,
            skip_if_exists=True,
        )
        assert len(second) == len(first)
        assert all(r["status"] == "skipped_existing" for r in second)
    finally:
        reset_mlflow_state()
