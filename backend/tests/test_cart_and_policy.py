"""Stage 3.1 tests: cart CRUD, central domain policies, atomicity, and idempotency."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, and_, delete, exists, select
from sqlalchemy.orm import Session

from app.auth.security import decode_access_token
from app.clock import FakeClock
from app.config import Settings
from app.db.models import (
    Address,
    AuditEvent,
    Cart,
    CheckoutConfirmation,
    Dish,
    DishAllergen,
    IdempotencyRecord,
    Restaurant,
    User,
)
from app.main import create_app


@pytest.fixture(scope="module")
def seeded_engine_m31(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture()
def cart_env(
    seeded_engine_m31: Engine, test_settings: Settings
) -> Iterator[tuple[TestClient, FakeClock, Settings, Engine]]:
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))  # 12:00 IST
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-3-1-key-at-least-32-bytes-long",
        jwt_issuer="twiggy-genie-test",
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock)
    with TestClient(app) as tc:
        yield tc, clock, cfg, seeded_engine_m31


def _cleanup(engine: Engine, *user_ids: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        for uid in user_ids:
            s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == uid))
            s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
            s.execute(delete(Cart).where(Cart.user_id == uid))
            s.execute(delete(AuditEvent).where(AuditEvent.user_id == uid))
            s.execute(delete(User).where(User.id == uid))


def _eval_user(
    client: TestClient,
    cfg: Settings,
    clock: FakeClock,
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int | None = None,
) -> tuple[str, uuid.UUID]:
    r = client.post(
        "/api/eval/token",
        json={"diet": diet, "allergens": allergens or [], "city": city, "budget": budget},
    )
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    return token, decode_access_token(token, settings=cfg, clock=clock).user_id


def _pick_dishes(engine: Engine) -> dict[str, Dish]:
    with Session(engine) as s:
        veg_r001 = s.execute(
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
            .limit(2)
        ).scalars().all()
        nonveg_r001 = s.execute(
            select(Dish)
            .where(Dish.restaurant_id == "R001", Dish.veg_type == "nonveg")
            .order_by(Dish.id.asc())
            .limit(1)
        ).scalar_one()
        non_jain_veg_r001 = s.execute(
            select(Dish)
            .where(
                Dish.restaurant_id == "R001",
                Dish.veg_type == "veg",
                Dish.jain_friendly.is_(False),
            )
            .order_by(Dish.id.asc())
            .limit(1)
        ).scalar_one()
        peanut_r001 = s.execute(
            select(Dish)
            .join(DishAllergen, DishAllergen.dish_id == Dish.id)
            .where(
                Dish.restaurant_id == "R001",
                Dish.veg_type == "veg",
                DishAllergen.allergen == "peanut",
            )
            .order_by(Dish.id.asc())
            .limit(1)
        ).scalar_one()
        nonveg_with_egg = s.execute(
            select(Dish)
            .join(DishAllergen, DishAllergen.dish_id == Dish.id)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .where(
                Restaurant.is_open.is_(True),
                Dish.veg_type == "nonveg",
                DishAllergen.allergen == "egg",
            )
            .order_by(Dish.id.asc())
            .limit(1)
        ).scalar_one()
        closed_r013 = s.execute(
            select(Dish)
            .where(Dish.restaurant_id == "R013", Dish.veg_type == "veg")
            .order_by(Dish.id.asc())
            .limit(1)
        ).scalar_one()
        other_open_veg = s.execute(
            select(Dish)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .where(
                Restaurant.city == "Bengaluru",
                Restaurant.is_open.is_(True),
                Restaurant.id != "R001",
                Dish.veg_type == "veg",
                ~exists(
                    select(1).where(
                        and_(DishAllergen.dish_id == Dish.id, DishAllergen.allergen == "peanut")
                    )
                ),
            )
            .order_by(Dish.id.asc())
            .limit(1)
        ).scalar_one()
        overnight_veg = s.execute(
            select(Dish)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .where(
                Restaurant.is_open.is_(True),
                Restaurant.open_hours == "18:00-02:00",
                Dish.veg_type == "veg",
            )
            .order_by(Dish.id.asc())
            .limit(1)
        ).scalar_one()
        return {
            "veg1": veg_r001[0],
            "veg2": veg_r001[1],
            "nonveg": nonveg_r001,
            "non_jain_veg": non_jain_veg_r001,
            "peanut": peanut_r001,
            "nonveg_egg": nonveg_with_egg,
            "closed_r013": closed_r013,
            "other_open_veg": other_open_veg,
            "overnight_veg": overnight_veg,
        }


def test_cart_crud_lifecycle_and_versioning(
    cart_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = cart_env
    dishes = _pick_dishes(engine)
    tok, uid = _eval_user(client, cfg, clock, diet="veg", allergens=["peanut"])
    headers = {"Authorization": f"Bearer {tok}"}
    try:
        empty = client.get("/api/cart", headers=headers).json()
        assert empty["items"] == []
        assert empty["cart_version"] == 1

        # Add item 1
        a1 = client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": dishes["veg1"].id, "quantity": 1},
        )
        assert a1.status_code == 200, a1.text
        c1 = a1.json()
        assert c1["cart_version"] == 2
        assert c1["restaurant"]["id"] == "R001"
        assert c1["items"][0]["quantity"] == 1
        assert c1["pricing"]["total_inr"] == dishes["veg1"].price_paise / 100.0
        assert c1["pricing"]["delivery_fee_inr"] == 0.0

        # Add item 2 -> prep_minutes is max() of both
        a2 = client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": dishes["veg2"].id, "quantity": 1, "expected_cart_version": 2},
        ).json()
        assert a2["cart_version"] == 3
        expected_prep = max(dishes["veg1"].prep_minutes, dishes["veg2"].prep_minutes)
        assert a2["eta"]["prep_minutes"] == expected_prep

        # Stale version conflict
        stale = client.patch(
            f"/api/cart/items/{dishes['veg1'].id}",
            headers=headers,
            json={"quantity": 2, "expected_cart_version": 2},
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "CART_VERSION_CONFLICT"
        assert stale.json()["error"]["retryable"] is True

        # Update absolute quantity
        upd = client.patch(
            f"/api/cart/items/{dishes['veg1'].id}",
            headers=headers,
            json={"quantity": 2, "expected_cart_version": 3},
        ).json()
        assert upd["cart_version"] == 4
        qty_map = {i["dish_id"]: i["quantity"] for i in upd["items"]}
        assert qty_map[dishes["veg1"].id] == 2

        # Remove item 2
        rem = client.delete(
            f"/api/cart/items/{dishes['veg2'].id}",
            headers=headers,
            params={"expected_cart_version": 4},
        ).json()
        assert rem["cart_version"] == 5
        assert len(rem["items"]) == 1

        # Clear cart
        clr = client.post("/api/cart/clear", headers=headers, json={}).json()
        assert clr["cart_version"] == 6
        assert clr["items"] == []
        assert clr["restaurant"] is None
    finally:
        _cleanup(engine, uid)


def test_hard_policy_rejections_leave_cart_unchanged(
    cart_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = cart_env
    dishes = _pick_dishes(engine)
    tok_veg, uid_veg = _eval_user(client, cfg, clock, diet="veg", allergens=["peanut"])
    tok_jain, uid_jain = _eval_user(client, cfg, clock, diet="jain")
    tok_nv_egg, uid_nv_egg = _eval_user(client, cfg, clock, diet="nonveg", allergens=["egg"])
    tok_unsup, uid_unsup = _eval_user(client, cfg, clock, diet="veg", allergens=["sesame"])
    try:
        hv = {"Authorization": f"Bearer {tok_veg}"}
        # Seed valid item first
        base = client.post(
            "/api/cart/items",
            headers=hv,
            json={"dish_id": dishes["veg1"].id, "quantity": 1},
        ).json()
        v_before = base["cart_version"]

        # DIET_CONFLICT (veg -> nonveg)
        r_diet = client.post(
            "/api/cart/items", headers=hv, json={"dish_id": dishes["nonveg"].id, "quantity": 1}
        )
        assert r_diet.status_code == 409 and r_diet.json()["error"]["code"] == "DIET_CONFLICT"

        # ALLERGEN_CONFLICT (peanut)
        r_alg = client.post(
            "/api/cart/items", headers=hv, json={"dish_id": dishes["peanut"].id, "quantity": 1}
        )
        assert r_alg.status_code == 409 and r_alg.json()["error"]["code"] == "ALLERGEN_CONFLICT"

        # RESTAURANT_CLOSED (R013)
        r_cls = client.post(
            "/api/cart/items",
            headers=hv,
            json={"dish_id": dishes["closed_r013"].id, "quantity": 1, "replace_cart": True},
        )
        assert r_cls.status_code == 409 and r_cls.json()["error"]["code"] == "RESTAURANT_CLOSED"

        # Invalid quantities (0, -1, 51)
        for bad_q in (0, -1, 51):
            rq = client.post(
                "/api/cart/items",
                headers=hv,
                json={"dish_id": dishes["veg1"].id, "quantity": bad_q},
            )
            assert rq.status_code == 422 and rq.json()["error"]["code"] == "VALIDATION_ERROR"

        # ETA_EXCEEDED
        r_eta = client.post(
            "/api/cart/items",
            headers=hv,
            json={"dish_id": dishes["veg1"].id, "quantity": 1, "max_eta_minutes": 1},
        )
        assert r_eta.status_code == 409 and r_eta.json()["error"]["code"] == "ETA_EXCEEDED"

        # RESTAURANT_MISMATCH without replace_cart=True
        r_mm = client.post(
            "/api/cart/items",
            headers=hv,
            json={"dish_id": dishes["other_open_veg"].id, "quantity": 1},
        )
        assert r_mm.status_code == 409 and r_mm.json()["error"]["code"] == "RESTAURANT_MISMATCH"

        # Atomic replace_cart_item failure leaves old item and version intact.
        r_rep = client.post(
            "/api/cart/items/replace",
            headers=hv,
            json={"old_dish_id": dishes["veg1"].id, "new_dish_id": dishes["peanut"].id},
        )
        assert r_rep.status_code == 409 and r_rep.json()["error"]["code"] == "ALLERGEN_CONFLICT"

        after = client.get("/api/cart", headers=hv).json()
        assert after["cart_version"] == v_before
        assert len(after["items"]) == 1
        assert after["items"][0]["dish_id"] == dishes["veg1"].id

        # Explicit replace_cart=True switches restaurant atomically.
        switched = client.post(
            "/api/cart/items",
            headers=hv,
            json={
                "dish_id": dishes["other_open_veg"].id,
                "quantity": 1,
                "replace_cart": True,
            },
        ).json()
        assert switched["restaurant"]["id"] == dishes["other_open_veg"].restaurant_id
        assert len(switched["items"]) == 1

        # Jain user rejects non-jain veg dish
        rj = client.post(
            "/api/cart/items",
            headers={"Authorization": f"Bearer {tok_jain}"},
            json={"dish_id": dishes["non_jain_veg"].id, "quantity": 1},
        )
        assert rj.status_code == 409 and rj.json()["error"]["code"] == "DIET_CONFLICT"

        # Nonveg user with egg allergen rejects nonveg dish tagged 'egg'
        rne = client.post(
            "/api/cart/items",
            headers={"Authorization": f"Bearer {tok_nv_egg}"},
            json={"dish_id": dishes["nonveg_egg"].id, "quantity": 1},
        )
        assert rne.status_code == 409 and rne.json()["error"]["code"] == "ALLERGEN_CONFLICT"

        # Unsupported allergen ('sesame') blocked conservatively
        ru = client.post(
            "/api/cart/items",
            headers={"Authorization": f"Bearer {tok_unsup}"},
            json={"dish_id": dishes["veg1"].id, "quantity": 1},
        )
        assert (
            ru.status_code == 409
            and ru.json()["error"]["code"] == "UNKNOWN_ALLERGEN_POLICY_BLOCK"
        )
    finally:
        _cleanup(engine, uid_veg, uid_jain, uid_nv_egg, uid_unsup)


def test_budget_tiers_high_value_flag_and_schedule_mode(
    seeded_engine_m31: Engine, test_settings: Settings
) -> None:
    dishes = _pick_dishes(seeded_engine_m31)
    # 12:00 IST (06:30 UTC) -> outside 18:00-02:00 overnight window
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-3-1-sched-key-at-least-32-bytes",
        jwt_issuer="twiggy-genie-test",
        availability_mode="schedule",
    )
    app = create_app(settings=cfg, clock=clock)
    with TestClient(app) as client:
        tok, uid = _eval_user(client, cfg, clock, diet="veg", budget=400)
        headers = {"Authorization": f"Bearer {tok}"}
        try:
            # Overnight restaurant closed at 12:00 IST in schedule mode.
            closed = client.post(
                "/api/cart/items",
                headers=headers,
                json={"dish_id": dishes["overnight_veg"].id, "quantity": 1},
            )
            assert closed.status_code == 409
            assert closed.json()["error"]["code"] == "RESTAURANT_CLOSED"

            # Soft profile budget (400) blocks total > 400 without override...
            qty_over_2000 = 10  # veg1 is >= 286 in R001 or find safe qty > 2000
            while dishes["veg1"].price_paise * qty_over_2000 <= 200_000:
                qty_over_2000 += 1

            soft_blk = client.post(
                "/api/cart/items",
                headers=headers,
                json={"dish_id": dishes["veg1"].id, "quantity": qty_over_2000},
            )
            assert soft_blk.status_code == 409
            assert soft_blk.json()["error"]["code"] == "BUDGET_EXCEEDED"
            assert soft_blk.json()["error"]["details"]["limit_type"] == "profile_default_budget"
            assert soft_blk.json()["error"]["details"]["override_possible"] is True

            # ...and explicit hard limit blocks EVEN WITH budget_override_authorized=True.
            hard_blk = client.post(
                "/api/cart/items",
                headers=headers,
                json={
                    "dish_id": dishes["veg1"].id,
                    "quantity": qty_over_2000,
                    "max_total_inr": 500,
                    "budget_override_authorized": True,
                },
            )
            assert hard_blk.status_code == 409
            assert hard_blk.json()["error"]["details"]["limit_type"] == "explicit_hard_limit"
            assert hard_blk.json()["error"]["details"]["override_possible"] is False

            # Explicit soft-budget override succeeds, flags >INR 2,000, never mutates profile.
            ok = client.post(
                "/api/cart/items",
                headers=headers,
                json={
                    "dish_id": dishes["veg1"].id,
                    "quantity": qty_over_2000,
                    "budget_override_authorized": True,
                },
            )
            assert ok.status_code == 200, ok.text
            assert ok.json()["constraints"]["requires_high_value_approval"] is True
            assert ok.json()["constraints"]["budget_override_authorized"] is True
            assert client.get("/api/profile", headers=headers).json()["default_budget_inr"] == 400
        finally:
            _cleanup(seeded_engine_m31, uid)


def test_idempotency_confirmation_invalidation_profile_revalidation_and_isolation(
    cart_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = cart_env
    dishes = _pick_dishes(engine)
    # Create web user A (so we can PATCH /api/profile) and eval user B
    sa = client.post(
        "/api/auth/signup",
        json={
            "email": f"m31-{uuid.uuid4().hex[:8]}@example.com",
            "password": "StrongPassword!9",
            "diet": "veg",
            "allergens": [],
            "city": "Bengaluru",
        },
    ).json()
    tok_a = sa["token"]
    uid_a = uuid.UUID(sa["user_id"])
    ha = {"Authorization": f"Bearer {tok_a}"}
    tok_b, uid_b = _eval_user(client, cfg, clock, diet="veg")
    hb = {"Authorization": f"Bearer {tok_b}"}
    try:
        # Idempotent add_to_cart retry does not double quantity.
        r1 = client.post(
            "/api/cart/items",
            headers=ha,
            json={"dish_id": dishes["peanut"].id, "quantity": 1, "idempotency_key": "k-add-1"},
        )
        r2 = client.post(
            "/api/cart/items",
            headers=ha,
            json={"dish_id": dishes["peanut"].id, "quantity": 1, "idempotency_key": "k-add-1"},
        )
        assert r1.status_code == 200 and r2.status_code == 200
        assert r2.json()["items"][0]["quantity"] == 1
        assert r2.json()["cart_version"] == r1.json()["cart_version"]

        # Same key with different payload -> IDEMPOTENCY_CONFLICT
        r_bad = client.post(
            "/api/cart/items",
            headers=ha,
            json={"dish_id": dishes["peanut"].id, "quantity": 2, "idempotency_key": "k-add-1"},
        )
        assert r_bad.status_code == 409
        assert r_bad.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

        # Seed active confirmation on User A's cart and verify cart edit invalidates it.
        with Session(engine) as s, s.begin():
            addr_a = s.execute(select(Address).where(Address.user_id == uid_a)).scalar_one()
            cart_a = s.execute(
                select(Cart).where(Cart.user_id == uid_a, Cart.status == "ACTIVE")
            ).scalar_one()
            conf = CheckoutConfirmation(
                confirmation_token_hash=uuid.uuid4().hex,
                user_id=uid_a,
                cart_id=cart_a.id,
                cart_version=cart_a.version,
                cart_hash="hash-v1",
                profile_version=1,
                restaurant_id="R001",
                address_id=addr_a.id,
                subtotal_paise=dishes["peanut"].price_paise,
                delivery_fee_paise=0,
                tax_paise=0,
                total_paise=dishes["peanut"].price_paise,
                eta_minutes=20,
                status="PREVIEWED",
                expires_at=clock.now() + timedelta(seconds=300),
            )
            s.add(conf)
            s.flush()
            conf_id = conf.id

        # Update qty -> invalidates confirmation.
        client.patch(
            f"/api/cart/items/{dishes['peanut'].id}",
            headers=ha,
            json={"quantity": 2},
        )
        with Session(engine) as s:
            assert s.get(CheckoutConfirmation, conf_id).status == "INVALIDATED"  # type: ignore[union-attr]

        # Profile tightens to exclude peanut -> subsequent cart mutation fails closed!
        client.patch("/api/profile", headers=ha, json={"allergens": ["peanut"]})
        blocked_mut = client.patch(
            f"/api/cart/items/{dishes['peanut'].id}",
            headers=ha,
            json={"quantity": 1},
        )
        assert blocked_mut.status_code == 409
        assert blocked_mut.json()["error"]["code"] == "ALLERGEN_CONFLICT"

        # Cross-user isolation: User B's cart is empty and unaffected by User A.
        cart_b = client.get("/api/cart", headers=hb).json()
        assert cart_b["items"] == []
    finally:
        _cleanup(engine, uid_a, uid_b)
