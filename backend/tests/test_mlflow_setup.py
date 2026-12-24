"""M9.1 Stage 2 tests: optional self-hosted MLflow config and fail-open behavior."""

from __future__ import annotations

import socket
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.observability.mlflow_setup import (
    configure_mlflow,
    is_mlflow_active,
    reset_mlflow_state,
)


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_mlflow_disabled_by_default_is_noop() -> None:
    reset_mlflow_state()
    cfg = Settings(mlflow_enabled=False)
    assert configure_mlflow(cfg) is False
    assert is_mlflow_active() is False


def test_mlflow_unreachable_server_fails_open_and_app_still_works(
    test_settings: Settings,
) -> None:
    reset_mlflow_state()
    dead_port = _unused_port()
    cfg = test_settings.model_copy(
        update={
            "mlflow_enabled": True,
            "mlflow_tracking_uri": f"http://127.0.0.1:{dead_port}",
            "mlflow_connect_timeout_seconds": 0.3,
        }
    )
    assert configure_mlflow(cfg) is False
    assert is_mlflow_active() is False

    app = create_app(settings=cfg)
    with TestClient(app) as client:
        assert app.state.mlflow_active is False
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"


def test_mlflow_local_sqlite_tracking_activates_and_creates_experiment(tmp_path: Path) -> None:
    import mlflow

    reset_mlflow_state()
    db_path = tmp_path / "mlflow.db"
    artifact_dir = tmp_path / "mlartifacts"
    artifact_dir.mkdir()
    exp_name = "twiggy-stage2-test"
    cfg = Settings(
        mlflow_enabled=True,
        mlflow_tracking_uri=f"sqlite:///{db_path}",
        mlflow_experiment_name=exp_name,
    )
    try:
        assert configure_mlflow(cfg) is True
        assert is_mlflow_active() is True
        exp = mlflow.get_experiment_by_name(exp_name)
        assert exp is not None
        assert exp.name == exp_name
    finally:
        reset_mlflow_state()
