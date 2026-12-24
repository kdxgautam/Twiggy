"""Zero-cost CLI importing existing eval JSON reports into local MLflow (M9.1 Stage 5)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
for p in (str(REPO_ROOT), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.config import Settings  # noqa: E402
from app.evals.mlflow_tracking import import_all_historical_reports  # noqa: E402
from app.observability.mlflow_setup import configure_mlflow  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import historical Twiggy Genie evaluation JSON reports into MLflow ($0.00)."
    )
    parser.add_argument("--reports-dir", default=str(REPO_ROOT / "evals" / "reports"))
    parser.add_argument("--tracking-uri", default=None)
    parser.add_argument("--experiment", default=None)
    parser.add_argument("--no-genai-eval", action="store_true")
    args = parser.parse_args()

    base_cfg = Settings()
    cfg = base_cfg.model_copy(
        update={
            "mlflow_enabled": True,
            "mlflow_tracking_uri": args.tracking_uri or base_cfg.mlflow_tracking_uri,
            "mlflow_experiment_name": args.experiment or base_cfg.mlflow_experiment_name,
        }
    )
    if not configure_mlflow(cfg):
        print(f"MLflow unavailable at {cfg.mlflow_tracking_uri}; nothing imported.")
        return 1

    outcomes = import_all_historical_reports(
        Path(args.reports_dir),
        include_genai_evaluate=not args.no_genai_eval,
        skip_if_exists=True,
    )
    for row in outcomes:
        print(
            f"{row['status']:16s} run_id={row['run_id']} "
            f"passed={row.get('passed', '-')} mlflow_run_id={row.get('mlflow_run_id') or '-'}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
