"""Stateless, restart-safe Server-Sent Events stream for durable order lifecycle events.

Design invariants:
- Never holds a SQLAlchemy session open across async sleeps (Cloud Run / pooling safe).
- Reconciles forward transitions from persisted placed_at timestamps and injectable clock.
- Supports cursor resume via `after_sequence` query parameter or `Last-Event-ID` header.
- Emits `order_snapshot` on fresh connect or stale cursor, `order_event` on incremental deltas,
  `terminal` on DELIVERED/CANCELLED, and `resync` when the stream window elapses.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session, sessionmaker

from app.clock import Clock
from app.commerce.order_service import track_order
from app.simulator.lifecycle import TERMINAL_STATUSES

KEEPALIVE_INTERVAL_SECONDS = 15.0


def format_sse(event: str, data: dict[str, Any], event_id: int) -> str:
    return f"id: {event_id}\nevent: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def parse_after_sequence(after_sequence: int | None, last_event_id: str | None) -> int:
    if after_sequence is not None and after_sequence >= 0:
        return after_sequence
    if last_event_id is not None:
        raw = last_event_id.strip()
        if raw.isdigit():
            return int(raw)
    return 0


def _event_payload(detail: dict[str, Any], ev: dict[str, Any]) -> dict[str, Any]:
    return {
        "order_id": detail["order_id"],
        "order_number": detail["order_number"],
        "status": ev["to_status"],
        "cancellable": detail["cancellable"],
        "sequence": ev["sequence"],
        "from_status": ev["from_status"],
        "to_status": ev["to_status"],
        "actor_type": ev["actor_type"],
        "reason": ev["reason"],
        "occurred_at": ev["occurred_at"],
    }


def _terminal_payload(detail: dict[str, Any], last_seq: int) -> dict[str, Any]:
    events = detail.get("events") or []
    occurred_at = events[-1]["occurred_at"] if events else detail["placed_at"]
    return {
        "order_id": detail["order_id"],
        "order_number": detail["order_number"],
        "status": detail["status"],
        "final_sequence": last_seq,
        "occurred_at": occurred_at,
    }


async def order_event_stream(
    *,
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    order_id: str,
    clock: Clock,
    request: Request,
    after_seq: int = 0,
    poll_interval_ms: int = 1000,
    max_duration_seconds: float = 55.0,
    once: bool = False,
) -> AsyncIterator[str]:
    def _fetch_detail() -> dict[str, Any]:
        with session_factory() as db:
            return track_order(db, user_id=user_id, clock=clock, order_id=order_id)

    detail = _fetch_detail()
    events: list[dict[str, Any]] = detail.get("events") or []
    latest_seq = int(events[-1]["sequence"]) if events else 0

    if after_seq == 0 or after_seq > latest_seq:
        yield format_sse("order_snapshot", detail, latest_seq)
        last_sent_seq = latest_seq
    else:
        last_sent_seq = after_seq
        for ev in events:
            seq = int(ev["sequence"])
            if seq > last_sent_seq:
                yield format_sse("order_event", _event_payload(detail, ev), seq)
                last_sent_seq = seq

    if detail["status"] in TERMINAL_STATUSES:
        yield format_sse("terminal", _terminal_payload(detail, last_sent_seq), last_sent_seq)
        return

    if once:
        return

    start_mono = time.monotonic()
    last_emit_mono = start_mono
    poll_sleep = max(0.05, poll_interval_ms / 1000.0)

    while True:
        if await request.is_disconnected():
            return

        elapsed = time.monotonic() - start_mono
        if elapsed >= max_duration_seconds:
            yield format_sse(
                "resync",
                {
                    "order_id": detail["order_id"],
                    "last_sequence": last_sent_seq,
                    "reason": "stream_window_elapsed",
                },
                last_sent_seq,
            )
            return

        await asyncio.sleep(min(poll_sleep, max(0.01, max_duration_seconds - elapsed)))

        if await request.is_disconnected():
            return

        detail = _fetch_detail()
        events = detail.get("events") or []
        emitted = False
        for ev in events:
            seq = int(ev["sequence"])
            if seq > last_sent_seq:
                yield format_sse("order_event", _event_payload(detail, ev), seq)
                last_sent_seq = seq
                last_emit_mono = time.monotonic()
                emitted = True

        if detail["status"] in TERMINAL_STATUSES:
            yield format_sse("terminal", _terminal_payload(detail, last_sent_seq), last_sent_seq)
            return

        if not emitted and (time.monotonic() - last_emit_mono) >= KEEPALIVE_INTERVAL_SECONDS:
            yield ": keepalive\n\n"
            last_emit_mono = time.monotonic()
