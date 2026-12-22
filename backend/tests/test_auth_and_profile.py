"""Stage 1.2 tests: auth, eval tokens, profile management, isolation, and normalization."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.auth.security import JWT_ALGORITHM, decode_access_token
from app.clock import FakeClock
from app.config import Settings
from app.db.models import (
    AuditEvent,
    Cart,
    CheckoutConfirmation,
    User,
)
from app.main import create_app
from app.profiles.normalization import CITY_CENTROIDS, normalize_allergens


@pytest.fixture(scope="module")
def seeded_test_engine(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture()
def auth_env(
    seeded_test_engine: Engine, test_settings: Settings
) -> Iterator[tuple[TestClient, FakeClock, Settings, Engine]]:
    clock = FakeClock()
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-1-2-do-not-use-in-prod",
        jwt_issuer="twiggy-genie-test",
        jwt_eval_ttl_seconds=3600,
        jwt_web_ttl_seconds=86400,
        eval_token_rate_limit_per_minute=5,
    )
    app = create_app(settings=cfg, clock=clock)
    with TestClient(app) as tc:
        yield tc, clock, cfg, seeded_test_engine


def _signup(
    client: TestClient,
    *,
    email: str,
    password: str = "StrongPass!123",
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    default_budget_inr: int | None = 500,
) -> dict[str, object]:
    resp = client.post(
        "/api/auth/signup",
        json={
            "email": email,
            "password": password,
            "diet": diet,
            "allergens": allergens or [],
            "city": city,
            "default_budget_inr": default_budget_inr,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()  # type: ignore[no-any-return]


def _cleanup_user(engine: Engine, user_id: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == user_id))
        s.execute(delete(Cart).where(Cart.user_id == user_id))
        s.execute(delete(AuditEvent).where(AuditEvent.user_id == user_id))
        s.execute(delete(User).where(User.id == user_id))


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_signup_login_and_profile_roundtrip(
    auth_env: tuple[TestClient, FakeClock, Settings, Engine],
    diet: str,
) -> None:
    client, _clock, _cfg, engine = auth_env
    email = f"user-{diet}-{uuid.uuid4().hex[:8]}@example.com"
    created = _signup(client, email=email, diet=diet, city="mumbai", default_budget_inr=600)
    user_id = uuid.UUID(str(created["user_id"]))
    try:
        login = client.post(
            "/api/auth/login",
            json={"email": email.upper(), "password": "StrongPass!123"},
        )
        assert login.status_code == 200
        token = login.json()["token"]

        prof = client.get("/api/profile", headers={"Authorization": f"Bearer {token}"})
        assert prof.status_code == 200
        body = prof.json()
        assert body["diet"] == diet
        assert body["profile_version"] == 1
        assert body["default_budget_inr"] == 600
        assert body["default_address"]["city"] == "Mumbai"
        assert body["default_address"]["using_city_centroid"] is True
        assert (body["default_address"]["lat"], body["default_address"]["lng"]) == CITY_CENTROIDS[
            "Mumbai"
        ]

        # Duplicate email rejected (case-insensitive)
        dup = client.post(
            "/api/auth/signup",
            json={
                "email": email.upper(),
                "password": "StrongPass!123",
                "diet": "veg",
                "city": "Mumbai",
            },
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "VALIDATION_ERROR"

        # Bad password rejected
        bad = client.post("/api/auth/login", json={"email": email, "password": "wrong-password"})
        assert bad.status_code == 401
        assert bad.json()["error"]["code"] == "UNAUTHENTICATED"
    finally:
        _cleanup_user(engine, user_id)


def test_eval_token_isolation_contract_and_scope(
    auth_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = auth_env
    payload = {
        "diet": "veg",
        "allergens": ["peanuts", "sesame"],
        "city": "Bengaluru",
        "budget": 500,
    }

    r1 = client.post("/api/eval/token", json=payload)
    r2 = client.post("/api/eval/token", json=payload)
    assert r1.status_code == 200 and r2.status_code == 200
    assert list(r1.json().keys()) == ["token"]
    assert list(r2.json().keys()) == ["token"]

    t1, t2 = r1.json()["token"], r2.json()["token"]
    p1 = decode_access_token(t1, settings=cfg, clock=clock, required_audience="twiggy-mcp")
    p2 = decode_access_token(t2, settings=cfg, clock=clock, required_audience="twiggy-mcp")
    assert p1.user_id != p2.user_id
    assert p1.is_eval_user is True and p2.is_eval_user is True
    try:
        # Eval token can read profile...
        gp = client.get("/api/profile", headers={"Authorization": f"Bearer {t1}"})
        assert gp.status_code == 200
        assert gp.json()["canonical_allergens"] == ["peanut"]
        assert gp.json()["unsupported_allergens"] == ["sesame"]

        # ...but CANNOT mutate persistent diet/allergen profile!
        pp = client.patch(
            "/api/profile",
            headers={"Authorization": f"Bearer {t1}"},
            json={"diet": "nonveg", "allergens": []},
        )
        assert pp.status_code == 403
        assert pp.json()["error"]["code"] == "FORBIDDEN"

        # Invalid inputs rejected with structured error envelope.
        bad_diet = client.post(
            "/api/eval/token",
            json={"diet": "keto", "city": "Bengaluru"},
        )
        assert bad_diet.status_code == 422
        assert bad_diet.json()["error"]["code"] == "VALIDATION_ERROR"

        bad_city = client.post(
            "/api/eval/token",
            json={"diet": "veg", "city": "Atlantis"},
        )
        assert bad_city.status_code == 422

        bad_budget = client.post(
            "/api/eval/token",
            json={"diet": "veg", "city": "Bengaluru", "budget": 0},
        )
        assert bad_budget.status_code == 422
    finally:
        _cleanup_user(engine, p1.user_id)
        _cleanup_user(engine, p2.user_id)


def test_eval_token_rate_limit(
    auth_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = auth_env
    created_ids: list[uuid.UUID] = []
    try:
        for _ in range(5):
            r = client.post(
                "/api/eval/token",
                json={"diet": "veg", "city": "Pune", "allergens": []},
            )
            assert r.status_code == 200
            p = decode_access_token(r.json()["token"], settings=cfg, clock=clock)
            created_ids.append(p.user_id)

        blocked = client.post(
            "/api/eval/token",
            json={"diet": "veg", "city": "Pune", "allergens": []},
        )
        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "RATE_LIMITED"
        assert blocked.json()["error"]["retryable"] is True
        assert int(blocked.headers["Retry-After"]) >= 1

        # Advancing fake clock clears the window.
        clock.advance(61)
        recovered = client.post(
            "/api/eval/token",
            json={"diet": "veg", "city": "Pune", "allergens": []},
        )
        assert recovered.status_code == 200
        created_ids.append(
            decode_access_token(recovered.json()["token"], settings=cfg, clock=clock).user_id
        )
    finally:
        for uid in created_ids:
            _cleanup_user(engine, uid)


def test_jwt_validation_and_expiry_with_fake_clock(
    auth_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = auth_env
    r = client.post("/api/eval/token", json={"diet": "veg", "city": "Delhi"})
    assert r.status_code == 200
    token = r.json()["token"]
    uid = decode_access_token(token, settings=cfg, clock=clock).user_id
    try:
        # Missing / malformed / wrong-secret / wrong-issuer / wrong-audience
        assert client.get("/api/profile").status_code == 401
        assert (
            client.get("/api/profile", headers={"Authorization": "Bearer not-a-jwt"}).status_code
            == 401
        )
        wrong_secret = jwt.encode(
            {
                "sub": str(uid),
                "iss": cfg.jwt_issuer,
                "aud": ["twiggy-mcp"],
                "iat": int(clock.now().timestamp()),
                "exp": int(clock.now().timestamp()) + 3600,
                "jti": str(uuid.uuid4()),
            },
            "wrong-secret",
            algorithm=JWT_ALGORITHM,
        )
        assert (
            client.get(
                "/api/profile", headers={"Authorization": f"Bearer {wrong_secret}"}
            ).status_code
            == 401
        )
        wrong_iss = jwt.encode(
            {
                "sub": str(uid),
                "iss": "evil-issuer",
                "aud": ["twiggy-mcp"],
                "iat": int(clock.now().timestamp()),
                "exp": int(clock.now().timestamp()) + 3600,
                "jti": str(uuid.uuid4()),
            },
            cfg.jwt_secret_key.get_secret_value(),
            algorithm=JWT_ALGORITHM,
        )
        assert (
            client.get("/api/profile", headers={"Authorization": f"Bearer {wrong_iss}"}).status_code
            == 401
        )
        wrong_aud = jwt.encode(
            {
                "sub": str(uid),
                "iss": cfg.jwt_issuer,
                "aud": ["unrelated-service"],
                "iat": int(clock.now().timestamp()),
                "exp": int(clock.now().timestamp()) + 3600,
                "jti": str(uuid.uuid4()),
            },
            cfg.jwt_secret_key.get_secret_value(),
            algorithm=JWT_ALGORITHM,
        )
        assert (
            client.get("/api/profile", headers={"Authorization": f"Bearer {wrong_aud}"}).status_code
            == 401
        )

        # Deterministic expiry using FakeClock (no sleep).
        clock.advance(cfg.jwt_eval_ttl_seconds + 1)
        expired = client.get("/api/profile", headers={"Authorization": f"Bearer {token}"})
        assert expired.status_code == 401
        assert expired.json()["error"]["code"] == "UNAUTHENTICATED"
    finally:
        _cleanup_user(engine, uid)


def test_allergen_normalization_rules() -> None:
    norm = normalize_allergens(["Peanuts", "milk", "prawns", "soya", "almonds", "nuts", "Sesame"])
    assert norm.canonical == ["dairy", "peanut", "shellfish", "soy", "tree_nut"]
    assert norm.unsupported == ["sesame"]


def test_profile_update_invalidates_only_owners_confirmations_and_no_secret_logs(
    auth_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, _cfg, engine = auth_env
    ua = _signup(client, email=f"ua-{uuid.uuid4().hex[:8]}@example.com", diet="veg")
    ub = _signup(client, email=f"ub-{uuid.uuid4().hex[:8]}@example.com", diet="veg")
    uid_a = uuid.UUID(str(ua["user_id"]))
    uid_b = uuid.UUID(str(ub["user_id"]))
    token_a = str(ua["token"])
    token_b = str(ub["token"])

    try:
        # Insert active confirmations for both users directly.
        with Session(engine) as s, s.begin():
            from app.db.models import Address

            addr_a = s.execute(select(Address).where(Address.user_id == uid_a)).scalar_one()
            addr_b = s.execute(select(Address).where(Address.user_id == uid_b)).scalar_one()
            cart_a = Cart(user_id=uid_a, restaurant_id="R001", status="ACTIVE")
            cart_b = Cart(user_id=uid_b, restaurant_id="R001", status="ACTIVE")
            s.add_all([cart_a, cart_b])
            s.flush()

            exp = clock.now() + timedelta(seconds=300)
            conf_a1 = CheckoutConfirmation(
                confirmation_token_hash=uuid.uuid4().hex,
                user_id=uid_a,
                cart_id=cart_a.id,
                cart_version=1,
                cart_hash="h1",
                profile_version=1,
                restaurant_id="R001",
                address_id=addr_a.id,
                subtotal_paise=30000,
                delivery_fee_paise=0,
                tax_paise=0,
                total_paise=30000,
                eta_minutes=20,
                status="PREVIEWED",
                expires_at=exp,
            )
            conf_a2 = CheckoutConfirmation(
                confirmation_token_hash=uuid.uuid4().hex,
                user_id=uid_a,
                cart_id=cart_a.id,
                cart_version=1,
                cart_hash="h2",
                profile_version=1,
                restaurant_id="R001",
                address_id=addr_a.id,
                subtotal_paise=250000,
                delivery_fee_paise=0,
                tax_paise=0,
                total_paise=250000,
                eta_minutes=20,
                requires_high_value_approval=True,
                status="HIGH_VALUE_APPROVED",
                high_value_approved_at=clock.now(),
                expires_at=exp,
            )
            conf_b = CheckoutConfirmation(
                confirmation_token_hash=uuid.uuid4().hex,
                user_id=uid_b,
                cart_id=cart_b.id,
                cart_version=1,
                cart_hash="h3",
                profile_version=1,
                restaurant_id="R001",
                address_id=addr_b.id,
                subtotal_paise=30000,
                delivery_fee_paise=0,
                tax_paise=0,
                total_paise=30000,
                eta_minutes=20,
                status="PREVIEWED",
                expires_at=exp,
            )
            s.add_all([conf_a1, conf_a2, conf_b])
            s.flush()
            id_a1, id_a2, id_b = conf_a1.id, conf_a2.id, conf_b.id

        upd = client.patch(
            "/api/profile",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"allergens": ["dairy"], "default_budget_inr": 800},
        )
        assert upd.status_code == 200
        assert upd.json()["profile_version"] == 2
        assert upd.json()["canonical_allergens"] == ["dairy"]
        assert upd.json()["default_budget_inr"] == 800
        assert upd.json()["invalidated_confirmations"] == 2

        # User B's profile and confirmation remain untouched.
        prof_b = client.get("/api/profile", headers={"Authorization": f"Bearer {token_b}"})
        assert prof_b.status_code == 200
        assert prof_b.json()["profile_version"] == 1
        assert prof_b.json()["canonical_allergens"] == []

        with Session(engine) as s:
            assert s.get(CheckoutConfirmation, id_a1).status == "INVALIDATED"  # type: ignore[union-attr]
            assert s.get(CheckoutConfirmation, id_a2).status == "INVALIDATED"  # type: ignore[union-attr]
            assert s.get(CheckoutConfirmation, id_b).status == "PREVIEWED"  # type: ignore[union-attr]

            # Audit events must contain zero raw tokens or password hashes.
            events = s.execute(
                select(AuditEvent).where(AuditEvent.user_id.in_([uid_a, uid_b]))
            ).scalars().all()
            assert len(events) >= 3
            for ev in events:
                blob = str(ev.payload)
                assert token_a not in blob
                assert token_b not in blob
                assert "StrongPass!123" not in blob
                assert "argon2" not in blob
    finally:
        _cleanup_user(engine, uid_a)
        _cleanup_user(engine, uid_b)
