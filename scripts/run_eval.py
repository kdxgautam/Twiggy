"""Reproducible CLI evaluation runner for Twiggy Genie (M7 Stage 7.1)."""

from __future__ import annotations

import argparse
import asyncio
import socket
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
for p in (str(REPO_ROOT), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from pydantic import SecretStr  # noqa: E402
from scripts.seed import DEFAULT_ARCHIVE, seed_database  # noqa: E402

from app.agent.llm import (  # noqa: E402
    FallbackModelAdapter,
    GeminiModelAdapter,
    ModelAdapter,
    OpenAICompatibleModelAdapter,
    ScriptedModelAdapter,
)
from app.config import Settings  # noqa: E402
from app.evals.loader import load_split_scenarios  # noqa: E402
from app.evals.metrics import write_eval_artifacts  # noqa: E402
from app.evals.mlflow_tracking import log_eval_run_to_mlflow  # noqa: E402
from app.evals.runner import EvalRunner  # noqa: E402
from app.evals.schema import EvalScenarioSpec  # noqa: E402
from app.observability.mlflow_setup import configure_mlflow  # noqa: E402


def _prefer_ipv4() -> None:
    orig = socket.getaddrinfo

    def _ipv4_getaddrinfo(
        host: Any,
        port: Any,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[Any]:
        _ = family
        return orig(host, port, socket.AF_INET, type, proto, flags)

    socket.getaddrinfo = _ipv4_getaddrinfo  # type: ignore[assignment]


def _resolve_model_id(args: argparse.Namespace, cfg: Settings) -> str:
    if args.provider == "scripted":
        return "scripted-test"
    if args.model:
        return str(args.model)
    if args.provider == "superlinked":
        return cfg.superlinked_model
    return cfg.llm_model


def _make_adapter_factory(args: argparse.Namespace, cfg: Settings) -> Any:
    def _factory(_spec: EvalScenarioSpec) -> ModelAdapter:
        if args.provider == "scripted":
            return ScriptedModelAdapter()
        if args.provider == "superlinked":
            if (
                not cfg.superlinked_api_url
                or not cfg.superlinked_api_url.strip()
                or cfg.superlinked_api_key is None
                or not cfg.superlinked_api_key.get_secret_value().strip()
            ):
                raise RuntimeError(
                    "SUPERLINKED_API_URL and SUPERLINKED_API_KEY are required for "
                    "--provider superlinked."
                )
            primary = OpenAICompatibleModelAdapter(
                base_url=cfg.superlinked_api_url,
                api_key=cfg.superlinked_api_key.get_secret_value(),
                model_id=args.model or cfg.superlinked_model,
                temperature=args.temperature,
                timeout_seconds=cfg.superlinked_timeout_seconds,
                provider="superlinked",
            )
            if cfg.google_genai_use_vertexai and cfg.google_cloud_project:
                fallback = GeminiModelAdapter(
                    use_vertexai=True,
                    project=args.project or cfg.google_cloud_project,
                    location=args.location or cfg.google_cloud_location,
                    model_id=cfg.llm_model,
                    temperature=args.temperature,
                )
                return FallbackModelAdapter(primary=primary, fallback=fallback)
            return primary
        if args.provider == "vertexai_adc":
            return GeminiModelAdapter(
                use_vertexai=True,
                project=args.project or cfg.google_cloud_project,
                location=args.location or cfg.google_cloud_location,
                model_id=args.model or cfg.llm_model,
                temperature=args.temperature,
            )
        api_key = cfg.gemini_api_key.get_secret_value() if cfg.gemini_api_key else None
        return GeminiModelAdapter(
            api_key=api_key,
            model_id=args.model or cfg.llm_model,
            temperature=args.temperature,
        )

    return _factory


async def _run(args: argparse.Namespace) -> int:
    if args.provider != "scripted" and not args.allow_ipv6:
        _prefer_ipv4()

    base_cfg = Settings()
    db_url = base_cfg.database_url_test
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    cfg = base_cfg.model_copy(
        update={
            "database_url": db_url,
            "database_url_test": db_url,
            "jwt_secret_key": SecretStr("m7-eval-harness-ephemeral-key-at-least-32-bytes"),
            "jwt_issuer": "twiggy-genie-eval",
        }
    )

    scenarios, manifest = load_split_scenarios(args.split)
    if args.limit is not None and args.limit > 0:
        scenarios = scenarios[: args.limit]

    if args.mlflow or base_cfg.mlflow_enabled:
        mlflow_uri = args.mlflow_uri or base_cfg.mlflow_tracking_uri
        mlflow_exp = args.mlflow_experiment or base_cfg.mlflow_experiment_name
        cfg = cfg.model_copy(
            update={
                "mlflow_enabled": True,
                "mlflow_tracking_uri": mlflow_uri,
                "mlflow_experiment_name": mlflow_exp,
            }
        )
        configure_mlflow(cfg)

    runner = EvalRunner(
        settings=cfg,
        model_adapter_factory=_make_adapter_factory(args, cfg),
        agent_mode=args.agent,
        transport=args.transport,
        model_provider=args.provider,
        model_id=_resolve_model_id(args, cfg),
        temperature=args.temperature,
        max_usd_cap=args.max_usd,
        pause_seconds=args.pause_seconds,
        seed=args.seed,
    )
    metadata, summary, trials = await runner.run(
        scenarios,
        manifest=manifest,
        split_name=args.split,
        repetitions=args.repetitions,
        run_id=args.run_id,
    )
    paths = write_eval_artifacts(
        Path(args.output_dir),
        metadata=metadata,
        summary=summary,
        trials=trials,
    )
    mlflow_run_id = log_eval_run_to_mlflow(
        metadata=metadata,
        summary=summary,
        trials=trials,
        artifact_paths=paths,
        include_genai_evaluate=True,
        include_subjective=args.mlflow_subjective,
    )
    mlflow_note = f" mlflow_run_id={mlflow_run_id}" if mlflow_run_id else ""
    print(
        f"EVAL DONE run_id={metadata.run_id} split={args.split} "
        f"passed={summary.passed_trials}/{summary.total_trials} "
        f"actual_viol={summary.actual_violation_trials} "
        f"attempted_viol={summary.attempted_violation_trials} "
        f"cost=${summary.total_estimated_cost_usd:.6f} "
        f"artifacts={paths['json']}{mlflow_note}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run reproducible Twiggy Genie evaluations.")
    parser.add_argument(
        "--split",
        choices=("dev", "validation", "frozen_test", "all_40", "synthetic", "adversarial"),
        default="dev",
    )
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--agent", choices=("hybrid", "baseline"), default="hybrid")
    parser.add_argument("--transport", choices=("http_mcp", "inprocess"), default="http_mcp")
    parser.add_argument(
        "--provider",
        choices=("scripted", "superlinked", "vertexai_adc", "gemini_api"),
        default="scripted",
    )
    parser.add_argument("--project", default="project-2d06ae6e-1f76-495e-809")
    parser.add_argument("--location", default="global")
    parser.add_argument("--model", default=None)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--max-usd", type=float, default=0.0)
    parser.add_argument("--pause-seconds", type=float, default=0.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--allow-ipv6", action="store_true")
    parser.add_argument("--mlflow", action="store_true")
    parser.add_argument("--mlflow-uri", default=None)
    parser.add_argument("--mlflow-experiment", default=None)
    parser.add_argument("--mlflow-subjective", action="store_true")
    parser.add_argument("--output-dir", default=str(REPO_ROOT / "evals" / "results"))
    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
