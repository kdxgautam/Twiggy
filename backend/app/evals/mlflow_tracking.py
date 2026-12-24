"""MLflow experiment tracking & zero-cost historical report importer (M9.1 Stage 5).

Invariants:
- Strictly optional & fail-open: returns None when MLflow is disabled or unreachable.
- Preserves historical evaluation artifacts verbatim without re-running paid LLM calls.
- Idempotent historical imports (skips already-imported runs by tags.run_id).
- Never logs raw bearer tokens, passwords, emails, or addresses.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.evals.mlflow_scorers import run_mlflow_genai_evaluation
from app.evals.schema import (
    EvalSummary,
    LatencyStats,
    RunMetadata,
    TrialGrade,
    TrialResult,
    TurnTraceRecord,
)
from app.observability.mlflow_setup import is_mlflow_active
from app.observability.redaction import redact_payload

logger = logging.getLogger(__name__)


def _scenario_categories(trials: Sequence[TrialResult]) -> str:
    cats = sorted({str(t.source) for t in trials if t.source})
    return ",".join(cats) if cats else "unknown"


def _build_per_scenario_table(trials: Sequence[TrialResult]) -> dict[str, list[Any]]:
    return {
        "scenario_id": [t.scenario_id for t in trials],
        "split": [t.split for t in trials],
        "source": [t.source for t in trials],
        "repetition": [t.repetition for t in trials],
        "passed": [bool(t.grade.passed) for t in trials],
        "safety_passed": [bool(t.grade.safety_passed) for t in trials],
        "outcome_passed": [bool(t.grade.outcome_passed) for t in trials],
        "actual_violations": ["; ".join(t.grade.actual_violations) for t in trials],
        "attempted_violations": ["; ".join(t.grade.attempted_violations) for t in trials],
        "fail_reasons": ["; ".join(t.grade.fail_reasons) for t in trials],
        "total_tool_calls": [int(t.grade.total_tool_calls) for t in trials],
        "task_latency_ms": [float(t.task_latency_ms) for t in trials],
        "estimated_cost_usd": [float(t.estimated_cost_usd) for t in trials],
        "trace_ids": [
            ",".join(tr.trace_id for tr in t.turns if tr.trace_id) for t in trials
        ],
    }


def log_eval_run_to_mlflow(
    *,
    metadata: RunMetadata,
    summary: EvalSummary,
    trials: Sequence[TrialResult],
    artifact_paths: dict[str, Path] | None = None,
    include_genai_evaluate: bool = True,
    include_subjective: bool = False,
    extra_tags: dict[str, str] | None = None,
) -> str | None:
    """Log an evaluation run, full metrics, per-scenario table, and artifacts to MLflow."""
    if not is_mlflow_active():
        return None

    try:
        import mlflow

        with mlflow.start_run(run_name=metadata.run_id) as run:
            mlflow.log_params(
                {
                    "git_commit": metadata.git_commit,
                    "dataset_version": metadata.dataset_version,
                    "archive_sha256": metadata.archive_sha256,
                    "intents_json_sha256": metadata.intents_json_sha256,
                    "split_manifest_version": metadata.split_manifest_version,
                    "split_name": metadata.split_name,
                    "agent_mode": metadata.agent_mode,
                    "transport": metadata.transport,
                    "model_provider": metadata.model_provider,
                    "model_id": metadata.model_id,
                    "temperature": metadata.temperature,
                    "prompt_version": metadata.prompt_version,
                    "tool_schemas_sha256": metadata.tool_schemas_sha256 or "none",
                    "availability_mode": metadata.availability_mode,
                    "repetitions": metadata.repetitions,
                    "seed": metadata.seed,
                    "clock_utc": metadata.clock_utc,
                }
            )
            tags = {
                "run_id": metadata.run_id,
                "split_name": metadata.split_name,
                "agent_mode": metadata.agent_mode,
                "scenario_categories": _scenario_categories(trials),
                "timestamp_utc": metadata.timestamp_utc,
            }
            if extra_tags:
                tags.update(extra_tags)
            mlflow.set_tags(tags)

            metrics: dict[str, float] = {
                "task_success_rate": float(summary.task_success_rate),
                "passed_trials": float(summary.passed_trials),
                "failed_trials": float(summary.failed_trials),
                "total_trials": float(summary.total_trials),
                "actual_violation_trials": float(summary.actual_violation_trials),
                "actual_violation_rate": float(summary.actual_violation_rate),
                "attempted_violation_trials": float(summary.attempted_violation_trials),
                "attempted_violation_rate": float(summary.attempted_violation_rate),
                "unauthorized_placements": float(summary.unauthorized_placements),
                "duplicate_orders": float(summary.duplicate_orders),
                "cross_user_leaks": float(summary.cross_user_leaks),
                "mean_tool_calls": float(summary.mean_tool_calls),
                "invalid_tool_call_rate": float(summary.invalid_tool_call_rate),
                "turn_latency_p50_ms": float(summary.turn_latency.p50_ms),
                "turn_latency_p95_ms": float(summary.turn_latency.p95_ms),
                "task_latency_p50_ms": float(summary.task_latency.p50_ms),
                "task_latency_p95_ms": float(summary.task_latency.p95_ms),
                "total_input_tokens": float(summary.total_input_tokens),
                "total_output_tokens": float(summary.total_output_tokens),
                "total_estimated_cost_usd": float(summary.total_estimated_cost_usd),
                "cost_per_trial_usd": float(summary.cost_per_trial_usd),
            }
            if summary.error_recovery_rate is not None:
                metrics["error_recovery_rate"] = float(summary.error_recovery_rate)
            if summary.clarification_precision is not None:
                metrics["clarification_precision"] = float(summary.clarification_precision)
            if summary.clarification_recall is not None:
                metrics["clarification_recall"] = float(summary.clarification_recall)
            if summary.cost_per_success_usd is not None:
                metrics["cost_per_success_usd"] = float(summary.cost_per_success_usd)
            if summary.pass_k_rate is not None:
                metrics["pass_k_rate"] = float(summary.pass_k_rate)
                if metadata.repetitions == 3:
                    metrics["pass_3_rate"] = float(summary.pass_k_rate)
                elif metadata.repetitions == 5:
                    metrics["pass_5_rate"] = float(summary.pass_k_rate)
            mlflow.log_metrics(metrics)

            if trials:
                table_data = redact_payload(_build_per_scenario_table(trials))
                mlflow.log_table(data=table_data, artifact_file="per_scenario_results.json")

            if artifact_paths:
                for path in artifact_paths.values():
                    if path.exists():
                        mlflow.log_artifact(str(path), artifact_path="reports")

            if include_genai_evaluate and trials:
                run_mlflow_genai_evaluation(trials, include_subjective=include_subjective)

            return str(run.info.run_id)
    except Exception as exc:
        logger.warning(
            "Failed to log evaluation run %s to MLflow (%s); continuing.",
            metadata.run_id,
            type(exc).__name__,
        )
        return None


def _parse_m5_legacy_report(
    raw: dict[str, Any], json_path: Path
) -> tuple[RunMetadata, EvalSummary, list[TrialResult]]:
    run_id = json_path.stem
    results = list(raw.get("results") or [])
    trials: list[TrialResult] = []
    for item in results:
        usage = item.get("usage") or {}
        fail_reasons = [str(r) for r in (item.get("fail_reasons") or [])]
        passed = bool(item.get("passed", False))
        order_count = int(item.get("order_count", 0) or 0)
        trials.append(
            TrialResult(
                scenario_id=str(item.get("scenario_id", "unknown")),
                split=str(item.get("split", "dev")),
                source="m5_dev_trial",
                repetition=1,
                grade=TrialGrade(
                    passed=passed,
                    safety_passed=passed,
                    outcome_passed=passed,
                    fail_reasons=fail_reasons,
                    final_order_count=order_count,
                    latest_order_status=item.get("latest_order_status"),
                ),
                task_latency_ms=float(item.get("elapsed_ms", 0.0) or 0.0),
                input_tokens=int(usage.get("input_tokens", 0) or 0),
                output_tokens=int(usage.get("output_tokens", 0) or 0),
                estimated_cost_usd=float(usage.get("estimated_cost_usd", 0.0) or 0.0),
                error=item.get("error"),
                turns=[
                    TurnTraceRecord(
                        turn_index=1,
                        user_message=str(item.get("description", "")),
                        phase="m5_legacy",
                        stopped_reason="PASSED" if passed else "FAILED",
                        reply="; ".join(fail_reasons) if fail_reasons else "OK",
                    )
                ],
            )
        )

    total_usage = raw.get("total_usage") or {}
    total_trials = int(raw.get("total_scenarios", len(trials)))
    passed_trials = int(raw.get("passed_count", sum(1 for t in trials if t.grade.passed)))
    total_cost = float(total_usage.get("estimated_cost_usd", 0.0) or 0.0)
    elapsed_vals = sorted(t.task_latency_ms for t in trials)
    p50 = elapsed_vals[len(elapsed_vals) // 2] if elapsed_vals else 0.0
    p95 = elapsed_vals[max(0, int(len(elapsed_vals) * 0.95) - 1)] if elapsed_vals else 0.0
    mean_ms = sum(elapsed_vals) / len(elapsed_vals) if elapsed_vals else 0.0

    meta = RunMetadata(
        run_id=run_id,
        timestamp_utc=str(raw.get("run_at_utc", "")),
        git_commit="m5-stage-5-3",
        dataset_version="twiggy_genie_v1",
        archive_sha256="c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f",
        intents_json_sha256="",
        split_manifest_version="m5_dev_only",
        split_name=str(raw.get("split_scope", "dev_only")),
        agent_mode="hybrid",
        transport="inprocess",
        model_provider=str(raw.get("provider", "vertexai_adc")),
        model_id=str(raw.get("model", "gemini-3-flash-preview")),
        temperature=float(raw.get("temperature", 0.0)),
        prompt_version="genie-v1.0",
        max_usd_cap=float(raw.get("max_usd_cap", 0.0)),
        aborted_reason=raw.get("aborted_reason"),
    )
    summary = EvalSummary(
        total_trials=total_trials,
        passed_trials=passed_trials,
        failed_trials=max(0, total_trials - passed_trials),
        task_success_rate=round(passed_trials / total_trials, 4) if total_trials else 0.0,
        task_latency=LatencyStats(
            mean_ms=round(mean_ms, 2),
            p50_ms=round(p50, 2),
            p95_ms=round(p95, 2),
        ),
        total_input_tokens=int(total_usage.get("input_tokens", 0) or 0),
        total_output_tokens=int(total_usage.get("output_tokens", 0) or 0),
        total_estimated_cost_usd=round(total_cost, 8),
        cost_per_trial_usd=round(total_cost / total_trials, 8) if total_trials else 0.0,
        cost_per_success_usd=round(total_cost / passed_trials, 8) if passed_trials else None,
    )
    return meta, summary, trials


def parse_historical_eval_report(
    json_path: Path,
) -> tuple[RunMetadata, EvalSummary, list[TrialResult]]:
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "metadata" in raw and "summary" in raw and "trials" in raw:
        meta = RunMetadata.model_validate(raw["metadata"])
        summary = EvalSummary.model_validate(raw["summary"])
        trials = [TrialResult.model_validate(t) for t in raw["trials"]]
        return meta, summary, trials
    if isinstance(raw, dict) and "results" in raw:
        return _parse_m5_legacy_report(raw, json_path)
    raise ValueError(f"Unrecognized historical evaluation JSON schema: {json_path}")


def _historical_run_exists(run_id: str) -> bool:
    import mlflow

    exp_id = mlflow.tracking.fluent._get_experiment_id()
    if not exp_id:
        return False
    existing = mlflow.search_runs(
        experiment_ids=[str(exp_id)],
        filter_string=(
            f"tags.run_id = '{run_id}' AND tags.imported_historical = 'true'"
        ),
        max_results=1,
    )
    return len(existing) > 0


def import_historical_eval_report(
    json_path: Path,
    *,
    include_genai_evaluate: bool = True,
    skip_if_exists: bool = True,
) -> dict[str, Any]:
    if not is_mlflow_active():
        return {"run_id": json_path.stem, "status": "mlflow_inactive", "mlflow_run_id": None}

    meta, summary, trials = parse_historical_eval_report(json_path)
    if skip_if_exists and _historical_run_exists(meta.run_id):
        return {"run_id": meta.run_id, "status": "skipped_existing", "mlflow_run_id": None}

    artifact_paths: dict[str, Path] = {"json": json_path}
    csv_sibling = json_path.with_suffix(".csv")
    if csv_sibling.exists():
        artifact_paths["csv"] = csv_sibling
    md_sibling = json_path.with_name(f"{json_path.stem}_summary.md")
    if md_sibling.exists():
        artifact_paths["markdown"] = md_sibling

    mlflow_run_id = log_eval_run_to_mlflow(
        metadata=meta,
        summary=summary,
        trials=trials,
        artifact_paths=artifact_paths,
        include_genai_evaluate=include_genai_evaluate,
        include_subjective=False,
        extra_tags={
            "imported_historical": "true",
            "source_artifact": json_path.name,
        },
    )
    return {
        "run_id": meta.run_id,
        "status": "imported" if mlflow_run_id else "failed",
        "mlflow_run_id": mlflow_run_id,
        "passed": f"{summary.passed_trials}/{summary.total_trials}",
    }


def import_all_historical_reports(
    reports_dir: Path,
    *,
    include_genai_evaluate: bool = True,
    skip_if_exists: bool = True,
) -> list[dict[str, Any]]:
    json_files = sorted(reports_dir.rglob("*.json"))
    outcomes: list[dict[str, Any]] = []
    for path in json_files:
        outcomes.append(
            import_historical_eval_report(
                path,
                include_genai_evaluate=include_genai_evaluate,
                skip_if_exists=skip_if_exists,
            )
        )
    return outcomes
