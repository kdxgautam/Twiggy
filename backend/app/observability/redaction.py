"""Recursive PII and secret redaction for observability traces and logs."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from typing import Any
from uuid import UUID

REDACTED = "<redacted>"

SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "authorization",
        "token",
        "access_token",
        "bearer",
        "password",
        "password_hash",
        "confirmation_id",
        "confirmation_token_hash",
        "email",
        "address_line",
        "address_snapshot",
        "lat",
        "lng",
        "latitude",
        "longitude",
        "api_key",
        "secret",
        "jwt_secret_key",
        "livekit_api_secret",
        "gnani_api_key",
        "gemini_api_key",
    }
)

_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")


def redact_str(text: str) -> str:
    cleaned = _BEARER_RE.sub(f"Bearer {REDACTED}", text)
    return _JWT_RE.sub(REDACTED, cleaned)


def redact_payload(obj: Any, *, max_depth: int = 8) -> Any:
    """Recursively redact sensitive keys, Bearer headers, and JWTs from span payloads."""
    if max_depth <= 0:
        return "<truncated>"
    if obj is None or isinstance(obj, bool | int | float):
        return obj
    if isinstance(obj, str):
        return redact_str(obj)
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, datetime | date):
        return obj.isoformat()
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if ks.lower() in SENSITIVE_KEYS:
                out[ks] = REDACTED
            else:
                out[ks] = redact_payload(v, max_depth=max_depth - 1)
        return out
    if isinstance(obj, list | tuple):
        return [redact_payload(item, max_depth=max_depth - 1) for item in obj]
    return redact_str(str(obj))


def pseudonymize_user_id(user_id: object) -> str:
    """Return a stable non-reversible short hash for trace user correlation."""
    digest = hashlib.sha256(str(user_id).encode("utf-8")).hexdigest()[:12]
    return f"u_{digest}"
