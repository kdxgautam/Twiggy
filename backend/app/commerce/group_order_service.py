"""Group ordering via shared link backed by the host's authoritative single-restaurant cart.

Security and safety invariants:
- Raw share tokens and participant tokens are NEVER stored in the DB (SHA-256 hashed).
- Guest endpoints never expose host email, phone, address, or JWT.
- Every friend's item passes the host's hard diet & allergen rules and single-restaurant lock.
- Friends can only remove their own items (matching participant token hash).
- Any group cart mutation bumps cart.version and invalidates active confirmations.
- Only the authenticated host can lock/unlock, preview, approve >INR 2,000, or place orders.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.catalogue.eligibility import (
    ALLERGEN_DISCLAIMER,
    dish_ineligibility_reasons,
    effective_diet,
    merge_excluded_allergens,
)
from app.catalogue.geo import is_restaurant_accepting_orders
from app.catalogue.service import AvailabilityMode, get_menu
from app.clock import Clock
from app.db.models import (
    Cart,
    CartItem,
    CheckoutConfirmation,
    Dish,
    DishAllergen,
    GroupOrderEntry,
    GroupOrderSession,
    Profile,
    Restaurant,
)
from app.errors import AppError

MAX_GROUP_TOTAL_ITEMS = 25
MAX_ENTRY_QTY = 10
_HOST_TOKEN_HASH = "host"


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _sanitize_name(name: str) -> str:
    cleaned = " ".join(name.strip().split())
    if not cleaned:
        raise AppError("VALIDATION_ERROR", "Please enter your name to join.", status_code=422)
    return cleaned[:40]


def _get_or_create_active_cart(db: Session, user_id: uuid.UUID, now: datetime) -> Cart:
    cart = db.execute(
        select(Cart)
        .where(Cart.user_id == user_id, Cart.status == "ACTIVE")
        .with_for_update()
    ).scalar_one_or_none()
    if cart is not None:
        return cart
    cart = Cart(user_id=user_id, status="ACTIVE", version=1, updated_at=now)
    db.add(cart)
    db.flush()
    return cart


def _expire_if_past(session: GroupOrderSession, now: datetime) -> bool:
    if session.status in ("OPEN", "LOCKED") and session.expires_at <= now:
        session.status = "EXPIRED"
        return True
    return False


def _load_dishes_and_allergens(
    db: Session, dish_ids: list[str]
) -> dict[str, tuple[Dish, list[str]]]:
    if not dish_ids:
        return {}
    dishes = db.execute(select(Dish).where(Dish.id.in_(dish_ids))).scalars().all()
    alg_rows = db.execute(
        select(DishAllergen.dish_id, DishAllergen.allergen)
        .where(DishAllergen.dish_id.in_(dish_ids))
        .order_by(DishAllergen.dish_id, DishAllergen.allergen)
    ).all()
    alg_map: dict[str, list[str]] = defaultdict(list)
    for d_id, alg in alg_rows:
        alg_map[d_id].append(alg)
    return {d.id: (d, alg_map.get(d.id, [])) for d in dishes}


def _sync_cart_from_group_entries(
    db: Session,
    *,
    session: GroupOrderSession,
    cart: Cart,
    now: datetime,
) -> None:
    entries = (
        db.execute(select(GroupOrderEntry).where(GroupOrderEntry.session_id == session.id))
        .scalars()
        .all()
    )
    qty_by_dish: dict[str, int] = defaultdict(int)
    for entry in entries:
        qty_by_dish[entry.dish_id] += int(entry.quantity)

    dish_map = _load_dishes_and_allergens(db, list(qty_by_dish.keys()))
    existing_items = {
        ci.dish_id: ci
        for ci in db.execute(select(CartItem).where(CartItem.cart_id == cart.id)).scalars().all()
    }

    for dish_id, ci in list(existing_items.items()):
        if dish_id not in qty_by_dish:
            db.delete(ci)

    for dish_id, total_qty in qty_by_dish.items():
        capped_qty = min(total_qty, 50)
        dish_obj = dish_map[dish_id][0]
        if dish_id in existing_items:
            ci = existing_items[dish_id]
            ci.quantity = capped_qty
            ci.unit_price_paise = dish_obj.price_paise
            ci.updated_at = now
        else:
            db.add(
                CartItem(
                    cart_id=cart.id,
                    dish_id=dish_id,
                    quantity=capped_qty,
                    unit_price_paise=dish_obj.price_paise,
                    added_at=now,
                    updated_at=now,
                )
            )

    cart.restaurant_id = session.restaurant_id if qty_by_dish else None
    cart.version = int(cart.version) + 1
    cart.updated_at = now

    # Invalidate any active preview confirmations whenever the group basket mutates.
    active_confs = (
        db.execute(
            select(CheckoutConfirmation).where(
                CheckoutConfirmation.cart_id == cart.id,
                CheckoutConfirmation.status.in_(("PREVIEWED", "HIGH_VALUE_APPROVED")),
            )
        )
        .scalars()
        .all()
    )
    for conf in active_confs:
        conf.status = "INVALIDATED"


def _serialize_entries_and_splits(
    db: Session,
    *,
    session: GroupOrderSession,
    viewer_token_hash: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float]:
    entries = (
        db.execute(
            select(GroupOrderEntry)
            .where(GroupOrderEntry.session_id == session.id)
            .order_by(GroupOrderEntry.created_at, GroupOrderEntry.id)
        )
        .scalars()
        .all()
    )
    dish_map = _load_dishes_and_allergens(db, list({e.dish_id for e in entries}))
    entry_payloads: list[dict[str, Any]] = []
    split_totals: dict[str, dict[str, Any]] = {}
    total_paise = 0

    for entry in entries:
        dish, allergens = dish_map[entry.dish_id]
        line_paise = int(dish.price_paise) * int(entry.quantity)
        total_paise += line_paise
        is_mine = bool(
            viewer_token_hash is not None and entry.participant_token_hash == viewer_token_hash
        )
        entry_payloads.append(
            {
                "id": str(entry.id),
                "dish_id": dish.id,
                "dish_name": dish.name,
                "veg_type": dish.veg_type,
                "allergens": allergens,
                "participant_name": entry.participant_name,
                "quantity": int(entry.quantity),
                "unit_price_inr": dish.price_paise / 100.0,
                "line_total_inr": line_paise / 100.0,
                "is_mine": is_mine,
            }
        )
        split_key = entry.participant_token_hash
        if split_key not in split_totals:
            split_totals[split_key] = {
                "participant_name": entry.participant_name,
                "item_count": 0,
                "subtotal_paise": 0,
                "is_host": split_key == _HOST_TOKEN_HASH,
            }
        split_totals[split_key]["item_count"] += int(entry.quantity)
        split_totals[split_key]["subtotal_paise"] += line_paise

    splits = [
        {
            "participant_name": s["participant_name"],
            "item_count": s["item_count"],
            "subtotal_inr": s["subtotal_paise"] / 100.0,
            "is_host": s["is_host"],
        }
        for s in split_totals.values()
    ]
    return entry_payloads, splits, total_paise / 100.0


def _serialize_host_session(
    db: Session,
    *,
    session: GroupOrderSession,
    raw_share_token: str | None = None,
) -> dict[str, Any]:
    rest = db.get(Restaurant, session.restaurant_id)
    entries, splits, total_inr = _serialize_entries_and_splits(
        db, session=session, viewer_token_hash=_HOST_TOKEN_HASH
    )
    payload: dict[str, Any] = {
        "session_id": str(session.id),
        "restaurant_id": session.restaurant_id,
        "restaurant_name": rest.name if rest else session.restaurant_id,
        "status": session.status,
        "expires_at": session.expires_at.isoformat(),
        "total_inr": total_inr,
        "entries": entries,
        "splits": splits,
    }
    if raw_share_token is not None:
        payload["share_token"] = raw_share_token
    return payload


def create_group_session(
    db: Session,
    *,
    host_user_id: uuid.UUID,
    clock: Clock,
    availability_mode: AvailabilityMode,
    restaurant_id: str | None = None,
    ttl_minutes: int = 60,
) -> dict[str, Any]:
    now = clock.now()
    cart = _get_or_create_active_cart(db, host_user_id, now)
    resolved_rest_id = cart.restaurant_id or (restaurant_id.strip() if restaurant_id else None)
    if not resolved_rest_id:
        raise AppError(
            "VALIDATION_ERROR",
            "Add at least one item or pick a restaurant before starting a group order.",
            status_code=422,
        )
    rest = db.get(Restaurant, resolved_rest_id)
    if rest is None:
        raise AppError("NOT_FOUND", "Restaurant not found.", status_code=404)
    if not is_restaurant_accepting_orders(
        rest.is_open, rest.open_hours, mode=availability_mode, now_utc=now
    ):
        raise AppError(
            "RESTAURANT_CLOSED",
            f"{rest.name} is currently closed and cannot accept group orders.",
            status_code=409,
        )

    # Expire any prior open/locked sessions on this cart.
    old_sessions = (
        db.execute(
            select(GroupOrderSession).where(
                GroupOrderSession.cart_id == cart.id,
                GroupOrderSession.status.in_(("OPEN", "LOCKED")),
            )
        )
        .scalars()
        .all()
    )
    for old in old_sessions:
        old.status = "EXPIRED"

    raw_share_token = secrets.token_urlsafe(24)
    session = GroupOrderSession(
        host_user_id=host_user_id,
        cart_id=cart.id,
        restaurant_id=rest.id,
        share_token_hash=_hash_token(raw_share_token),
        status="OPEN",
        expires_at=now + timedelta(minutes=max(5, min(ttl_minutes, 180))),
        created_at=now,
    )
    db.add(session)
    db.flush()

    # Seed current host cart items into the group order as Host entries.
    existing_items = (
        db.execute(select(CartItem).where(CartItem.cart_id == cart.id)).scalars().all()
    )
    for ci in existing_items:
        db.add(
            GroupOrderEntry(
                session_id=session.id,
                dish_id=ci.dish_id,
                participant_name="Host",
                participant_token_hash=_HOST_TOKEN_HASH,
                quantity=int(ci.quantity),
                created_at=now,
            )
        )
    db.flush()
    db.commit()
    return _serialize_host_session(db, session=session, raw_share_token=raw_share_token)


def get_active_group_session(
    db: Session,
    *,
    host_user_id: uuid.UUID,
    clock: Clock,
) -> dict[str, Any] | None:
    now = clock.now()
    cart = db.execute(
        select(Cart).where(Cart.user_id == host_user_id, Cart.status == "ACTIVE")
    ).scalar_one_or_none()
    if cart is None:
        return None
    session = db.execute(
        select(GroupOrderSession)
        .where(
            GroupOrderSession.cart_id == cart.id,
            GroupOrderSession.status.in_(("OPEN", "LOCKED")),
        )
        .order_by(GroupOrderSession.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if session is None:
        return None
    if _expire_if_past(session, now):
        db.commit()
        return None
    return _serialize_host_session(db, session=session)


def set_group_session_lock(
    db: Session,
    *,
    host_user_id: uuid.UUID,
    session_id: uuid.UUID,
    locked: bool,
    clock: Clock,
) -> dict[str, Any]:
    now = clock.now()
    session = db.get(GroupOrderSession, session_id)
    if session is None or session.host_user_id != host_user_id:
        raise AppError("NOT_FOUND", "Group order session not found.", status_code=404)
    if _expire_if_past(session, now):
        db.commit()
        raise AppError("GROUP_SESSION_EXPIRED", "Group order link has expired.", status_code=410)
    if session.status == "ORDERED":
        raise AppError(
            "GROUP_SESSION_CLOSED", "Group order has already been placed.", status_code=409
        )
    session.status = "LOCKED" if locked else "OPEN"
    db.commit()
    return _serialize_host_session(db, session=session)


def _load_session_by_share_token(
    db: Session,
    share_token: str,
    now: datetime,
    *,
    for_update: bool = False,
) -> GroupOrderSession:
    if not share_token or len(share_token) < 16:
        raise AppError("NOT_FOUND", "Invalid group order link.", status_code=404)
    stmt = select(GroupOrderSession).where(
        GroupOrderSession.share_token_hash == _hash_token(share_token)
    )
    if for_update:
        stmt = stmt.with_for_update()
    session = db.execute(stmt).scalar_one_or_none()
    if session is None:
        raise AppError("NOT_FOUND", "Group order link not found.", status_code=404)
    if _expire_if_past(session, now):
        db.commit()
        raise AppError("GROUP_SESSION_EXPIRED", "Group order link has expired.", status_code=410)
    return session


def _serialize_public_view(
    db: Session,
    *,
    session: GroupOrderSession,
    clock: Clock,
    availability_mode: AvailabilityMode,
    participant_token_hash: str | None = None,
    issued_participant_token: str | None = None,
) -> dict[str, Any]:
    rest = db.get(Restaurant, session.restaurant_id)
    if rest is None:
        raise AppError("NOT_FOUND", "Restaurant not found.", status_code=404)
    menu_res = get_menu(
        db,
        user_id=session.host_user_id,
        restaurant_id=session.restaurant_id,
        clock=clock,
        availability_mode=availability_mode,
        eligible_only=True,
    )
    entries, splits, total_inr = _serialize_entries_and_splits(
        db, session=session, viewer_token_hash=participant_token_hash
    )
    profile = db.execute(
        select(Profile).where(Profile.user_id == session.host_user_id)
    ).scalar_one_or_none()
    payload: dict[str, Any] = {
        "session_id": str(session.id),
        "status": session.status,
        "expires_at": session.expires_at.isoformat(),
        "restaurant": {
            "id": rest.id,
            "name": rest.name,
            "city": rest.city,
            "cuisine": rest.cuisine,
            "rating": rest.rating,
            "is_open": rest.is_open,
        },
        "policy": {
            "diet": profile.diet if profile else "veg",
            "excluded_allergens": list(profile.canonical_allergens) if profile else [],
        },
        "dishes": menu_res.get("dishes") or [],
        "entries": entries,
        "splits": splits,
        "total_inr": total_inr,
        "allergen_disclaimer": ALLERGEN_DISCLAIMER,
    }
    if issued_participant_token is not None:
        payload["participant_token"] = issued_participant_token
    return payload


def get_public_group_session(
    db: Session,
    *,
    share_token: str,
    participant_token: str | None,
    clock: Clock,
    availability_mode: AvailabilityMode,
) -> dict[str, Any]:
    now = clock.now()
    session = _load_session_by_share_token(db, share_token, now)
    viewer_hash = _hash_token(participant_token) if participant_token else None
    return _serialize_public_view(
        db,
        session=session,
        clock=clock,
        availability_mode=availability_mode,
        participant_token_hash=viewer_hash,
    )


def add_group_item(
    db: Session,
    *,
    share_token: str,
    participant_name: str,
    dish_id: str,
    quantity: int,
    participant_token: str | None,
    clock: Clock,
    availability_mode: AvailabilityMode,
) -> dict[str, Any]:
    now = clock.now()
    clean_name = _sanitize_name(participant_name)
    if quantity < 1 or quantity > MAX_ENTRY_QTY:
        raise AppError(
            "VALIDATION_ERROR",
            f"Quantity must be between 1 and {MAX_ENTRY_QTY}.",
            status_code=422,
        )

    session = _load_session_by_share_token(db, share_token, now, for_update=True)
    if session.status != "OPEN":
        raise AppError(
            "GROUP_SESSION_LOCKED",
            "The host has locked this group order.",
            status_code=409,
        )

    dish = db.get(Dish, dish_id)
    if dish is None:
        raise AppError("NOT_FOUND", "Dish not found.", status_code=404)
    if dish.restaurant_id != session.restaurant_id:
        raise AppError(
            "SINGLE_RESTAURANT_CONFLICT",
            "Group orders only accept dishes from the host's selected restaurant.",
            status_code=409,
        )

    cart = db.execute(
        select(Cart).where(Cart.id == session.cart_id).with_for_update()
    ).scalar_one_or_none()
    profile = db.execute(
        select(Profile).where(Profile.user_id == session.host_user_id)
    ).scalar_one_or_none()
    if cart is None or profile is None:
        raise AppError("NOT_FOUND", "Host cart not found.", status_code=404)

    allergens = [
        r[0]
        for r in db.execute(
            select(DishAllergen.allergen).where(DishAllergen.dish_id == dish.id)
        ).all()
    ]
    eff_diet = effective_diet(profile.diet, cart.explicit_diet)
    excl_can, unsup = merge_excluded_allergens(profile, cart.explicit_excluded_allergens)
    reasons = dish_ineligibility_reasons(
        dish,
        allergens,
        eff_diet=eff_diet,
        excluded_canonical=excl_can,
        unsupported_allergens=unsup,
    )
    if reasons:
        code = "ALLERGEN_VIOLATION" if "ALLERGEN_CONFLICT" in reasons else "DIET_VIOLATION"
        raise AppError(
            code,
            "This dish violates the host's dietary or allergen guardrails.",
            status_code=422,
            details={"reasons": reasons},
        )

    existing_entries = (
        db.execute(select(GroupOrderEntry).where(GroupOrderEntry.session_id == session.id))
        .scalars()
        .all()
    )
    current_total_qty = sum(int(e.quantity) for e in existing_entries)
    if current_total_qty + quantity > MAX_GROUP_TOTAL_ITEMS:
        raise AppError(
            "VALIDATION_ERROR",
            f"Group order limit reached (max {MAX_GROUP_TOTAL_ITEMS} total items).",
            status_code=422,
        )

    issued_token: str | None = None
    if participant_token and participant_token.strip():
        raw_p_token = participant_token.strip()
    else:
        raw_p_token = secrets.token_urlsafe(18)
        issued_token = raw_p_token
    p_hash = _hash_token(raw_p_token)

    entry = next(
        (
            e
            for e in existing_entries
            if e.participant_token_hash == p_hash and e.dish_id == dish.id
        ),
        None,
    )
    if entry is not None:
        new_qty = int(entry.quantity) + int(quantity)
        if new_qty > MAX_ENTRY_QTY:
            raise AppError(
                "VALIDATION_ERROR",
                f"Max {MAX_ENTRY_QTY} of the same dish per person.",
                status_code=422,
            )
        entry.quantity = new_qty
        entry.participant_name = clean_name
    else:
        db.add(
            GroupOrderEntry(
                session_id=session.id,
                dish_id=dish.id,
                participant_name=clean_name,
                participant_token_hash=p_hash,
                quantity=int(quantity),
                created_at=now,
            )
        )

    db.flush()
    _sync_cart_from_group_entries(db, session=session, cart=cart, now=now)
    db.commit()
    return _serialize_public_view(
        db,
        session=session,
        clock=clock,
        availability_mode=availability_mode,
        participant_token_hash=p_hash,
        issued_participant_token=issued_token,
    )


def remove_group_item(
    db: Session,
    *,
    share_token: str,
    entry_id: uuid.UUID,
    participant_token: str | None,
    clock: Clock,
    availability_mode: AvailabilityMode,
) -> dict[str, Any]:
    now = clock.now()
    if not participant_token or not participant_token.strip():
        raise AppError(
            "FORBIDDEN", "Participant token required to remove an item.", status_code=403
        )
    p_hash = _hash_token(participant_token.strip())

    session = _load_session_by_share_token(db, share_token, now, for_update=True)
    if session.status != "OPEN":
        raise AppError(
            "GROUP_SESSION_LOCKED",
            "The host has locked this group order.",
            status_code=409,
        )

    entry = db.get(GroupOrderEntry, entry_id)
    if entry is None or entry.session_id != session.id:
        raise AppError("NOT_FOUND", "Group order item not found.", status_code=404)
    if entry.participant_token_hash != p_hash:
        raise AppError("FORBIDDEN", "You can only remove your own items.", status_code=403)

    cart = db.execute(
        select(Cart).where(Cart.id == session.cart_id).with_for_update()
    ).scalar_one_or_none()
    db.execute(delete(GroupOrderEntry).where(GroupOrderEntry.id == entry.id))
    db.flush()
    if cart is not None:
        _sync_cart_from_group_entries(db, session=session, cart=cart, now=now)
    db.commit()
    return _serialize_public_view(
        db,
        session=session,
        clock=clock,
        availability_mode=availability_mode,
        participant_token_hash=p_hash,
    )
