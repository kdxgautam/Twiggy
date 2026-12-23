"""Per-user idempotency key tracking for mutating commerce operations."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db.models import IdempotencyRecord
from app.errors import AppError


def compute_request_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def lookup_idempotency(
    db: Session,
    *,
    user_id: uuid.UUID,
    operation: str,
    idempotency_key: str | None,
    request_hash: str,
    now: datetime,
) -> dict[str, Any] | None:
    if not idempotency_key:
        return None
    record = db.execute(
        select(IdempotencyRecord)
        .where(
            IdempotencyRecord.user_id == user_id,
            IdempotencyRecord.operation == operation,
            IdempotencyRecord.idempotency_key == idempotency_key,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if record is None:
        return None
    if now >= record.expires_at:
        db.execute(delete(IdempotencyRecord).where(IdempotencyRecord.id == record.id))
        db.flush()
        return None
    if record.request_hash != request_hash:
        raise AppError(
            "IDEMPOTENCY_CONFLICT",
            "Idempotency key was already used with a different request payload.",
            status_code=409,
            details={"operation": operation},
        )
    return dict(record.response_body)


def store_idempotency(
    db: Session,
    *,
    user_id: uuid.UUID,
    operation: str,
    idempotency_key: str | None,
    request_hash: str,
    response_status: int,
    response_body: dict[str, Any],
    now: datetime,
    ttl_seconds: int = 86400,
) -> None:
    if not idempotency_key:
        return
    db.add(
        IdempotencyRecord(
            user_id=user_id,
            operation=operation,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            response_status=response_status,
            response_body=response_body,
            created_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
    )
