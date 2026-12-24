"""Authenticated chat thread and SSE turn streaming API for Twiggy Genie."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.thread_service import (
    create_thread,
    list_threads,
    serialize_thread,
    touch_thread,
    verify_thread_ownership,
)
from app.agent.workflow import GenieTurnResult, GenieWorkflow
from app.auth.dependencies import get_authenticated_principal
from app.auth.security import Principal
from app.clock import Clock
from app.commerce.cart_service import view_cart
from app.config import Settings
from app.db.session import get_db

router = APIRouter(prefix="/api/chat", tags=["chat"])


class ChatTurnRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    stream: bool = False
    turn_id: str | None = Field(default=None, max_length=64)


def _format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _turn_sse_stream(result: GenieTurnResult) -> AsyncIterator[str]:
    async def _gen() -> AsyncIterator[str]:
        for entry in result.tool_trace:
            yield _format_sse("tool_end", entry.model_dump())
        if result.cart_snapshot is not None:
            yield _format_sse("cart_snapshot", result.cart_snapshot)
        if result.preview_snapshot is not None:
            yield _format_sse("preview", result.preview_snapshot)
        if (
            result.phase == "AWAITING_HIGH_VALUE_APPROVAL"
            or result.requires_high_value_approval
        ):
            yield _format_sse(
                "approval_required",
                {
                    "phase": result.phase,
                    "total_inr": result.pending_confirmation_total_inr,
                    "requires_high_value_approval": result.requires_high_value_approval,
                },
            )
        if result.order_snapshot is not None:
            yield _format_sse("order_event", result.order_snapshot)
        yield _format_sse("message_delta", {"delta": result.reply})
        yield _format_sse(
            "done",
            {
                "thread_id": result.thread_id,
                "turn_id": result.turn_id,
                "phase": result.phase,
                "stopped_reason": result.stopped_reason,
                "last_order_id": result.last_order_id,
                "usage": result.usage.model_dump(),
            },
        )

    return _gen()


@router.post("/threads", status_code=201)
def post_create_thread(
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    clock: Clock = request.app.state.clock
    thread = create_thread(db, user_id=principal.user_id, clock=clock)
    return serialize_thread(thread)


@router.get("/threads")
def get_list_threads(
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    threads = list_threads(db, user_id=principal.user_id)
    return {"threads": [serialize_thread(t) for t in threads]}


@router.get("/threads/{thread_id}/messages")
async def get_thread_messages(
    thread_id: str,
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    verify_thread_ownership(db, user_id=principal.user_id, thread_id=thread_id)
    workflow: GenieWorkflow = request.app.state.genie_workflow
    clock: Clock = request.app.state.clock
    cfg: Settings = request.app.state.settings
    state = await workflow.get_thread_state(thread_id)
    cart_snapshot = view_cart(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=cfg.availability_mode,
    )
    state["cart_snapshot"] = cart_snapshot
    return state


@router.post("/threads/{thread_id}/turns", response_model=None)
async def post_thread_turn(
    thread_id: str,
    payload: ChatTurnRequest,
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any] | StreamingResponse:
    verify_thread_ownership(db, user_id=principal.user_id, thread_id=thread_id)
    workflow: GenieWorkflow = request.app.state.genie_workflow
    clock: Clock = request.app.state.clock

    result = await workflow.run_turn(
        principal=principal,
        thread_id=thread_id,
        user_message=payload.message,
        turn_id=payload.turn_id,
    )
    touch_thread(db, user_id=principal.user_id, thread_id=thread_id, clock=clock)

    accept = request.headers.get("accept", "")
    if payload.stream or "text/event-stream" in accept.lower():
        return StreamingResponse(
            _turn_sse_stream(result),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
    return result.model_dump()
