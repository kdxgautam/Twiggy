"""Liveness and readiness endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.db.session import check_db_ready

router = APIRouter(tags=["ops"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready", response_model=None)
def ready(request: Request) -> JSONResponse:
    engine = request.app.state.engine
    if check_db_ready(engine):
        return JSONResponse(status_code=200, content={"status": "ready", "database": "ok"})
    return JSONResponse(status_code=503, content={"status": "not_ready", "database": "error"})
