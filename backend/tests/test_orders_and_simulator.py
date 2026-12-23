"""Stage 3.3 tests: order lifecycle simulator, tracking, cancellation, and races."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, and_, delete, exists, select
from sqlalchemy.orm import Session

from app.auth.security import decode_access_token
from app.clock import FakeClock
from app.commerce.order_service import cancel_order, track_order
from app.config import Settings
from app.db.models import (
    AuditEvent,
    Cart,
    CheckoutConfirmation,
    Dish,
    DishAllergen,
    IdempotencyRecord,
    Order,
    OrderEvent,
    User,
)
from app.errors import AppError
from app.main import create_app


@pytest.fixture(scope="module")
def seeded_engine_m33(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture()
def order_env(
    seeded_engine_m33: Engine, test_settings: Settings
) -> Iterator[tuple[TestClient, FakeClock, Settings, Engine]]:
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-3-3-key-at-least-32-bytes-long",
        jwt_issuer="twiggy-genie-test",
        jwt_eval_ttl_seconds=86400,
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock)
    with TestClient(app) as tc:
        yield tc, clock, cfg, seeded_engine_m33


def _cleanup(engine: Engine, *user_ids: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        for uid in user_ids:
            s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == uid))
            s.execute(delete(Order).where(Order.user_id == uid))
            s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
            s.execute(delete(Cart).where(Cart.user_id == uid))
            s.execute(delete(AuditEvent).where(AuditEvent.user_id == uid))
            s.execute(delete(User).where(User.id == uid))


def _place_test_order(
    client: TestClient,
    cfg: Settings,
    clock: FakeClock,
    engine: Engine,
) -> tuple[str, uuid.UUID, str]:
    r = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"},
    )
    assert r.status_code == 200
    tok = r.json()["token"]
    uid = decode_access_token(tok, settings=cfg, clock=clock).user_id
    headers = {"Authorization": f"Bearer {tok}"}

    with Session(engine) as s:
        dish = s.execute(
            select(Dish)
            .where(
                Dish.restaurant_id == "R001",
                Dish.veg_type == "veg",
                ~exists(
                    select(1).where(
                        and_(DishAllergen.dish_id == Dish.id, DishAllergen.allergen == "peanut")
                    )
                ),
            )
            .order_by(Dish.price_paise.asc(), Dish.id.asc())
            .limit(1)
        ).scalar_one()

    client.post("/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": 1})
    conf_id = client.post("/api/checkout/preview", headers=headers, json={}).json()[
        "confirmation_id"
    ]
    placed = client.post("/api/orders", headers=headers, json={"confirmation_id": conf_id})
    assert placed.status_code == 201, placed.text
    return tok, uid, placed.json()["order_id"]


def test_step_by_step_lifecycle_and_cancel_cutoff(
    order_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = order_env
    tok, uid, order_id = _place_test_order(client, cfg, clock, engine)
    headers = {"Authorization": f"Bearer {tok}"}
    try:
        t0 = client.get(f"/api/orders/{order_id}", headers=headers).json()
        assert t0["status"] == "PLACED" and t0["cancellable"] is True
        assert [e["sequence"] for e in t0["events"]] == [1]

        # +30s -> ACCEPTED (still cancellable)
        clock.advance(30)
        t1 = client.get(f"/api/orders/{order_id}", headers=headers).json()
        assert t1["status"] == "ACCEPTED" and t1["cancellable"] is True
        assert [e["to_status"] for e in t1["events"]] == ["PLACED", "ACCEPTED"]

        # +60s (total +90s) -> PREPARING (cancellation closed)
        clock.advance(60)
        c_blk = client.post(f"/api/orders/{order_id}/cancel", headers=headers, json={})
        assert c_blk.status_code == 409
        assert c_blk.json()["error"]["code"] == "ORDER_NOT_CANCELLABLE"
        assert c_blk.json()["error"]["details"]["current_status"] == "PREPARING"

        # Jump forward past delivery -> OUT_FOR_DELIVERY & DELIVERED reconciled in sequence.
        clock.advance(3600)
        tf = client.get(f"/api/orders/{order_id}", headers=headers).json()
        assert tf["status"] == "DELIVERED" and tf["cancellable"] is False
        assert [e["to_status"] for e in tf["events"]] == [
            "PLACED",
            "ACCEPTED",
            "PREPARING",
            "OUT_FOR_DELIVERY",
            "DELIVERED",
        ]
        assert [e["sequence"] for e in tf["events"]] == [1, 2, 3, 4, 5]

        # Audit events recorded for every transition.
        with Session(engine) as s:
            trans_count = len(
                s.execute(
                    select(AuditEvent).where(
                        AuditEvent.entity_id == order_id,
                        AuditEvent.event_type == "ORDER_STATUS_TRANSITION",
                    )
                )
                .scalars()
                .all()
            )
            assert trans_count == 4
    finally:
        _cleanup(engine, uid)


def test_restart_safe_single_jump_reconciliation(
    order_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = order_env
    tok, uid, order_id = _place_test_order(client, cfg, clock, engine)
    headers = {"Authorization": f"Bearer {tok}"}
    try:
        clock.advance(7200)
        detail = client.get(f"/api/orders/{order_id}", headers=headers).json()
        assert detail["status"] == "DELIVERED"
        assert [e["sequence"] for e in detail["events"]] == [1, 2, 3, 4, 5]
        # Repeat tracking emits no extra events.
        again = client.get(f"/api/orders/{order_id}", headers=headers).json()
        assert len(again["events"]) == 5
    finally:
        _cleanup(engine, uid)


def test_cancel_idempotency_and_terminal_protection(
    order_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = order_env
    tok_a, uid_a, order_a = _place_test_order(client, cfg, clock, engine)
    tok_b, uid_b, order_b = _place_test_order(client, cfg, clock, engine)
    ha = {"Authorization": f"Bearer {tok_a}"}
    hb = {"Authorization": f"Bearer {tok_b}"}
    try:
        # Cancel in PLACED
        c1 = client.post(
            f"/api/orders/{order_a}/cancel", headers=ha, json={"reason": "Changed mind"}
        )
        assert c1.status_code == 200
        assert c1.json()["status"] == "CANCELLED"
        assert c1.json()["cancellable"] is False
        assert len(c1.json()["events"]) == 2

        # Idempotent retry adds no extra event.
        c2 = client.post(f"/api/orders/{order_a}/cancel", headers=ha, json={})
        assert c2.status_code == 200
        assert c2.json()["status"] == "CANCELLED"
        assert len(c2.json()["events"]) == 2

        # Advancing clock never moves CANCELLED forward.
        clock.advance(3600)
        after = client.get(f"/api/orders/{order_a}", headers=ha).json()
        assert after["status"] == "CANCELLED"

        # Cross-user isolation: User B cannot track/cancel User A's order.
        assert client.get(f"/api/orders/{order_a}", headers=hb).status_code == 404
        assert client.post(f"/api/orders/{order_a}/cancel", headers=hb, json={}).status_code == 404

        listed_b = client.get("/api/orders", headers=hb).json()
        assert [o["order_id"] for o in listed_b["orders"]] == [order_b]
    finally:
        _cleanup(engine, uid_a, uid_b)


def test_cancel_in_accepted_succeeds(
    order_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = order_env
    tok, uid, order_id = _place_test_order(client, cfg, clock, engine)
    headers = {"Authorization": f"Bearer {tok}"}
    try:
        clock.advance(45)
        res = client.post(f"/api/orders/{order_id}/cancel", headers=headers, json={})
        assert res.status_code == 200
        assert res.json()["status"] == "CANCELLED"
        assert [e["to_status"] for e in res.json()["events"]] == [
            "PLACED",
            "ACCEPTED",
            "CANCELLED",
        ]
    finally:
        _cleanup(engine, uid)


def test_concurrent_cancel_and_prepare_race_safety(
    order_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = order_env
    _tok1, uid1, oid1 = _place_test_order(client, cfg, clock, engine)
    _tok2, uid2, oid2 = _place_test_order(client, cfg, clock, engine)
    try:
        # 5 concurrent cancels on PLACED order -> all CANCELLED, strictly 1 CANCELLED event.
        def _do_cancel(oid: str, uid: uuid.UUID, clk: FakeClock) -> str:
            with Session(engine) as s:
                try:
                    out = cancel_order(s, user_id=uid, clock=clk, order_id=oid)
                    return f"OK:{out['status']}"
                except AppError as exc:
                    return f"ERR:{exc.code}"

        with ThreadPoolExecutor(max_workers=5) as pool:
            res1 = list(pool.map(lambda _: _do_cancel(oid1, uid1, clock), range(5)))
        assert all(r == "OK:CANCELLED" for r in res1), res1
        with Session(engine) as s:
            evs1 = (
                s.execute(
                    select(OrderEvent)
                    .where(OrderEvent.order_id == uuid.UUID(oid1))
                    .order_by(OrderEvent.sequence.asc())
                )
                .scalars()
                .all()
            )
            assert [e.to_status for e in evs1] == ["PLACED", "CANCELLED"]

        # Concurrent track + cancel at t=+90s -> PREPARING wins cleanly.
        clock.advance(90)

        def _do_track() -> str:
            with Session(engine) as s:
                return str(track_order(s, user_id=uid2, clock=clock, order_id=oid2)["status"])

        with ThreadPoolExecutor(max_workers=4) as pool:
            f_tracks = [pool.submit(_do_track) for _ in range(2)]
            f_cancels = [pool.submit(_do_cancel, oid2, uid2, clock) for _ in range(2)]
            track_res = [f.result() for f in f_tracks]
            cancel_res = [f.result() for f in f_cancels]

        assert all(r == "PREPARING" for r in track_res), track_res
        assert all(r == "ERR:ORDER_NOT_CANCELLABLE" for r in cancel_res), cancel_res
        with Session(engine) as s:
            evs2 = (
                s.execute(
                    select(OrderEvent)
                    .where(OrderEvent.order_id == uuid.UUID(oid2))
                    .order_by(OrderEvent.sequence.asc())
                )
                .scalars()
                .all()
            )
            assert [e.to_status for e in evs2] == ["PLACED", "ACCEPTED", "PREPARING"]
            assert [e.sequence for e in evs2] == [1, 2, 3]
    finally:
        _cleanup(engine, uid1, uid2)
