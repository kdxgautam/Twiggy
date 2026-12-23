"""Order listing, tracking, and idempotent cancellation domain services."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.clock import Clock
from app.commerce.checkout_service import SIMULATION_NOTICE
from app.db.models import AuditEvent, Order, OrderEvent, OrderItem, Restaurant
from app.errors import AppError
from app.simulator.lifecycle import (
    CANCELLABLE_STATUSES,
    TERMINAL_STATUSES,
    next_event_sequence,
    reconcile_order_lifecycle,
)


def _parse_order_uuid(order_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(order_id.strip())
    except (ValueError, TypeError) as exc:
        raise AppError("NOT_FOUND", "Order not found.", status_code=404) from exc


def _serialize_order_detail(db: Session, order: Order) -> dict[str, Any]:
    rest = db.get(Restaurant, order.restaurant_id)
    items = (
        db.execute(
            select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.dish_id)
        )
        .scalars()
        .all()
    )
    events = (
        db.execute(
            select(OrderEvent)
            .where(OrderEvent.order_id == order.id)
            .order_by(OrderEvent.sequence.asc())
        )
        .scalars()
        .all()
    )
    return {
        "order_id": str(order.id),
        "order_number": order.order_number,
        "status": order.status,
        "cancellable": order.status in CANCELLABLE_STATUSES,
        "restaurant": {
            "id": order.restaurant_id,
            "name": rest.name if rest is not None else order.restaurant_id,
            "city": rest.city if rest is not None else str(order.address_snapshot.get("city", "")),
        },
        "items": [
            {
                "dish_id": item.dish_id,
                "name": item.dish_name_snapshot,
                "quantity": item.quantity,
                "unit_price_inr": item.unit_price_paise / 100.0,
                "line_total_inr": item.line_total_paise / 100.0,
            }
            for item in items
        ],
        "pricing": {
            "subtotal_inr": order.subtotal_paise / 100.0,
            "delivery_fee_inr": order.delivery_fee_paise / 100.0,
            "tax_inr": order.tax_paise / 100.0,
            "total_inr": order.total_paise / 100.0,
        },
        "eta": {
            "prep_minutes": order.prep_minutes,
            "travel_minutes": order.travel_minutes,
            "estimated_eta_minutes": order.eta_minutes,
        },
        "placed_at": order.placed_at.isoformat(),
        "cancelled_at": order.cancelled_at.isoformat() if order.cancelled_at is not None else None,
        "cancel_reason": order.cancel_reason,
        "events": [
            {
                "sequence": ev.sequence,
                "from_status": ev.from_status,
                "to_status": ev.to_status,
                "actor_type": ev.actor_type,
                "reason": ev.reason,
                "occurred_at": ev.occurred_at.isoformat(),
            }
            for ev in events
        ],
        "simulation_notice": SIMULATION_NOTICE,
    }


def list_orders(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    try:
        total_count = int(
            db.execute(
                select(func.count()).select_from(Order).where(Order.user_id == user_id)
            ).scalar_one()
        )
        # Lock and reconcile non-terminal orders in deterministic ID order.
        active_orders = (
            db.execute(
                select(Order)
                .where(Order.user_id == user_id, Order.status.notin_(TERMINAL_STATUSES))
                .order_by(Order.id.asc())
                .with_for_update()
            )
            .scalars()
            .all()
        )
        for ord_obj in active_orders:
            reconcile_order_lifecycle(db, ord_obj, clock)
        db.commit()

        page_orders = (
            db.execute(
                select(Order)
                .where(Order.user_id == user_id)
                .order_by(Order.placed_at.desc(), Order.id.desc())
                .limit(limit)
                .offset(offset)
            )
            .scalars()
            .all()
        )
        return {
            "orders": [_serialize_order_detail(db, o) for o in page_orders],
            "total_count": total_count,
            "limit": limit,
            "offset": offset,
        }
    except Exception:
        db.rollback()
        raise


def track_order(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    order_id: str,
) -> dict[str, Any]:
    oid = _parse_order_uuid(order_id)
    try:
        order = db.execute(
            select(Order).where(Order.id == oid, Order.user_id == user_id).with_for_update()
        ).scalar_one_or_none()
        if order is None:
            raise AppError("NOT_FOUND", "Order not found.", status_code=404)
        reconcile_order_lifecycle(db, order, clock)
        db.commit()
        return _serialize_order_detail(db, order)
    except AppError:
        if db.in_transaction():
            db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def cancel_order(
    db: Session,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    order_id: str,
    reason: str | None = None,
) -> dict[str, Any]:
    oid = _parse_order_uuid(order_id)
    now = clock.now()
    try:
        order = db.execute(
            select(Order).where(Order.id == oid, Order.user_id == user_id).with_for_update()
        ).scalar_one_or_none()
        if order is None:
            raise AppError("NOT_FOUND", "Order not found.", status_code=404)

        # Always reconcile due transitions before checking cancellability.
        reconcile_order_lifecycle(db, order, clock)

        if order.status == "CANCELLED":
            db.commit()
            return _serialize_order_detail(db, order)

        if order.status not in CANCELLABLE_STATUSES:
            current_status = order.status
            db.commit()
            raise AppError(
                "ORDER_NOT_CANCELLABLE",
                f"Order cannot be cancelled once in status '{current_status}'. "
                "Cancellation is allowed only before PREPARING.",
                status_code=409,
                details={
                    "order_id": str(order.id),
                    "current_status": current_status,
                    "cancellable_until": "ACCEPTED",
                },
            )

        prev_status = order.status
        clean_reason = reason.strip() if reason and reason.strip() else "Cancelled by user."
        seq = next_event_sequence(db, order.id)
        order.status = "CANCELLED"
        order.cancelled_at = now
        order.cancel_reason = clean_reason
        order.updated_at = now
        db.add(
            OrderEvent(
                order_id=order.id,
                sequence=seq,
                from_status=prev_status,
                to_status="CANCELLED",
                actor_type="USER",
                actor_id=user_id,
                reason=clean_reason,
                occurred_at=now,
            )
        )
        db.add(
            AuditEvent(
                user_id=user_id,
                actor_type="USER",
                event_type="ORDER_CANCELLED",
                entity_type="order",
                entity_id=str(order.id),
                payload={
                    "from_status": prev_status,
                    "reason": clean_reason,
                    "sequence": seq,
                },
                created_at=now,
            )
        )
        db.commit()
        return _serialize_order_detail(db, order)
    except AppError:
        if db.in_transaction():
            db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
