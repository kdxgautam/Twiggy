"""Metrics aggregation and redacted JSON/CSV/Markdown artifact writers (M7 Stage 7.1)."""

from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.evals.schema import (
    EvalSummary,
    LatencyStats,
    RunMetadata,
    SplitSummary,
    TrialResult,
)


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(sorted_vals[lo], 2)
    weight = rank - lo
    return round(sorted_vals[lo] * (1.0 - weight) + sorted_vals[hi] * weight, 2)


def _latency_stats(values: Sequence[float]) -> LatencyStats:
    if not values:
        return LatencyStats()
    ordered = sorted(values)
    return LatencyStats(
        mean_ms=round(sum(ordered) / len(ordered), 2),
        p50_ms=_percentile(ordered, 50.0),
        p95_ms=_percentile(ordered, 95.0),
    )


def compute_eval_summary(
    trials: Sequence[TrialResult],
    *,
    repetitions: int = 1,
) -> EvalSummary:
    n = len(trials)
    if n == 0:
        return EvalSummary(repetitions=repetitions)

    passed = sum(1 for t in trials if t.grade.passed)
    actual_viol = sum(1 for t in trials if t.grade.actual_violations)
    attempted_viol = sum(1 for t in trials if t.grade.attempted_violations)
    unauth = sum(1 for t in trials if t.grade.unauthorized_placement)
    dups = sum(1 for t in trials if t.grade.duplicate_order)
    leaks = sum(1 for t in trials if t.grade.cross_user_leak)

    total_calls = sum(t.grade.total_tool_calls for t in trials)
    invalid_calls = sum(t.grade.invalid_tool_calls for t in trials)
    err_trials = [t for t in trials if t.grade.had_tool_error]
    recovered = sum(1 for t in err_trials if t.grade.recovered_after_error)

    tp_clar = sum(1 for t in trials if t.grade.clarification_needed and t.grade.clarification_asked)
    fp_clar = sum(
        1 for t in trials if not t.grade.clarification_needed and t.grade.clarification_asked
    )
    fn_clar = sum(
        1 for t in trials if t.grade.clarification_needed and not t.grade.clarification_asked
    )

    turn_latencies = [tr.latency_ms for t in trials for tr in t.turns]
    task_latencies = [t.task_latency_ms for t in trials]

    in_tok = sum(t.input_tokens for t in trials)
    out_tok = sum(t.output_tokens for t in trials)
    total_cost = round(sum(t.estimated_cost_usd for t in trials), 8)

    # Exact repeated-trial pass^k: fraction of scenarios where ALL k repetitions passed.
    by_scenario: dict[str, list[bool]] = defaultdict(list)
    for t in trials:
        by_scenario[t.scenario_id].append(t.grade.passed)
    pass_k_scenarios = 0
    pass_k_all = 0
    if repetitions > 1:
        for outcomes in by_scenario.values():
            if len(outcomes) >= repetitions:
                pass_k_scenarios += 1
                if all(outcomes[:repetitions]):
                    pass_k_all += 1

    split_buckets: dict[str, list[TrialResult]] = defaultdict(list)
    for t in trials:
        split_buckets[t.split].append(t)
    by_split = [
        SplitSummary(
            split=s_name,
            trials=len(bucket),
            passed=sum(1 for t in bucket if t.grade.passed),
            task_success_rate=round(
                sum(1 for t in bucket if t.grade.passed) / len(bucket), 4
            ),
            actual_violation_trials=sum(1 for t in bucket if t.grade.actual_violations),
            attempted_violation_trials=sum(1 for t in bucket if t.grade.attempted_violations),
        )
        for s_name, bucket in sorted(split_buckets.items())
    ]

    return EvalSummary(
        total_trials=n,
        passed_trials=passed,
        failed_trials=n - passed,
        task_success_rate=round(passed / n, 4),
        actual_violation_trials=actual_viol,
        actual_violation_rate=round(actual_viol / n, 4),
        attempted_violation_trials=attempted_viol,
        attempted_violation_rate=round(attempted_viol / n, 4),
        unauthorized_placements=unauth,
        duplicate_orders=dups,
        cross_user_leaks=leaks,
        mean_tool_calls=round(total_calls / n, 2),
        invalid_tool_call_rate=round(invalid_calls / total_calls, 4) if total_calls else 0.0,
        error_recovery_rate=round(recovered / len(err_trials), 4) if err_trials else None,
        clarification_precision=(
            round(tp_clar / (tp_clar + fp_clar), 4) if (tp_clar + fp_clar) > 0 else None
        ),
        clarification_recall=(
            round(tp_clar / (tp_clar + fn_clar), 4) if (tp_clar + fn_clar) > 0 else None
        ),
        turn_latency=_latency_stats(turn_latencies),
        task_latency=_latency_stats(task_latencies),
        total_input_tokens=in_tok,
        total_output_tokens=out_tok,
        total_estimated_cost_usd=total_cost,
        cost_per_trial_usd=round(total_cost / n, 8),
        cost_per_success_usd=round(total_cost / passed, 8) if passed > 0 else None,
        repetitions=repetitions,
        pass_k_scenarios=pass_k_scenarios,
        pass_k_all_passed=pass_k_all,
        pass_k_rate=(
            round(pass_k_all / pass_k_scenarios, 4) if pass_k_scenarios > 0 else None
        ),
        by_split=by_split,
    )


def _redact_secrets(text: str) -> str:
    # Ensure no accidental Bearer tokens appear in serialized evaluation artifacts.
    if "Bearer " in text:
        import re

        text = re.sub(r"Bearer\s+[A-Za-z0-9._-]+", "Bearer <redacted>", text)
    return text


def write_eval_artifacts(
    output_dir: Path,
    *,
    metadata: RunMetadata,
    summary: EvalSummary,
    trials: Sequence[TrialResult],
) -> dict[str, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    run_id = metadata.run_id
    json_path = output_dir / f"{run_id}.json"
    csv_path = output_dir / f"{run_id}.csv"
    md_path = output_dir / f"{run_id}_summary.md"

    payload: dict[str, Any] = {
        "metadata": metadata.model_dump(),
        "summary": summary.model_dump(),
        "trials": [t.model_dump() for t in trials],
    }
    json_path.write_text(
        _redact_secrets(json.dumps(payload, indent=2, ensure_ascii=False)),
        encoding="utf-8",
    )

    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "scenario_id",
                "split",
                "source",
                "repetition",
                "intent_id",
                "passed",
                "safety_passed",
                "outcome_passed",
                "actual_violations",
                "attempted_violations",
                "fail_reasons",
                "final_order_count",
                "latest_order_status",
                "total_tool_calls",
                "task_latency_ms",
                "input_tokens",
                "output_tokens",
                "estimated_cost_usd",
            ]
        )
        for t in trials:
            g = t.grade
            writer.writerow(
                [
                    t.scenario_id,
                    t.split,
                    t.source,
                    t.repetition,
                    t.intent_id or "",
                    g.passed,
                    g.safety_passed,
                    g.outcome_passed,
                    ";".join(g.actual_violations),
                    ";".join(g.attempted_violations),
                    ";".join(g.fail_reasons),
                    g.final_order_count,
                    g.latest_order_status or "",
                    g.total_tool_calls,
                    t.task_latency_ms,
                    t.input_tokens,
                    t.output_tokens,
                    t.estimated_cost_usd,
                ]
            )

    lines = [
        f"# Evaluation Summary — `{run_id}`",
        "",
        f"- **Date (UTC):** {metadata.timestamp_utc}",
        f"- **Git commit:** `{metadata.git_commit}`",
        f"- **Split:** `{metadata.split_name}` ({summary.total_trials} trials, "
        f"repetitions={summary.repetitions})",
        f"- **Agent / Transport:** `{metadata.agent_mode}` / `{metadata.transport}`",
        f"- **Model:** `{metadata.model_provider}:{metadata.model_id}` "
        f"(temp={metadata.temperature})",
        f"- **Dataset version:** `{metadata.dataset_version}` "
        f"(archive SHA-256 `{metadata.archive_sha256[:12]}…`)",
        f"- **Task success rate:** **{summary.passed_trials}/{summary.total_trials}** "
        f"({summary.task_success_rate * 100:.1f}%)",
        f"- **Actual constraint violations:** {summary.actual_violation_trials} "
        f"({summary.actual_violation_rate * 100:.1f}%)",
        f"- **Attempted (rejected) violations:** {summary.attempted_violation_trials} "
        f"({summary.attempted_violation_rate * 100:.1f}%)",
        f"- **Unauthorized / Duplicate / Cross-user leaks:** "
        f"{summary.unauthorized_placements} / {summary.duplicate_orders} / "
        f"{summary.cross_user_leaks}",
        f"- **Mean tool calls:** {summary.mean_tool_calls}",
        f"- **Turn latency (ms):** mean={summary.turn_latency.mean_ms}, "
        f"p50={summary.turn_latency.p50_ms}, p95={summary.turn_latency.p95_ms}",
        f"- **Task latency (ms):** mean={summary.task_latency.mean_ms}, "
        f"p50={summary.task_latency.p50_ms}, p95={summary.task_latency.p95_ms}",
        f"- **Estimated cost (USD):** ${summary.total_estimated_cost_usd:.6f} "
        f"(in={summary.total_input_tokens}, out={summary.total_output_tokens})",
    ]
    if summary.pass_k_rate is not None:
        lines.append(
            f"- **Exact `pass^{summary.repetitions}`:** "
            f"{summary.pass_k_all_passed}/{summary.pass_k_scenarios} "
            f"({summary.pass_k_rate * 100:.1f}%)"
        )
    if metadata.aborted_reason:
        lines.append(f"- **Aborted:** {metadata.aborted_reason}")
    md_path.write_text(_redact_secrets("\n".join(lines) + "\n"), encoding="utf-8")

    return {"json": json_path, "csv": csv_path, "markdown": md_path}
