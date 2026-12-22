"""Stage 2.2 tests: relevance ranking and zero-match counterfactual explanations."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from app.auth.security import decode_access_token
from app.clock import FakeClock
from app.config import Settings
from app.db.models import AuditEvent, User
from app.main import create_app


@pytest.fixture(scope="module")
def seeded_engine_m22(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture()
def api_env(
    seeded_engine_m22: Engine, test_settings: Settings
) -> Iterator[tuple[TestClient, FakeClock, Settings, Engine]]:
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-2-2-key-at-least-32-bytes-long",
        jwt_issuer="twiggy-genie-test",
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock)
    with TestClient(app) as tc:
        yield tc, clock, cfg, seeded_engine_m22


def _eval_user(
    client: TestClient,
    cfg: Settings,
    clock: FakeClock,
    *,
    diet: str,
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
    uid = decode_access_token(token, settings=cfg, clock=clock).user_id
    return token, uid


def _cleanup(engine: Engine, user_id: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        s.execute(delete(AuditEvent).where(AuditEvent.user_id == user_id))
        s.execute(delete(User).where(User.id == user_id))


def test_relevance_ranking_deterministic_and_grounded_reasons(
    api_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = api_env
    tok, uid = _eval_user(
        client, cfg, clock, diet="veg", allergens=["peanut"], city="Bengaluru", budget=300
    )
    try:
        r1 = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok}"},
            params={"query": "Rava Upma", "spice_min": 1, "spice_max": 2, "limit": 10},
        )
        r2 = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok}"},
            params={"query": "Rava Upma", "spice_min": 1, "spice_max": 2, "limit": 10},
        )
        assert r1.status_code == 200
        b1, b2 = r1.json(), r2.json()
        assert b1["total_count"] >= 1
        # Deterministic ordering across calls.
        assert [x["restaurant_id"] for x in b1["results"]] == [
            x["restaurant_id"] for x in b2["results"]
        ]
        scores = [x["relevance_score"] for x in b1["results"]]
        assert scores == sorted(scores, reverse=True)
        for rest in b1["results"]:
            assert "description" not in rest
            assert 0.0 <= rest["relevance_score"] <= 1.0
            assert "EXACT_QUERY_MATCH" in rest["recommendation_reasons"]
            assert "SPICE_MATCH" in rest["recommendation_reasons"]
            for dish in rest["top_dishes"]:
                assert 0.0 <= dish["relevance_score"] <= 1.0
                assert any(
                    r in dish["recommendation_reasons"]
                    for r in ("EXACT_QUERY_MATCH", "QUERY_MATCH")
                )
    finally:
        _cleanup(engine, uid)


def test_zero_match_intent10_soy_free_chinese_hyderabad(
    api_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = api_env
    tok, uid = _eval_user(
        client, cfg, clock, diet="veg", allergens=["soy"], city="Hyderabad"
    )
    try:
        resp = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok}"},
            params={"cuisine": "Chinese"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["results"] == []
        assert body["total_count"] == 0

        cs = body["conflict_summary"]
        assert cs["reason_code"] == "NO_FEASIBLE_RESULTS"
        assert cs["requires_user_confirmation_to_relax"] is True
        assert cs["hard_constraints_preserved"] == {
            "city": "Hyderabad",
            "effective_diet": "veg",
            "effective_excluded_allergens": ["soy"],
            "open_only": True,
        }
        assert cs["constraint_counts"]["matching_cuisine"] == 0
        assert cs["constraint_counts"]["safe_open_dishes_in_city"] > 0

        relax_types = {a["relaxation"]: a for a in cs["negotiable_alternatives"]}
        assert "RELAX_CUISINE" in relax_types
        alt = relax_types["RELAX_CUISINE"]
        assert alt["matching_dish_count"] > 0
        for dish in alt["sample_dishes"]:
            assert "description" not in dish
            assert dish["veg_type"] == "veg"
            assert "soy" not in dish["allergens"]
    finally:
        _cleanup(engine, uid)


def test_zero_match_price_eta_and_intent5_pune_paneer_biryani(
    api_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = api_env
    tok_blr, uid_blr = _eval_user(
        client, cfg, clock, diet="veg", allergens=["peanut"], city="Bengaluru"
    )
    tok_pune, uid_pune = _eval_user(
        client, cfg, clock, diet="veg", allergens=[], city="Pune", budget=400
    )
    try:
        # Tight price cap
        r_price = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok_blr}"},
            params={"max_price_inr": 50},
        ).json()
        assert r_price["results"] == []
        alt_p = {
            a["relaxation"]: a for a in r_price["conflict_summary"]["negotiable_alternatives"]
        }
        assert "RELAX_PRICE_CAP" in alt_p
        assert alt_p["RELAX_PRICE_CAP"]["min_feasible_price_inr"] >= 92
        for d in alt_p["RELAX_PRICE_CAP"]["sample_dishes"]:
            assert d["veg_type"] == "veg"
            assert "peanut" not in d["allergens"]

        # Tight ETA cap
        r_eta = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok_blr}"},
            params={"max_eta_minutes": 5},
        ).json()
        assert r_eta["results"] == []
        alt_e = {
            a["relaxation"]: a for a in r_eta["conflict_summary"]["negotiable_alternatives"]
        }
        assert "RELAX_ETA_CAP" in alt_e
        assert alt_e["RELAX_ETA_CAP"]["min_feasible_eta_minutes"] > 5

        # Intent #5: Pune veg paneer biryani -> 0 exact matches, never invented.
        r_pune = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok_pune}"},
            params={"query": "paneer biryani"},
        ).json()
        assert r_pune["results"] == []
        alt_q = {
            a["relaxation"]: a for a in r_pune["conflict_summary"]["negotiable_alternatives"]
        }
        assert "RELAX_QUERY" in alt_q
        assert alt_q["RELAX_QUERY"]["matching_dish_count"] > 0
        for d in alt_q["RELAX_QUERY"]["sample_dishes"]:
            assert "paneer biryani" not in d["dish_name"].lower()
            assert d["veg_type"] == "veg"
    finally:
        _cleanup(engine, uid_blr)
        _cleanup(engine, uid_pune)


def test_unsupported_allergen_never_gets_relaxed_counterfactuals(
    api_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = api_env
    tok, uid = _eval_user(
        client, cfg, clock, diet="veg", allergens=["sesame"], city="Bengaluru"
    )
    try:
        resp = client.get(
            "/api/restaurants",
            headers={"Authorization": f"Bearer {tok}"},
            params={"max_price_inr": 50},
        ).json()
        assert resp["results"] == []
        assert resp["blocked_reason"] == "UNKNOWN_ALLERGEN_POLICY_BLOCK"
        assert "conflict_summary" not in resp
    finally:
        _cleanup(engine, uid)
