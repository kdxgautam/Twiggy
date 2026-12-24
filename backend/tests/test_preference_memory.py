"""M8 tests: preference memory derivation, soft ranking, clear, and usual-order safety."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, and_, delete, exists, select, update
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
    Restaurant,
    User,
)
from app.main import create_app


@pytest.fixture(scope="module")
def seeded_engine_m8_pref(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture()
def pref_env(
    seeded_engine_m8_pref: Engine, test_settings: Settings
) -> Iterator[tuple[TestClient, FakeClock, Settings, Engine]]:
    # 06:30 UTC == 12:00 IST
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-m8-pref-key-at-least-32-bytes",
        jwt_issuer="twiggy-genie-test",
        jwt_eval_ttl_seconds=86400,
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock)
    with TestClient(app) as tc:
        yield tc, clock, cfg, seeded_engine_m8_pref


def _cleanup(engine: Engine, *user_ids: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        for uid in user_ids:
            s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == uid))
            s.execute(delete(Order).where(Order.user_id == uid))
            s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
            s.execute(delete(Cart).where(Cart.user_id == uid))
            s.execute(delete(AuditEvent).where(AuditEvent.user_id == uid))
            s.execute(delete(User).where(User.id == uid))


def _place_dish_order(
    client: TestClient, headers: dict[str, str], dish_id: str, qty: int = 1
) -> str:
    add = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": dish_id, "quantity": qty, "replace_cart": True},
    )
    assert add.status_code == 200, add.text
    prev = client.post("/api/checkout/preview", headers=headers, json={})
    assert prev.status_code == 200, prev.text
    placed = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": prev.json()["confirmation_id"]},
    )
    assert placed.status_code == 201, placed.text
    return str(placed.json()["order_id"])


def test_preference_memory_derivation_no_pii_and_clear(
    pref_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = pref_env
    # Create web user (with email & address_line) to verify no PII leaks in preferences.
    signup = client.post(
        "/api/auth/signup",
        json={
            "email": f"pref-test-{uuid.uuid4().hex[:8]}@example.com",
            "password": "StrongPassword123!",
            "diet": "nonveg",
            "allergens": [],
            "city": "Bengaluru",
            "address_line": "42 Secret Lane",
        },
    )
    assert signup.status_code == 201, signup.text
    tok = signup.json()["token"]
    uid = decode_access_token(tok, settings=cfg, clock=clock).user_id
    headers = {"Authorization": f"Bearer {tok}"}

    try:
        with Session(engine) as s:
            open_rests = (
                s.execute(
                    select(Restaurant)
                    .where(Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True))
                    .order_by(Restaurant.id.asc())
                    .limit(2)
                )
                .scalars()
                .all()
            )
            assert len(open_rests) == 2
            fav_rest, other_rest = open_rests[0], open_rests[1]
            fav_dish = s.execute(
                select(Dish)
                .where(Dish.restaurant_id == fav_rest.id)
                .order_by(Dish.price_paise.asc(), Dish.id.asc())
                .limit(1)
            ).scalar_one()
            other_dish = s.execute(
                select(Dish)
                .where(Dish.restaurant_id == other_rest.id)
                .order_by(Dish.price_paise.asc(), Dish.id.asc())
                .limit(1)
            ).scalar_one()

        # Fresh user has no history.
        empty = client.get("/api/profile/preferences", headers=headers).json()
        assert empty["has_history"] is False
        assert empty["order_count"] == 0

        # Place 2 orders at fav_rest (12:00 IST) and 1 cancelled order at other_rest.
        _place_dish_order(client, headers, fav_dish.id, qty=1)
        clock.advance(seconds=600)
        _place_dish_order(client, headers, fav_dish.id, qty=2)
        clock.advance(seconds=600)
        cancelled_id = _place_dish_order(client, headers, other_dish.id, qty=1)
        client.post(f"/api/orders/{cancelled_id}/cancel", headers=headers, json={})

        mem_res = client.get("/api/profile/preferences", headers=headers)
        assert mem_res.status_code == 200
        mem = mem_res.json()
        assert mem["has_history"] is True
        assert mem["order_count"] == 2  # Cancelled order excluded
        assert mem["favorite_restaurant"]["restaurant_id"] == fav_rest.id
        assert mem["favorite_restaurant"]["order_count"] == 2
        assert mem["favorite_cuisine"] == fav_rest.cuisine
        assert mem["usual_order_hour_ist"] == 12
        assert mem["typical_spend_inr"] == round((fav_dish.price_paise * 1.5) / 100.0, 2)
        assert mem["preferred_spice_level"] == fav_dish.spice_level

        # Verify zero PII keys are exposed.
        for forbidden in ("email", "address_line", "lat", "lng", "password_hash", "user_id"):
            assert forbidden not in mem

        # Soft ranking nudge includes PAST_FAVORITE_RESTAURANT when no conflicting filter is set.
        search_soft = client.get("/api/restaurants?limit=50", headers=headers).json()
        fav_card = next(
            c for c in search_soft["results"] if c["restaurant_id"] == fav_rest.id
        )
        assert "PAST_FAVORITE_RESTAURANT" in fav_card["recommendation_reasons"]

        # Explicit cuisine filter ALWAYS wins over favorite cuisine.
        other_cuisine = other_rest.cuisine
        if other_cuisine.lower() != fav_rest.cuisine.lower():
            explicit_res = client.get(
                f"/api/restaurants?cuisine={other_cuisine}&limit=50",
                headers=headers,
            ).json()
            assert explicit_res["results"]
            assert all(
                c["cuisine"].lower() == other_cuisine.lower() for c in explicit_res["results"]
            )
            for card in explicit_res["results"]:
                assert "PAST_FAVORITE_CUISINE" not in card["recommendation_reasons"]

        # Clear memory removes derived signals while preserving historical orders.
        clock.advance(seconds=5)
        cleared = client.delete("/api/profile/preferences", headers=headers)
        assert cleared.status_code == 200
        assert cleared.json()["has_history"] is False
        assert cleared.json()["order_count"] == 0
        assert cleared.json()["memory_cleared_at"] is not None

        orders_after = client.get("/api/orders", headers=headers).json()
        assert orders_after["total_count"] == 3  # Historical records intact
    finally:
        _cleanup(engine, uid)


def test_usual_order_fresh_checks_restrictions_and_closed_restaurant(
    pref_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = pref_env
    signup = client.post(
        "/api/auth/signup",
        json={
            "email": f"usual-test-{uuid.uuid4().hex[:8]}@example.com",
            "password": "StrongPassword123!",
            "diet": "nonveg",
            "allergens": [],
            "city": "Bengaluru",
        },
    )
    assert signup.status_code == 201
    tok = signup.json()["token"]
    uid = decode_access_token(tok, settings=cfg, clock=clock).user_id
    headers = {"Authorization": f"Bearer {tok}"}

    toggled_rest_id: str | None = None
    try:
        with Session(engine) as s:
            # Find an open Bengaluru restaurant with both a nonveg dish and a jain-safe dish
            # (or at least one nonveg dish with dairy/allergen).
            rest = s.execute(
                select(Restaurant)
                .where(Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True))
                .order_by(Restaurant.id.asc())
                .limit(1)
            ).scalar_one()
            nonveg_dish = s.execute(
                select(Dish)
                .where(Dish.restaurant_id == rest.id, Dish.veg_type == "nonveg")
                .order_by(Dish.price_paise.asc(), Dish.id.asc())
                .limit(1)
            ).scalar_one_or_none()
            if nonveg_dish is None:
                # Find any open restaurant with a nonveg dish.
                nonveg_dish = s.execute(
                    select(Dish)
                    .join(Restaurant, Restaurant.id == Dish.restaurant_id)
                    .where(
                        Restaurant.city == "Bengaluru",
                        Restaurant.is_open.is_(True),
                        Dish.veg_type == "nonveg",
                    )
                    .order_by(Restaurant.id.asc(), Dish.price_paise.asc())
                    .limit(1)
                ).scalar_one()
                rest = s.get(Restaurant, nonveg_dish.restaurant_id)  # type: ignore[assignment]

            safe_veg_dish = s.execute(
                select(Dish)
                .where(
                    Dish.restaurant_id == rest.id,
                    Dish.veg_type == "veg",
                    ~exists(
                        select(1).where(
                            and_(DishAllergen.dish_id == Dish.id, DishAllergen.allergen == "dairy")
                        )
                    ),
                )
                .order_by(Dish.price_paise.asc(), Dish.id.asc())
                .limit(1)
            ).scalar_one_or_none()

        _place_dish_order(client, headers, nonveg_dish.id, qty=1)
        if safe_veg_dish is not None:
            _place_dish_order(client, headers, safe_veg_dish.id, qty=1)

        # Before profile tightening, usual order is available and never auto-orders.
        u1 = client.get("/api/profile/usual", headers=headers).json()
        assert u1["available"] is True
        assert u1["auto_order"] is False
        assert u1["requires_user_confirmation"] is True
        cart_now = client.get("/api/cart", headers=headers).json()
        assert cart_now["items"] == []  # Did not mutate cart

        # Tighten diet to veg + exclude dairy: nonveg dish MUST be filtered out in skipped_items!
        patch = client.patch(
            "/api/profile",
            headers=headers,
            json={"diet": "veg", "allergens": ["dairy"]},
        )
        assert patch.status_code == 200
        u2 = client.get("/api/profile/usual", headers=headers).json()
        assert u2["auto_order"] is False
        if safe_veg_dish is not None:
            assert u2["available"] is True
            item_ids = {i["dish_id"] for i in u2["suggestion"]["items"]}
            skipped_ids = {s_item["dish_id"] for s_item in u2["suggestion"]["skipped_items"]}
            assert nonveg_dish.id not in item_ids
            assert nonveg_dish.id in skipped_ids
            assert safe_veg_dish.id in item_ids
        else:
            assert u2["available"] is False
            assert u2["reason"] == "USUAL_UNAVAILABLE_UNDER_CURRENT_CONSTRAINTS"

        # Temporarily mark the usual restaurant closed -> must never suggest closed restaurant.
        toggled_rest_id = rest.id
        with Session(engine) as s, s.begin():
            s.execute(update(Restaurant).where(Restaurant.id == rest.id).values(is_open=False))
        u_closed = client.get("/api/profile/usual", headers=headers).json()
        assert u_closed["available"] is False
        assert u_closed["reason"] == "USUAL_UNAVAILABLE_UNDER_CURRENT_CONSTRAINTS"

        # Unsupported allergen blocks usual suggestions conservatively.
        client.patch("/api/profile", headers=headers, json={"allergens": ["sesame"]})
        u_unsup = client.get("/api/profile/usual", headers=headers).json()
        assert u_unsup["available"] is False
        assert u_unsup["reason"] == "UNKNOWN_ALLERGEN_POLICY_BLOCK"
        assert "sesame" in u_unsup["unsupported_allergens"]
    finally:
        if toggled_rest_id is not None:
            with Session(engine) as s, s.begin():
                s.execute(
                    update(Restaurant).where(Restaurant.id == toggled_rest_id).values(is_open=True)
                )
        _cleanup(engine, uid)
