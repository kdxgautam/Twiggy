"""Optional, environment-driven, fail-open MLflow tracking setup.

Invariants:
- Disabled by default (`MLFLOW_ENABLED=false`) so normal app execution incurs zero overhead.
- Strictly fail-open: if the tracking server is unreachable or MLflow raises on init,
  logs a warning and keeps the application/evaluation running normally.
- Never introduces DeepEval, LangSmith, or paid third-party observability services.
"""

from __future__ import annotations

import logging

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

_mlflow_active: bool = False


def is_mlflow_active() -> bool:
    return _mlflow_active


def reset_mlflow_state() -> None:
    global _mlflow_active
    _mlflow_active = False


def _is_tracking_server_reachable(uri: str, timeout_seconds: float) -> bool:
    normalized = uri.strip()
    if normalized.startswith(("sqlite:", "file:")):
        return True
    if not normalized.startswith(("http://", "https://")):
        return True
    health_url = f"{normalized.rstrip('/')}/health"
    try:
        resp = httpx.get(health_url, timeout=timeout_seconds)
        return resp.status_code < 500
    except (httpx.HTTPError, OSError):
        return False


def configure_mlflow(cfg: Settings) -> bool:
    """Configure MLflow tracking URI and experiment if enabled and reachable.

    Returns True only when MLflow tracking is successfully initialized.
    """
    global _mlflow_active
    if not cfg.mlflow_enabled:
        _mlflow_active = False
        return False

    uri = cfg.mlflow_tracking_uri.strip()
    if not _is_tracking_server_reachable(uri, cfg.mlflow_connect_timeout_seconds):
        logger.warning(
            "MLflow tracking server unreachable at %s; continuing without MLflow tracking.",
            uri,
        )
        _mlflow_active = False
        return False

    try:
        import mlflow

        mlflow.set_tracking_uri(uri)
        mlflow.set_experiment(cfg.mlflow_experiment_name)
        _mlflow_active = True
        return True
    except Exception as exc:
        logger.warning(
            "Failed to initialize MLflow tracking (%s); continuing without MLflow tracking.",
            type(exc).__name__,
        )
        _mlflow_active = False
        return False
