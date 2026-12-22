"""Argon2id password hashing and JWT token signing/verification."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.clock import Clock
from app.config import Settings
from app.errors import AppError

_PASSWORD_HASHER = PasswordHasher()
JWT_ALGORITHM = "HS256"
AUD_WEB = "twiggy-web"
AUD_MCP = "twiggy-mcp"
SCOPE_WEB = "web:user"
SCOPE_MCP = "mcp:trade"
KNOWN_AUDIENCES: frozenset[str] = frozenset({AUD_WEB, AUD_MCP})


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    is_eval_user: bool
    scopes: frozenset[str]
    audiences: frozenset[str]
    jti: str


def hash_password(password: str) -> str:
    return _PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return bool(_PASSWORD_HASHER.verify(password_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def create_access_token(
    user_id: uuid.UUID,
    *,
    is_eval_user: bool,
    settings: Settings,
    clock: Clock,
) -> str:
    now_ts = int(clock.now().timestamp())
    if is_eval_user:
        audiences = [AUD_MCP]
        scope = SCOPE_MCP
        ttl = settings.jwt_eval_ttl_seconds
    else:
        audiences = [AUD_WEB, AUD_MCP]
        scope = f"{SCOPE_WEB} {SCOPE_MCP}"
        ttl = settings.jwt_web_ttl_seconds

    payload: dict[str, Any] = {
        "sub": str(user_id),
        "iss": settings.jwt_issuer,
        "aud": audiences,
        "scope": scope,
        "is_eval_user": is_eval_user,
        "iat": now_ts,
        "exp": now_ts + ttl,
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(payload, settings.jwt_secret_key.get_secret_value(), algorithm=JWT_ALGORITHM)


def decode_access_token(
    token: str,
    *,
    settings: Settings,
    clock: Clock,
    required_audience: str | None = None,
) -> Principal:
    if not token or not token.strip():
        raise AppError("UNAUTHENTICATED", "Missing bearer token.", status_code=401)

    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            issuer=settings.jwt_issuer,
            options={
                "require": ["sub", "iss", "aud", "exp", "iat", "jti"],
                "verify_signature": True,
                "verify_iss": True,
                "verify_aud": False,
                "verify_exp": False,
                "verify_iat": False,
            },
        )
    except jwt.InvalidTokenError as exc:
        raise AppError("UNAUTHENTICATED", "Invalid bearer token.", status_code=401) from exc

    now_ts = int(clock.now().timestamp())
    exp = claims.get("exp")
    if not isinstance(exp, int) or isinstance(exp, bool) or now_ts >= exp:
        raise AppError("UNAUTHENTICATED", "Bearer token has expired.", status_code=401)

    raw_aud = claims.get("aud")
    if isinstance(raw_aud, str):
        aud_set = frozenset({raw_aud})
    elif isinstance(raw_aud, list) and all(isinstance(a, str) for a in raw_aud):
        aud_set = frozenset(raw_aud)
    else:
        raise AppError("UNAUTHENTICATED", "Invalid token audience.", status_code=401)

    if required_audience is not None:
        if required_audience not in aud_set:
            raise AppError(
                "UNAUTHENTICATED",
                "Token audience not accepted for this endpoint.",
                status_code=401,
            )
    elif not (aud_set & KNOWN_AUDIENCES):
        raise AppError("UNAUTHENTICATED", "Unrecognized token audience.", status_code=401)

    raw_sub = claims.get("sub")
    try:
        user_id = uuid.UUID(str(raw_sub))
    except (ValueError, TypeError) as exc:
        raise AppError("UNAUTHENTICATED", "Invalid token subject.", status_code=401) from exc

    raw_scope = claims.get("scope", "")
    scopes = frozenset(s for s in str(raw_scope).split() if s)
    is_eval_user = bool(claims.get("is_eval_user", False))
    jti = str(claims["jti"])

    return Principal(
        user_id=user_id,
        is_eval_user=is_eval_user,
        scopes=scopes,
        audiences=aud_set,
        jti=jti,
    )
