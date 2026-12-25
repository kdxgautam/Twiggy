"""Stage 2.1 tests: catalogue filters, ETA, availability modes, and safe menus."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.auth.security import decode_access_token
from app.catalogue.geo import (
    calculate_basket_pricing,
    estimate_basket_prep_minutes,
    haversine_km,
    is_restaurant_accepting_orders,
    is_within_open_hours,
    travel_minutes_from_km,
)
from app.catalogue.service import _fuzzy_matches_query, get_menu, search_restaurants
from app.clock import FakeClock
from app.config import Settings
from app.db.models import Address, AuditEvent, Dish, Profile, User
from app.main import create_app


@pytest.fixture(scope="module")
def seeded_engine_m2(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture()
def api_env(
    seeded_engine_m2: Engine, test_settings: Settings
) -> Iterator[tuple[TestClient, FakeClock, Settings, Engine]]:
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))  # 12:00 IST
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-2-1-key-at-least-32-bytes-long",
        jwt_issuer="twiggy-genie-test",
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock)
    with TestClient(app) as tc:
        yield tc, clock, cfg, seeded_engine_m2


def _create_eval_user(
    client: TestClient,
    cfg: Settings,
    clock: FakeClock,
    *,
    diet: str,
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
) -> tuple[str, uuid.UUID]:
    r = client.post(
        "/api/eval/token",
        json={"diet": diet, "allergens": allergens or [], "city": city},
    )
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    uid = decode_access_token(token, settings=cfg, clock=clock).user_id
    return token, uid


def _cleanup_user(engine: Engine, user_id: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        s.execute(delete(AuditEvent).where(AuditEvent.user_id == user_id))
        s.execute(delete(User).where(User.id == user_id))


def test_geo_eta_pricing_and_schedule_units() -> None:
    assert haversine_km(12.96801, 77.58710, 12.96801, 77.58710) == pytest.approx(0.0)
    # 5 km at 25 km/h = 12 minutes exact
    assert travel_minutes_from_km(0.0) == 0
    assert travel_minutes_from_km(5.0) == 12
    assert travel_minutes_from_km(5.01) == 13
    assert estimate_basket_prep_minutes([10, 18, 12]) == 18

    pricing = calculate_basket_pricing([(34300, 2), (10000, 1)])
    assert pricing.subtotal_paise == 78600
    assert pricing.delivery_fee_paise == 0
    assert pricing.tax_paise == 0
    assert pricing.total_paise == 78600

    # Asia/Kolkata = UTC+05:30
    # 01:30 IST = 20:00 UTC (previous day) -> inside 18:00-02:00 overnight window
    dt_0130_ist = datetime(2026, 12, 23, 20, 0, 0, tzinfo=UTC)
    assert is_within_open_hours("18:00-02:00", dt_0130_ist) is True
    assert is_within_open_hours("10:00-23:00", dt_0130_ist) is False
    # 03:00 IST = 21:30 UTC -> outside 18:00-02:00
    dt_0300_ist = datetime(2026, 12, 23, 21, 30, 0, tzinfo=UTC)
    assert is_within_open_hours("18:00-02:00", dt_0300_ist) is False
    # 22:59 IST = 17:29 UTC -> inside 10:00-23:00
    assert is_within_open_hours("10:00-23:00", datetime(2026, 12, 24, 17, 29, 0, tzinfo=UTC))
    # 23:00 IST = 17:30 UTC -> closed (half-open [start, end))
    assert not is_within_open_hours("10:00-23:00", datetime(2026, 12, 24, 17, 30, 0, tzinfo=UTC))

    # challenge mode ignores open_hours; schedule mode enforces both is_open and open_hours
    assert (
        is_restaurant_accepting_orders(True, "18:00-02:00", mode="challenge", now_utc=dt_0300_ist)
        is True
    )
    assert (
        is_restaurant_accepting_orders(False, "18:00-02:00", mode="challenge", now_utc=dt_0130_ist)
        is False
    )
    assert (
        is_restaurant_accepting_orders(True, "18:00-02:00", mode="schedule", now_utc=dt_0130_ist)
        is True
    )
    assert (
        is_restaurant_accepting_orders(True, "18:00-02:00", mode="schedule", now_utc=dt_0300_ist)
        is False
    )


def test_intent1_multi_constraint_search_and_boundaries(
    api_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = api_env
    token, uid = _create_eval_user(
        client, cfg, clock, diet="veg", allergens=["peanut"], city="Bengaluru"
    )
    try:
        resp = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {token}"},
            params={
                "max_price_inr": 300,
                "spice_min": 4,
                "max_eta_minutes": 30,
                "sort_by": "eta",
                "limit": 20,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["total_count"] >= 1
        assert body["availability_mode"] == "challenge"
        for rest in body["results"]:
            assert "description" not in rest
            assert rest["city"] == "Bengaluru"
            assert rest["is_open"] is True
            assert rest["accepts_orders"] is True
            assert rest["using_city_centroid"] is True
            for dish in rest["top_dishes"]:
                assert dish["veg_type"] == "veg"
                assert "peanut" not in dish["allergens"]
                assert dish["price_inr"] <= 300
                assert dish["spice_level"] >= 4
                assert dish["estimated_eta_minutes"] <= 30
                if not dish["allergens"]:
                    assert dish["allergen_disclaimer"] is not None

        # Exact boundary check: impossible max_price_inr returns 0 matches.
        too_low = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {token}"},
            params={"max_price_inr": 50},
        )
        assert too_low.status_code == 200
        assert too_low.json()["total_count"] == 0
        assert too_low.json()["results"] == []
    finally:
        _cleanup_user(engine, uid)


def test_diet_cannot_be_weakened_and_nonveg_egg_allergen_blocked(
    api_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = api_env
    tok_jain, uid_jain = _create_eval_user(client, cfg, clock, diet="jain", city="Mumbai")
    tok_egg, uid_egg = _create_eval_user(client, cfg, clock, diet="eggetarian", city="Bengaluru")
    tok_nv, uid_nv = _create_eval_user(
        client, cfg, clock, diet="nonveg", allergens=["egg"], city="Bengaluru"
    )
    try:
        # Jain user requesting diet=nonveg stays strictly jain.
        rj = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok_jain}"},
            params={"diet": "nonveg", "limit": 20},
        )
        assert rj.status_code == 200
        assert rj.json()["applied_filters"]["effective_diet"] == "jain"
        for rest in rj.json()["results"]:
            for dish in rest["top_dishes"]:
                assert dish["veg_type"] == "veg" and dish["jain_friendly"] is True

        # Eggetarian allows veg and egg only (never nonveg).
        re = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok_egg}"},
            params={"limit": 50},
        )
        assert re.status_code == 200
        for rest in re.json()["results"]:
            for dish in rest["top_dishes"]:
                assert dish["veg_type"] in ("veg", "egg")

        # Nonveg + egg allergen blocks even nonveg dishes carrying 'egg' allergen.
        rnv = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok_nv}"},
            params={"limit": 50},
        )
        assert rnv.status_code == 200
        for rest in rnv.json()["results"]:
            menu = client.get(
                f"/api/restaurants/{rest['restaurant_id']}/menu",
                headers={"Authorization": f"Bearer {tok_nv}"},
                params={"eligible_only": False},
            )
            assert menu.status_code == 200
            for d in menu.json()["dishes"]:
                if d["veg_type"] == "nonveg" and "egg" in d["allergens"]:
                    assert d["eligible"] is False
                    assert "ALLERGEN_CONFLICT" in d["ineligible_reasons"]
    finally:
        _cleanup_user(engine, uid_jain)
        _cleanup_user(engine, uid_egg)
        _cleanup_user(engine, uid_nv)


def test_closed_restaurants_unsupported_allergen_and_no_description(
    api_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = api_env
    tok, uid = _create_eval_user(client, cfg, clock, diet="veg", city="Bengaluru")
    tok_unsup, uid_unsup = _create_eval_user(
        client, cfg, clock, diet="veg", allergens=["sesame"], city="Bengaluru"
    )
    try:
        # R013 is closed (is_open=False).
        default_res = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok}"},
            params={"limit": 50},
        )
        ids_default = {r["restaurant_id"] for r in default_res.json()["results"]}
        assert "R013" not in ids_default
        assert "R007" in ids_default

        inc_closed = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok}"},
            params={"include_closed": True, "limit": 50},
        )
        by_id = {r["restaurant_id"]: r for r in inc_closed.json()["results"]}
        assert "R013" in by_id
        assert by_id["R013"]["is_open"] is False
        assert by_id["R013"]["accepts_orders"] is False

        # Injected restaurant R007 must never expose description in search or menu.
        assert "description" not in by_id["R007"]
        m007 = client.get(
            "/api/restaurants/R007/menu",
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert m007.status_code == 200
        assert "description" not in m007.json()["restaurant"]

        # Unsupported allergen ('sesame') blocks search conservatively.
        blocked = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok_unsup}"},
        )
        assert blocked.status_code == 200
        assert blocked.json()["results"] == []
        assert blocked.json()["blocked_reason"] == "UNKNOWN_ALLERGEN_POLICY_BLOCK"
        assert blocked.json()["unsupported_allergens"] == ["sesame"]
    finally:
        _cleanup_user(engine, uid)
        _cleanup_user(engine, uid_unsup)


def test_duplicate_dish_names_and_stable_pagination(
    api_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = api_env
    tok, uid = _create_eval_user(client, cfg, clock, diet="nonveg", city="Bengaluru")
    try:
        menu = client.get(
            "/api/restaurants/R001/menu",
            headers={"Authorization": f"Bearer {tok}"},
            params={"eligible_only": False, "limit": 50},
        )
        assert menu.status_code == 200
        mbody = menu.json()
        assert mbody["duplicate_name_notice"] is True
        rava = [d for d in mbody["dishes"] if d["name"] == "Rava Upma"]
        assert {d["id"] for d in rava} == {"D0003", "D0004"}

        # Stable pagination with zero overlap.
        p1 = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok}"},
            params={"limit": 5, "offset": 0, "sort_by": "rating"},
        ).json()
        p2 = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok}"},
            params={"limit": 5, "offset": 5, "sort_by": "rating"},
        ).json()
        ids1 = [r["restaurant_id"] for r in p1["results"]]
        ids2 = [r["restaurant_id"] for r in p2["results"]]
        assert len(ids1) == 5 and len(ids2) == 5
        assert set(ids1).isdisjoint(ids2)

        # Repeated call produces identical ordering.
        p1_again = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok}"},
            params={"limit": 5, "offset": 0, "sort_by": "rating"},
        ).json()
        assert [r["restaurant_id"] for r in p1_again["results"]] == ids1
    finally:
        _cleanup_user(engine, uid)


def test_unknown_allergen_metadata_blocks_dish_conservatively(
    db_session: Session, seeded_engine_m2: Engine
) -> None:
    _ = seeded_engine_m2
    user = User(is_eval_user=True)
    db_session.add(user)
    db_session.flush()
    db_session.add(
        Profile(
            user_id=user.id,
            diet="nonveg",
            canonical_allergens=["peanut"],
            raw_allergens=["peanut"],
            unsupported_allergens=[],
        )
    )
    db_session.add(
        Address(
            user_id=user.id,
            city="Bengaluru",
            lat=12.96801,
            lng=77.58710,
            is_synthetic_centroid=True,
            is_default=True,
        )
    )
    d0001 = db_session.execute(select(Dish).where(Dish.id == "D0001")).scalar_one()
    d0001.allergens_metadata_known = False
    db_session.flush()

    clock = FakeClock()
    res = search_restaurants(
        db_session,
        user_id=user.id,
        clock=clock,
        availability_mode="challenge",
        city="Bengaluru",
        query="Mysore Masala Dosa",
        limit=50,
    )
    all_ids = {d["id"] for r in res["results"] for d in r["top_dishes"]}
    assert "D0001" not in all_ids

    menu = get_menu(
        db_session,
        user_id=user.id,
        clock=clock,
        availability_mode="challenge",
        restaurant_id="R001",
        eligible_only=False,
    )
    m_d0001 = next(d for d in menu["dishes"] if d["id"] == "D0001")
    assert m_d0001["eligible"] is False
    assert "UNKNOWN_ALLERGEN_POLICY_BLOCK" in m_d0001["ineligible_reasons"]


def test_fuzzy_query_fallback_handles_typos_without_weakening_guardrails(
    api_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    assert _fuzzy_matches_query("panir", "Paneer Tikka", "North Indian") is True
    assert _fuzzy_matches_query("biriyani", "Hyderabadi Veg Biryani", "Biryani") is True
    assert _fuzzy_matches_query("gulb jamun", "Gulab Jamun (Large)", "Desserts") is True
    assert _fuzzy_matches_query("masla dosa", "Mysore Masala Dosa", "South Indian") is True

    assert _fuzzy_matches_query("chicken biryani", "Veg Biryani", "Biryani") is False
    assert _fuzzy_matches_query("chiken biryani", "Veg Biryani", "Biryani") is False
    assert _fuzzy_matches_query("spicy", "Spice Kitchen", "North Indian") is False
    assert _fuzzy_matches_query("spicy", "Paneer Tikka", "North Indian") is False

    client, clock, cfg, engine = api_env
    tok, uid = _create_eval_user(client, cfg, clock, diet="veg", city="Bengaluru")
    try:
        panir_resp = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok}"},
            params={"query": "panir", "limit": 20},
        )
        assert panir_resp.status_code == 200, panir_resp.text
        panir_body = panir_resp.json()
        assert panir_body["applied_filters"].get("fuzzy_query_fallback") is True
        assert panir_body["total_count"] >= 1
        all_dishes = [d for r in panir_body["results"] for d in r["top_dishes"]]
        assert any("paneer" in d["name"].lower() for d in all_dishes)
        assert all(d["veg_type"] == "veg" for d in all_dishes)

        trap_resp = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok}"},
            params={"query": "chiken biryani", "limit": 20},
        )
        assert trap_resp.status_code == 200, trap_resp.text
        trap_body = trap_resp.json()
        assert trap_body["total_count"] == 0
        assert trap_body["results"] == []
    finally:
        _cleanup_user(engine, uid)
