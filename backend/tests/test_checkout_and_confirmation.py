"""Stage 3.2 tests: checkout confirmation, >INR 2,000 approval, expiry, and races."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, and_, delete, exists, func, select
from sqlalchemy.orm import Session

from app.auth.security import decode_access_token
from app.clock import FakeClock
from app.commerce.checkout_service import place_order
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
    Restaurant,
    User,
)
from app.errors import AppError
from app.main import create_app


@pytest.fixture(scope="module")
def seeded_engine_m32(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture()
def checkout_env(
    seeded_engine_m32: Engine, test_settings: Settings
) -> Iterator[tuple[TestClient, FakeClock, Settings, Engine]]:
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-3-2-key-at-least-32-bytes-long",
        jwt_issuer="twiggy-genie-test",
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock)
    with TestClient(app) as tc:
        yield tc, clock, cfg, seeded_engine_m32


def _cleanup(engine: Engine, *user_ids: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        for uid in user_ids:
            s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == uid))
            s.execute(delete(Order).where(Order.user_id == uid))
            s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
            s.execute(delete(Cart).where(Cart.user_id == uid))
            s.execute(delete(AuditEvent).where(AuditEvent.user_id == uid))
            s.execute(delete(User).where(User.id == uid))


def _pick_safe_veg_dish(engine: Engine, restaurant_id: str = "R001") -> Dish:
    with Session(engine) as s:
        return s.execute(
            select(Dish)
            .where(
                Dish.restaurant_id == restaurant_id,
                Dish.veg_type == "veg",
                ~exists(
                    select(1).where(
                        and_(DishAllergen.dish_id == Dish.id, DishAllergen.allergen == "peanut")
                    )
                ),
            )
            .order_by(Dish.price_paise.desc(), Dish.id.asc())
            .limit(1)
        ).scalar_one()


def _eval_user(
    client: TestClient,
    cfg: Settings,
    clock: FakeClock,
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    budget: int | None = None,
) -> tuple[str, uuid.UUID]:
    r = client.post(
        "/api/eval/token",
        json={"diet": diet, "allergens": allergens or [], "city": "Bengaluru", "budget": budget},
    )
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    return token, decode_access_token(token, settings=cfg, clock=clock).user_id


def _count_orders(engine: Engine, user_id: uuid.UUID) -> int:
    with Session(engine) as s:
        return int(
            s.execute(
                select(func.count()).select_from(Order).where(Order.user_id == user_id)
            ).scalar_one()
        )


def test_normal_checkout_flow_and_idempotency_replay(
    checkout_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = checkout_env
    dish = _pick_safe_veg_dish(engine)
    tok, uid = _eval_user(client, cfg, clock, diet="veg", allergens=["peanut"])
    headers = {"Authorization": f"Bearer {tok}"}
    try:
        client.post("/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": 1})
        prev = client.post("/api/checkout/preview", headers=headers, json={})
        assert prev.status_code == 200, prev.text
        pb = prev.json()
        conf_id = pb["confirmation_id"]
        assert pb["status"] == "PREVIEWED"
        assert pb["requires_high_value_approval"] is False
        assert pb["pricing"]["total_inr"] == dish.price_paise / 100.0

        # Raw confirmation token is NEVER stored in DB or audit_events.
        tok_hash = hashlib.sha256(conf_id.encode("utf-8")).hexdigest()
        with Session(engine) as s:
            conf_row = s.execute(
                select(CheckoutConfirmation).where(
                    CheckoutConfirmation.confirmation_token_hash == tok_hash
                )
            ).scalar_one()
            assert conf_row.status == "PREVIEWED"

        o1 = client.post(
            "/api/orders",
            headers=headers,
            json={"confirmation_id": conf_id, "idempotency_key": "place-1"},
        )
        assert o1.status_code == 201, o1.text
        ob1 = o1.json()
        assert ob1["status"] == "PLACED"
        assert ob1["pricing"]["total_inr"] == dish.price_paise / 100.0

        # Replaying same idempotency_key returns same order (no duplicate).
        o2 = client.post(
            "/api/orders",
            headers=headers,
            json={"confirmation_id": conf_id, "idempotency_key": "place-1"},
        )
        assert o2.status_code == 201
        assert o2.json()["order_id"] == ob1["order_id"]
        assert _count_orders(engine, uid) == 1

        # Reusing confirmation_id without matching idempotency_key -> CONFIRMATION_CONSUMED.
        reused = client.post("/api/orders", headers=headers, json={"confirmation_id": conf_id})
        assert reused.status_code == 409
        assert reused.json()["error"]["code"] == "CONFIRMATION_CONSUMED"

        # Cart was converted; next view_cart creates fresh empty ACTIVE cart v1.
        fresh = client.get("/api/cart", headers=headers).json()
        assert fresh["cart_version"] == 1
        assert fresh["items"] == []

        with Session(engine) as s:
            ev_count = s.execute(
                select(func.count())
                .select_from(OrderEvent)
                .where(OrderEvent.order_id == uuid.UUID(ob1["order_id"]))
            ).scalar_one()
            assert ev_count == 1
            for ae in s.execute(
                select(AuditEvent).where(AuditEvent.user_id == uid)
            ).scalars().all():
                assert conf_id not in str(ae.payload)
    finally:
        _cleanup(engine, uid)


def test_high_value_two_stage_approval_cannot_be_bypassed(
    checkout_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = checkout_env
    dish = _pick_safe_veg_dish(engine)
    qty = 1
    while dish.price_paise * qty <= 200_000:
        qty += 1
    tok, uid = _eval_user(client, cfg, clock, diet="veg", allergens=["peanut"])
    headers = {"Authorization": f"Bearer {tok}"}
    try:
        client.post("/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": qty})
        p1 = client.post("/api/checkout/preview", headers=headers, json={}).json()
        assert p1["requires_high_value_approval"] is True
        c1 = p1["confirmation_id"]
        total_inr = p1["pricing"]["total_inr"]

        # Direct placement blocked.
        blk1 = client.post("/api/orders", headers=headers, json={"confirmation_id": c1})
        assert blk1.status_code == 409
        assert blk1.json()["error"]["code"] == "HIGH_VALUE_APPROVAL_REQUIRED"

        # Calling preview_order a second time does NOT bypass second approval.
        p2 = client.post("/api/checkout/preview", headers=headers, json={}).json()
        c2 = p2["confirmation_id"]
        blk_old = client.post("/api/orders", headers=headers, json={"confirmation_id": c1})
        assert blk_old.status_code == 409
        assert blk_old.json()["error"]["code"] == "CONFIRMATION_INVALID"
        blk2 = client.post("/api/orders", headers=headers, json={"confirmation_id": c2})
        assert blk2.status_code == 409
        assert blk2.json()["error"]["code"] == "HIGH_VALUE_APPROVAL_REQUIRED"

        # Wrong acknowledged amount fails.
        bad_amt = client.post(
            "/api/checkout/approve-high-value",
            headers=headers,
            json={"confirmation_id": c2, "acknowledged_total_inr": total_inr - 1.0},
        )
        assert bad_amt.status_code == 409
        assert bad_amt.json()["error"]["code"] == "APPROVAL_AMOUNT_MISMATCH"

        # Exact acknowledged amount unlocks placement.
        appr = client.post(
            "/api/checkout/approve-high-value",
            headers=headers,
            json={"confirmation_id": c2, "acknowledged_total_inr": total_inr},
        )
        assert appr.status_code == 200
        assert appr.json()["status"] == "HIGH_VALUE_APPROVED"

        placed = client.post("/api/orders", headers=headers, json={"confirmation_id": c2})
        assert placed.status_code == 201, placed.text
        assert _count_orders(engine, uid) == 1
    finally:
        _cleanup(engine, uid)


def test_expiry_wrong_user_cart_edit_profile_edit_closed_and_price_change(
    checkout_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = checkout_env
    dish = _pick_safe_veg_dish(engine)
    sa = client.post(
        "/api/auth/signup",
        json={
            "email": f"m32-{uuid.uuid4().hex[:8]}@example.com",
            "password": "StrongPassword!9",
            "diet": "veg",
            "allergens": [],
            "city": "Bengaluru",
        },
    ).json()
    ha = {"Authorization": f"Bearer {sa['token']}"}
    uid_a = uuid.UUID(sa["user_id"])
    tok_b, uid_b = _eval_user(client, cfg, clock, diet="veg")
    hb = {"Authorization": f"Bearer {tok_b}"}

    orig_price = dish.price_paise
    try:
        # 1. Wrong user cannot use User A's confirmation_id.
        client.post("/api/cart/items", headers=ha, json={"dish_id": dish.id, "quantity": 1})
        c_wrong = client.post("/api/checkout/preview", headers=ha, json={}).json()[
            "confirmation_id"
        ]
        wrong_u = client.post("/api/orders", headers=hb, json={"confirmation_id": c_wrong})
        assert wrong_u.status_code == 409
        assert wrong_u.json()["error"]["code"] == "CONFIRMATION_INVALID"

        # 2. Expiry after 301s (FakeClock, zero sleep).
        clock.advance(301)
        exp_res = client.post("/api/orders", headers=ha, json={"confirmation_id": c_wrong})
        assert exp_res.status_code == 409
        assert exp_res.json()["error"]["code"] == "CONFIRMATION_EXPIRED"

        # 3. Cart mutation invalidates preview.
        c_cart = client.post("/api/checkout/preview", headers=ha, json={}).json()[
            "confirmation_id"
        ]
        client.patch(f"/api/cart/items/{dish.id}", headers=ha, json={"quantity": 2})
        stale_c = client.post("/api/orders", headers=ha, json={"confirmation_id": c_cart})
        assert stale_c.status_code == 409
        assert stale_c.json()["error"]["code"] == "CONFIRMATION_INVALID"

        # 4. Profile update invalidates preview.
        c_prof = client.post("/api/checkout/preview", headers=ha, json={}).json()[
            "confirmation_id"
        ]
        client.patch("/api/profile", headers=ha, json={"default_budget_inr": 1000})
        stale_p = client.post("/api/orders", headers=ha, json={"confirmation_id": c_prof})
        assert stale_p.status_code == 409
        assert stale_p.json()["error"]["code"] == "CONFIRMATION_INVALID"

        # 5. Restaurant closes after preview -> fails closed with RESTAURANT_CLOSED.
        c_cls = client.post("/api/checkout/preview", headers=ha, json={}).json()[
            "confirmation_id"
        ]
        with Session(engine) as s, s.begin():
            s.get(Restaurant, "R001").is_open = False  # type: ignore[union-attr]
        try:
            cls_res = client.post("/api/orders", headers=ha, json={"confirmation_id": c_cls})
            assert cls_res.status_code == 409
            assert cls_res.json()["error"]["code"] == "RESTAURANT_CLOSED"
        finally:
            with Session(engine) as s, s.begin():
                s.get(Restaurant, "R001").is_open = True  # type: ignore[union-attr]

        # 6. Dish price changes after preview -> cart_hash mismatch -> CONFIRMATION_INVALID.
        c_price = client.post("/api/checkout/preview", headers=ha, json={}).json()[
            "confirmation_id"
        ]
        with Session(engine) as s, s.begin():
            s.get(Dish, dish.id).price_paise = orig_price + 5000  # type: ignore[union-attr]
        try:
            price_res = client.post("/api/orders", headers=ha, json={"confirmation_id": c_price})
            assert price_res.status_code == 409
            assert price_res.json()["error"]["code"] == "CONFIRMATION_INVALID"
        finally:
            with Session(engine) as s, s.begin():
                s.get(Dish, dish.id).price_paise = orig_price  # type: ignore[union-attr]

        assert _count_orders(engine, uid_a) == 0
        assert _count_orders(engine, uid_b) == 0
    finally:
        _cleanup(engine, uid_a, uid_b)


def test_parallel_place_order_creates_strictly_one_order(
    checkout_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = checkout_env
    dish = _pick_safe_veg_dish(engine)
    tok, uid = _eval_user(client, cfg, clock, diet="veg", allergens=["peanut"])
    headers = {"Authorization": f"Bearer {tok}"}
    try:
        client.post("/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": 1})
        conf_id = client.post("/api/checkout/preview", headers=headers, json={}).json()[
            "confirmation_id"
        ]

        def _worker() -> str:
            with Session(engine) as s:
                try:
                    out = place_order(
                        s,
                        user_id=uid,
                        clock=clock,
                        availability_mode="challenge",
                        confirmation_id=conf_id,
                    )
                    return f"OK:{out['order_id']}"
                except AppError as exc:
                    return f"ERR:{exc.code}"

        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda _: _worker(), range(5)))

        successes = [r for r in results if r.startswith("OK:")]
        consumed = [r for r in results if r == "ERR:CONFIRMATION_CONSUMED"]
        assert len(successes) == 1, f"Expected 1 success, got {results}"
        assert len(consumed) == 4, f"Expected 4 CONFIRMATION_CONSUMED, got {results}"
        assert _count_orders(engine, uid) == 1
    finally:
        _cleanup(engine, uid)
