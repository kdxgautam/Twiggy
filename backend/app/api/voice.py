"""Authenticated LiveKit voice token issuance and guarded utterance forwarding API."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from livekit import api as lk_api
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.thread_service import create_thread, touch_thread, verify_thread_ownership
from app.agent.workflow import GenieWorkflow
from app.auth.dependencies import get_authenticated_principal
from app.auth.security import Principal
from app.clock import Clock
from app.commerce.cart_service import view_cart
from app.config import Settings
from app.db.session import get_db
from app.errors import AppError
from app.voice.guards import assess_voice_transcript, build_voice_readback

router = APIRouter(prefix="/api/voice", tags=["voice"])


class VoiceTokenRequest(BaseModel):
    thread_id: str | None = Field(default=None, max_length=128)


class VoiceUtteranceRequest(BaseModel):
    transcript: str = Field(max_length=2000)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    is_final: bool = True
    turn_id: str | None = Field(default=None, max_length=64)


def _get_room_sessions(request: Request) -> dict[str, dict[str, Any]]:
    sessions = getattr(request.app.state, "voice_room_sessions", None)
    if isinstance(sessions, dict):
        return sessions
    sessions = {}
    request.app.state.voice_room_sessions = sessions
    return sessions


def _compute_worker_hmac(secret: str, room_name: str) -> str:
    return hmac.new(secret.encode("utf-8"), room_name.encode("utf-8"), hashlib.sha256).hexdigest()


async def _execute_voice_utterance(
    *,
    thread_id: str,
    payload: VoiceUtteranceRequest,
    request: Request,
    principal: Principal,
    db: Session,
) -> dict[str, Any]:
    verify_thread_ownership(db, user_id=principal.user_id, thread_id=thread_id)
    workflow: GenieWorkflow = request.app.state.genie_workflow
    clock: Clock = request.app.state.clock
    cfg: Settings = request.app.state.settings

    state = await workflow.get_thread_state(thread_id)
    current_phase = str(state.get("phase") or "INTAKE")
    assessment = assess_voice_transcript(
        payload.transcript,
        confidence=payload.confidence,
        is_final=payload.is_final,
        phase=current_phase,
        min_confidence=cfg.voice_min_confidence,
    )

    if not assessment.safe_to_commit:
        cart_snapshot = view_cart(
            db,
            user_id=principal.user_id,
            clock=clock,
            availability_mode=cfg.availability_mode,
        )
        return {
            "committed": False,
            "guard_blocked": True,
            "voice_assessment": assessment.model_dump(),
            "spoken_reply": (
                "I didn't catch that clearly — please repeat your request or confirm the "
                "items and total shown in your cart."
            ),
            "phase": current_phase,
            "cart_snapshot": cart_snapshot,
            "turn_result": None,
        }

    result = await workflow.run_turn(
        principal=principal,
        thread_id=thread_id,
        user_message=assessment.sanitized_text,
        turn_id=payload.turn_id,
    )
    touch_thread(db, user_id=principal.user_id, thread_id=thread_id, clock=clock)
    spoken_reply = build_voice_readback(result, requires_readback=assessment.requires_readback)

    return {
        "committed": True,
        "guard_blocked": False,
        "voice_assessment": assessment.model_dump(),
        "spoken_reply": spoken_reply,
        "phase": result.phase,
        "cart_snapshot": result.cart_snapshot,
        "turn_result": result.model_dump(),
    }


@router.post("/token")
def post_voice_token(
    request: Request,
    payload: VoiceTokenRequest | None = None,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    cfg: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock

    lk_url = (cfg.livekit_url or "").strip()
    lk_key = cfg.livekit_api_key.get_secret_value().strip() if cfg.livekit_api_key else ""
    lk_secret = (
        cfg.livekit_api_secret.get_secret_value().strip() if cfg.livekit_api_secret else ""
    )
    if not lk_url or not lk_key or not lk_secret:
        raise AppError(
            "VOICE_NOT_CONFIGURED",
            "LiveKit voice credentials are not configured.",
            status_code=503,
        )

    req_thread_id = payload.thread_id.strip() if payload and payload.thread_id else None
    if req_thread_id:
        verify_thread_ownership(db, user_id=principal.user_id, thread_id=req_thread_id)
        resolved_thread_id = req_thread_id
    else:
        thread = create_thread(db, user_id=principal.user_id, clock=clock)
        resolved_thread_id = thread.thread_id

    room_name = f"twiggy-{principal.user_id.hex[:8]}-{uuid.uuid4().hex[:8]}"
    identity = f"user-{principal.user_id.hex[:12]}"
    now = clock.now()
    sessions = _get_room_sessions(request)
    expired = [k for k, v in sessions.items() if v["expires_at"] <= now]
    for k in expired:
        sessions.pop(k, None)
    # Keep user Principal strictly server-side (never in LiveKit metadata).
    sessions[room_name] = {
        "principal": principal,
        "thread_id": resolved_thread_id,
        "expires_at": now + timedelta(seconds=600),
    }

    # Never place Twiggy JWTs or PII in LiveKit metadata.
    token = (
        lk_api.AccessToken(lk_key, lk_secret)
        .with_identity(identity)
        .with_name(f"user-{principal.user_id.hex[:8]}")
        .with_ttl(timedelta(minutes=10))
        .with_metadata(json.dumps({"thread_id": resolved_thread_id}))
        .with_grants(
            lk_api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
            )
        )
        .to_jwt()
    )
    return {
        "url": lk_url,
        "token": token,
        "room_name": room_name,
        "identity": identity,
        "thread_id": resolved_thread_id,
        "expires_in_seconds": 600,
    }


@router.post("/threads/{thread_id}/utterance")
async def post_voice_utterance(
    thread_id: str,
    payload: VoiceUtteranceRequest,
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    return await _execute_voice_utterance(
        thread_id=thread_id,
        payload=payload,
        request=request,
        principal=principal,
        db=db,
    )


@router.post("/rooms/{room_name}/utterance")
async def post_voice_room_utterance(
    room_name: str,
    payload: VoiceUtteranceRequest,
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    cfg: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    lk_secret = (
        cfg.livekit_api_secret.get_secret_value().strip() if cfg.livekit_api_secret else ""
    )
    if not lk_secret:
        raise AppError(
            "VOICE_NOT_CONFIGURED",
            "LiveKit voice credentials are not configured.",
            status_code=503,
        )

    provided_sig = request.headers.get("X-Voice-Worker-Auth", "").strip()
    expected_sig = _compute_worker_hmac(lk_secret, room_name)
    if not provided_sig or not hmac.compare_digest(provided_sig, expected_sig):
        raise AppError(
            "UNAUTHENTICATED",
            "Invalid or missing voice worker authorization.",
            status_code=401,
        )

    sessions = _get_room_sessions(request)
    entry = sessions.get(room_name)
    if entry is None or entry["expires_at"] <= clock.now():
        sessions.pop(room_name, None)
        raise AppError(
            "UNAUTHENTICATED",
            "Voice room session not found or expired.",
            status_code=401,
        )

    principal: Principal = entry["principal"]
    thread_id: str = entry["thread_id"]
    return await _execute_voice_utterance(
        thread_id=thread_id,
        payload=payload,
        request=request,
        principal=principal,
        db=db,
    )
