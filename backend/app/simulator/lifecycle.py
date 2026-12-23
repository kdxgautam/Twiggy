"""Stateless, restart-safe simulated order lifecycle reconciliation.

Advances orders forward-only using persisted placed_at timestamps and an
injectable UTC clock. Never relies on in-memory background timers.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.clock import Clock
from app.db.models import AuditEvent, Order, OrderEvent

ACCEPT_OFFSET_SECONDS = 30
PREPARE_OFFSET_SECONDS = 90
MIN_OUT_FOR_DELIVERY_SECONDS = 120
MIN_DELIVERED_SECONDS = 180

FORWARD_STATUSES: tuple[str, ...] = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)
CANCELLABLE_STATUSES: frozenset[str] = frozenset({"PLACED", "ACCEPTED"})
TERMINAL_STATUSES: frozenset[str] = frozenset({"DELIVERED", "CANCELLED"})


def compute_stage_offsets(order: Order) -> dict[str, int]:
    ofd_offset = max(MIN_OUT_FOR_DELIVERY_SECONDS, order.prep_minutes * 60)
    delivered_offset = max(MIN_DELIVERED_SECONDS, ofd_offset + 60, order.eta_minutes * 60)
    return {
        "ACCEPTED": ACCEPT_OFFSET_SECONDS,
        "PREPARING": PREPARE_OFFSET_SECONDS,
        "OUT_FOR_DELIVERY": ofd_offset,
        "DELIVERED": delivered_offset,
    }


def next_event_sequence(db: Session, order_id: object) -> int:
    max_seq = db.execute(
        select(func.coalesce(func.max(OrderEvent.sequence), 0)).where(
            OrderEvent.order_id == order_id
        )
    ).scalar_one()
    return int(max_seq) + 1


def reconcile_order_lifecycle(db: Session, order: Order, clock: Clock) -> list[OrderEvent]:
    """Reconcile any due forward transitions on an already row-locked Order."""
    if order.status in TERMINAL_STATUSES:
        return []

    now = clock.now()
    offsets = compute_stage_offsets(order)
    current_idx = FORWARD_STATUSES.index(order.status)
    seq = next_event_sequence(db, order.id)
    created_events: list[OrderEvent] = []

    for next_status in FORWARD_STATUSES[current_idx + 1 :]:
        due_at = order.placed_at + timedelta(seconds=offsets[next_status])
        if now < due_at:
            break
        prev_status = order.status
        order.status = next_status
        order.updated_at = due_at
        ev = OrderEvent(
            order_id=order.id,
            sequence=seq,
            from_status=prev_status,
            to_status=next_status,
            actor_type="SYSTEM_SIMULATOR",
            actor_id=None,
            reason=f"Simulated lifecycle transition {prev_status} -> {next_status}.",
            occurred_at=due_at,
        )
        db.add(ev)
        db.add(
            AuditEvent(
                user_id=order.user_id,
                actor_type="SYSTEM_SIMULATOR",
                event_type="ORDER_STATUS_TRANSITION",
                entity_type="order",
                entity_id=str(order.id),
                payload={
                    "from_status": prev_status,
                    "to_status": next_status,
                    "sequence": seq,
                },
                created_at=due_at,
            )
        )
        created_events.append(ev)
        seq += 1

    if created_events:
        db.flush()
    return created_events
