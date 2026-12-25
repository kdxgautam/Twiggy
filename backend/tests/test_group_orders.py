"""Tests for shared-link group orders (privacy, guardrails, ownership, lock, preview)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.auth.security import decode_access_token
from app.clock import FakeClock
from app.config import Settings
from app.db.models import (
    AuditEvent,
    Cart,
    CheckoutConfirmation,
    Dish,
    DishAllergen,
    GroupOrderSession,
    IdempotencyRecord,
    Order,
    Restaurant,
    User,
)
from app.main import create_app


@pytest.fixture(scope="module")
def seeded_engine_go(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


def _cleanup(engine: Engine, uid: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        s.execute(delete(GroupOrderSession).where(GroupOrderSession.host_user_id == uid))
        s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == uid))
        s.execute(delete(Order).where(Order.user_id == uid))
        s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
        s.execute(delete(Cart).where(Cart.user_id == uid))
        s.execute(delete(AuditEvent).where(AuditEvent.user_id == uid))
        s.execute(delete(User).where(User.id == uid))


def test_group_order_full_lifecycle_and_guardrails(
    seeded_engine_go: Engine, test_settings: Settings
) -> None:
    clock = FakeClock(datetime(2026, 12, 24, 7, 30, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key=SecretStr("test-secret-group-orders-key-at-least-32-bytes"),
        jwt_issuer="twiggy-genie-test",
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock)

    # Pick an open restaurant with at least 2 veg peanut-free dishes and ideally a blocked dish.
    with Session(seeded_engine_go) as s:
        open_rests = (
            s.execute(
                select(Restaurant)
                .where(Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True))
                .order_by(Restaurant.id)
            )
            .scalars()
            .all()
        )
        chosen_rest_id = ""
        eligible_dishes: list[Dish] = []
        blocked_dish: Dish | None = None
        other_rest_dish: Dish | None = None

        for rest in open_rests:
            dishes = (
                s.execute(
                    select(Dish)
                    .where(Dish.restaurant_id == rest.id)
                    .order_by(Dish.price_paise, Dish.id)
                )
                .scalars()
                .all()
            )
            elig: list[Dish] = []
            blk: Dish | None = None
            for d in dishes:
                algs = {
                    r[0]
                    for r in s.execute(
                        select(DishAllergen.allergen).where(DishAllergen.dish_id == d.id)
                    ).all()
                }
                if d.veg_type == "veg" and "peanut" not in algs:
                    elig.append(d)
                elif blk is None:
                    blk = d
            if len(elig) >= 2 and blk is not None:
                chosen_rest_id = rest.id
                eligible_dishes = elig
                blocked_dish = blk
                break

        assert chosen_rest_id and len(eligible_dishes) >= 2 and blocked_dish is not None
        other_rest_dish = s.execute(
            select(Dish).where(Dish.restaurant_id != chosen_rest_id).limit(1)
        ).scalar_one()

    uid: uuid.UUID | None = None
    try:
        with TestClient(app) as client:
            tok_r = client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 5000},
            )
            assert tok_r.status_code == 200
            host_tok = tok_r.json()["token"]
            uid = decode_access_token(host_tok, settings=cfg, clock=clock).user_id
            host_h = {"Authorization": f"Bearer {host_tok}"}

            # Host adds 1 dish and creates a preview.
            r_add = client.post(
                "/api/cart/items",
                headers=host_h,
                json={"dish_id": eligible_dishes[0].id, "quantity": 1},
            )
            assert r_add.status_code == 200
            v1 = r_add.json()["cart_version"]

            r_prev = client.post(
                "/api/checkout/preview",
                headers=host_h,
                json={"expected_cart_version": v1},
            )
            assert r_prev.status_code == 200
            stale_conf_id = r_prev.json()["confirmation_id"]

            # Host starts group order session.
            r_go = client.post("/api/group-orders", headers=host_h, json={})
            assert r_go.status_code == 200
            go_data = r_go.json()
            share_token = go_data["share_token"]
            session_id = go_data["session_id"]
            assert go_data["status"] == "OPEN"
            assert go_data["restaurant_id"] == chosen_rest_id

            # Public view hides host PII / tokens.
            r_pub = client.get(f"/api/group-orders/share/{share_token}")
            assert r_pub.status_code == 200
            pub_text = r_pub.text.lower()
            assert "email" not in pub_text
            assert "address" not in pub_text
            assert host_tok not in pub_text

            # Friend A adds an eligible dish.
            r_fa = client.post(
                f"/api/group-orders/share/{share_token}/items",
                json={"participant_name": "Rohan", "dish_id": eligible_dishes[1].id, "quantity": 1},
            )
            assert r_fa.status_code == 200
            fa_data = r_fa.json()
            fa_token = fa_data["participant_token"]
            rohan_entry = next(e for e in fa_data["entries"] if e["participant_name"] == "Rohan")
            assert rohan_entry["is_mine"] is True

            # Host cart version bumped -> stale preview is rejected on place_order.
            r_cart_after = client.get("/api/cart", headers=host_h)
            assert r_cart_after.json()["cart_version"] > v1
            assert len(r_cart_after.json()["items"]) == 2
            r_stale_place = client.post(
                "/api/orders",
                headers=host_h,
                json={"confirmation_id": stale_conf_id, "idempotency_key": "go-stale-1"},
            )
            assert r_stale_place.status_code in (409, 422)

            # Friend cannot add a dish violating host's diet/allergen rules.
            r_blk = client.post(
                f"/api/group-orders/share/{share_token}/items",
                json={"participant_name": "Priya", "dish_id": blocked_dish.id, "quantity": 1},
            )
            assert r_blk.status_code == 422

            # Friend cannot add a dish from another restaurant.
            r_other = client.post(
                f"/api/group-orders/share/{share_token}/items",
                json={"participant_name": "Priya", "dish_id": other_rest_dish.id, "quantity": 1},
            )
            assert r_other.status_code == 409

            # Friend B cannot remove Friend A's item.
            r_del_bad = client.delete(
                f"/api/group-orders/share/{share_token}/items/{rohan_entry['id']}",
                headers={"X-Group-Participant-Token": "wrong-participant-token"},
            )
            assert r_del_bad.status_code == 403

            # Friend A can remove their own item, then re-add it.
            r_del_ok = client.delete(
                f"/api/group-orders/share/{share_token}/items/{rohan_entry['id']}",
                headers={"X-Group-Participant-Token": fa_token},
            )
            assert r_del_ok.status_code == 200
            r_fa2 = client.post(
                f"/api/group-orders/share/{share_token}/items",
                headers={"X-Group-Participant-Token": fa_token},
                json={"participant_name": "Rohan", "dish_id": eligible_dishes[1].id, "quantity": 1},
            )
            assert r_fa2.status_code == 200

            # Host locks session -> friend edits blocked with 409.
            r_lock = client.post(
                f"/api/group-orders/{session_id}/lock",
                headers=host_h,
                json={"locked": True},
            )
            assert r_lock.status_code == 200
            assert r_lock.json()["status"] == "LOCKED"
            r_locked_add = client.post(
                f"/api/group-orders/share/{share_token}/items",
                json={"participant_name": "Priya", "dish_id": eligible_dishes[0].id, "quantity": 1},
            )
            assert r_locked_add.status_code == 409

            # Host refreshes preview and places the combined order.
            r_cart_final = client.get("/api/cart", headers=host_h).json()
            r_prev2 = client.post(
                "/api/checkout/preview",
                headers=host_h,
                json={"expected_cart_version": r_cart_final["cart_version"]},
            )
            assert r_prev2.status_code == 200
            p2 = r_prev2.json()
            assert len(p2["items"]) == 2
            r_place = client.post(
                "/api/orders",
                headers=host_h,
                json={"confirmation_id": p2["confirmation_id"], "idempotency_key": "go-final-1"},
            )
            assert r_place.status_code == 201
            assert r_place.json()["status"] == "PLACED"
    finally:
        if uid is not None:
            _cleanup(seeded_engine_go, uid)
