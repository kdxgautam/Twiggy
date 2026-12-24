"""Database-backed ownership and lifecycle service for Genie conversation threads."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import Clock
from app.db.models import AgentThread
from app.errors import AppError


def serialize_thread(thread: AgentThread) -> dict[str, Any]:
    return {
        "thread_id": thread.thread_id,
        "last_event_seq": thread.last_event_seq,
        "created_at": thread.created_at.isoformat(),
        "updated_at": thread.updated_at.isoformat(),
    }


def create_thread(db: Session, *, user_id: uuid.UUID, clock: Clock) -> AgentThread:
    now = clock.now()
    thread = AgentThread(
        thread_id=f"thr_{uuid.uuid4().hex}",
        user_id=user_id,
        last_event_seq=0,
        created_at=now,
        updated_at=now,
    )
    db.add(thread)
    db.commit()
    db.refresh(thread)
    return thread


def list_threads(db: Session, *, user_id: uuid.UUID) -> list[AgentThread]:
    return list(
        db.execute(
            select(AgentThread)
            .where(AgentThread.user_id == user_id)
            .order_by(AgentThread.updated_at.desc(), AgentThread.thread_id.asc())
        )
        .scalars()
        .all()
    )


def verify_thread_ownership(
    db: Session, *, user_id: uuid.UUID, thread_id: str
) -> AgentThread:
    thread = db.get(AgentThread, thread_id)
    if thread is None or thread.user_id != user_id:
        raise AppError("NOT_FOUND", "Thread not found.", status_code=404)
    return thread


def touch_thread(
    db: Session, *, user_id: uuid.UUID, thread_id: str, clock: Clock
) -> AgentThread:
    thread = verify_thread_ownership(db, user_id=user_id, thread_id=thread_id)
    thread.last_event_seq += 1
    thread.updated_at = clock.now()
    db.commit()
    db.refresh(thread)
    return thread
