"""M8 tests: durable order event SSE streaming, reconnect cursor, isolation, restart safety."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, and_, delete, exists, select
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
    IdempotencyRecord,
    Order,
    User,
)
from app.main import create_app


@pytest.fixture(scope="module")
def seeded_engine_m8_sse(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


def _cleanup(engine: Engine, *user_ids: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        for uid in user_ids:
            s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == uid))
            s.execute(delete(Order).where(Order.user_id == uid))
            s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
            s.execute(delete(Cart).where(Cart.user_id == uid))
            s.execute(delete(AuditEvent).where(AuditEvent.user_id == uid))
            s.execute(delete(User).where(User.id == uid))


def _parse_sse(raw: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in raw.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        frame_id: int | None = None
        event = "message"
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith(":"):
                continue
            if line.startswith("id:"):
                raw_id = line[3:].strip()
                if raw_id.isdigit():
                    frame_id = int(raw_id)
            elif line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            frames.append(
                {
                    "id": frame_id,
                    "event": event,
                    "data": json.loads("\n".join(data_lines)),
                }
            )
    return frames


def _make_settings(test_settings: Settings) -> Settings:
    return Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-m8-sse-key-at-least-32-bytes",
        jwt_issuer="twiggy-genie-test",
        jwt_eval_ttl_seconds=86400,
        availability_mode="challenge",
    )


def _place_order(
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


@pytest.fixture()
def sse_env(
    seeded_engine_m8_sse: Engine, test_settings: Settings
) -> Iterator[tuple[FakeClock, Settings, Engine]]:
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = _make_settings(test_settings)
    yield clock, cfg, seeded_engine_m8_sse


def test_order_sse_fresh_snapshot_resume_stale_and_terminal(
    sse_env: tuple[FakeClock, Settings, Engine],
) -> None:
    clock, cfg, engine = sse_env
    app = create_app(settings=cfg, clock=clock)
    with TestClient(app) as client:
        tok, uid, order_id = _place_order(client, cfg, clock, engine)
        headers = {"Authorization": f"Bearer {tok}"}
        try:
            # 1. Fresh connect emits order_snapshot with id=1 (PLACED).
            r1 = client.get(f"/api/orders/{order_id}/events?once=true", headers=headers)
            assert r1.status_code == 200
            assert "text/event-stream" in r1.headers["content-type"]
            f1 = _parse_sse(r1.text)
            assert len(f1) == 1
            assert f1[0]["event"] == "order_snapshot"
            assert f1[0]["id"] == 1
            assert f1[0]["data"]["status"] == "PLACED"

            # 2. Advance past ACCEPTED (30s) and PREPARING (90s); resume with Last-Event-ID: 1.
            clock.advance(seconds=95)
            r2 = client.get(
                f"/api/orders/{order_id}/events?once=true",
                headers={**headers, "Last-Event-ID": "1"},
            )
            assert r2.status_code == 200
            f2 = _parse_sse(r2.text)
            assert [f["event"] for f in f2] == ["order_event", "order_event"]
            assert [f["id"] for f in f2] == [2, 3]
            assert [f["data"]["to_status"] for f in f2] == ["ACCEPTED", "PREPARING"]

            # 3. Stale/out-of-range Last-Event-ID triggers order_snapshot re-sync.
            r3 = client.get(
                f"/api/orders/{order_id}/events?once=true",
                headers={**headers, "Last-Event-ID": "999"},
            )
            f3 = _parse_sse(r3.text)
            assert len(f3) == 1
            assert f3[0]["event"] == "order_snapshot"
            assert f3[0]["id"] == 3
            assert f3[0]["data"]["status"] == "PREPARING"

            # 4. Advance past delivery; resume emits remaining events + terminal event.
            clock.advance(seconds=3600)
            r4 = client.get(
                f"/api/orders/{order_id}/events",
                headers={**headers, "Last-Event-ID": "3"},
            )
            f4 = _parse_sse(r4.text)
            assert [f["event"] for f in f4] == ["order_event", "order_event", "terminal"]
            assert [f["data"]["to_status"] for f in f4[:2]] == ["OUT_FOR_DELIVERY", "DELIVERED"]
            assert f4[2]["data"]["status"] == "DELIVERED"
            assert f4[2]["data"]["final_sequence"] == 5
        finally:
            _cleanup(engine, uid)


def test_order_sse_cancelled_terminal_and_cross_user_isolation(
    sse_env: tuple[FakeClock, Settings, Engine],
) -> None:
    clock, cfg, engine = sse_env
    app = create_app(settings=cfg, clock=clock)
    with TestClient(app) as client:
        tok_a, uid_a, order_id = _place_order(client, cfg, clock, engine)
        r_b = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
        )
        tok_b = r_b.json()["token"]
        uid_b = decode_access_token(tok_b, settings=cfg, clock=clock).user_id
        try:
            # Cross-user access fails synchronously with HTTP 404 JSON (no SSE stream).
            denied = client.get(
                f"/api/orders/{order_id}/events?once=true",
                headers={"Authorization": f"Bearer {tok_b}"},
            )
            assert denied.status_code == 404
            assert denied.json()["error"]["code"] == "NOT_FOUND"

            # Cancel order A and confirm SSE emits CANCELLED event + terminal event.
            cancelled = client.post(
                f"/api/orders/{order_id}/cancel",
                headers={"Authorization": f"Bearer {tok_a}"},
                json={"reason": "Changed mind"},
            )
            assert cancelled.status_code == 200
            r_sse = client.get(
                f"/api/orders/{order_id}/events",
                headers={"Authorization": f"Bearer {tok_a}", "Last-Event-ID": "1"},
            )
            assert r_sse.status_code == 200
            frames = _parse_sse(r_sse.text)
            assert [f["event"] for f in frames] == ["order_event", "terminal"]
            assert frames[0]["data"]["to_status"] == "CANCELLED"
            assert frames[1]["data"]["status"] == "CANCELLED"
        finally:
            _cleanup(engine, uid_a, uid_b)


def test_order_sse_multi_instance_restart_safety(
    sse_env: tuple[FakeClock, Settings, Engine],
) -> None:
    """Resume seamlessly across two independent FastAPI app instances sharing Postgres."""
    clock, cfg, engine = sse_env
    app_a = create_app(settings=cfg, clock=clock)
    app_b = create_app(settings=cfg, clock=clock)
    uid: uuid.UUID | None = None
    try:
        with TestClient(app_a) as client_a:
            tok, uid, order_id = _place_order(client_a, cfg, clock, engine)
            headers = {"Authorization": f"Bearer {tok}"}
            r_a = client_a.get(f"/api/orders/{order_id}/events?once=true", headers=headers)
            frames_a = _parse_sse(r_a.text)
            assert frames_a[0]["event"] == "order_snapshot"
            assert frames_a[0]["id"] == 1

        clock.advance(seconds=3600)

        with TestClient(app_b) as client_b:
            r_b = client_b.get(
                f"/api/orders/{order_id}/events",
                headers={**headers, "Last-Event-ID": "1"},
            )
            assert r_b.status_code == 200
            frames_b = _parse_sse(r_b.text)
            assert [f["event"] for f in frames_b] == [
                "order_event",
                "order_event",
                "order_event",
                "order_event",
                "terminal",
            ]
            assert [f["id"] for f in frames_b[:4]] == [2, 3, 4, 5]
            assert frames_b[4]["data"]["status"] == "DELIVERED"
    finally:
        if uid is not None:
            _cleanup(engine, uid)
