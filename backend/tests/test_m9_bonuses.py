"""M9 tests: Hinglish flows, IST time-of-day suggestions, and LiveKit voice guards."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, and_, delete, exists, select
from sqlalchemy.orm import Session

from app.agent.intent import IntentExtraction
from app.agent.llm import AgentStepDecision, ScriptedModelAdapter, ToolCallProposal
from app.auth.security import decode_access_token
from app.catalogue.time_of_day import resolve_meal_slot, suggest_time_of_day
from app.catalogue.weather import classify_weather
from app.clock import FakeClock
from app.config import Settings
from app.db.models import (
    AgentThread,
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
from app.voice.guards import assess_voice_transcript


@pytest.fixture(scope="module")
def seeded_engine_m9(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


def _cleanup(engine: Engine, *user_ids: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        for uid in user_ids:
            s.execute(delete(AgentThread).where(AgentThread.user_id == uid))
            s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == uid))
            s.execute(delete(Order).where(Order.user_id == uid))
            s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
            s.execute(delete(Cart).where(Cart.user_id == uid))
            s.execute(delete(AuditEvent).where(AuditEvent.user_id == uid))
            s.execute(delete(User).where(User.id == uid))


def _make_settings(
    test_settings: Settings,
    *,
    with_livekit: bool = True,
) -> Settings:
    return Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key=SecretStr("test-secret-stage-m9-key-at-least-32-bytes-long"),
        jwt_issuer="twiggy-genie-test",
        jwt_eval_ttl_seconds=86400,
        availability_mode="challenge",
        livekit_url="wss://test.livekit.cloud" if with_livekit else None,
        livekit_api_key=SecretStr("APIkeytest123") if with_livekit else None,
        livekit_api_secret=(
            SecretStr("test-livekit-secret-value-at-least-32-bytes") if with_livekit else None
        ),
        voice_min_confidence=0.75,
    )


def _eval_user(
    client: TestClient,
    cfg: Settings,
    clock: FakeClock,
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
) -> tuple[str, uuid.UUID, dict[str, str]]:
    r = client.post(
        "/api/eval/token",
        json={"diet": diet, "allergens": allergens or [], "city": city},
    )
    assert r.status_code == 200
    tok = str(r.json()["token"])
    uid = decode_access_token(tok, settings=cfg, clock=clock).user_id
    return tok, uid, {"Authorization": f"Bearer {tok}"}


def test_time_of_day_ist_slots_and_safety_guards(
    seeded_engine_m9: Engine, test_settings: Settings
) -> None:
    # Check all 5 IST meal slots explicitly (UTC + 05:30 = IST).
    assert resolve_meal_slot(datetime(2026, 12, 24, 2, 30, tzinfo=UTC))[0] == "breakfast"  # 08:00
    assert resolve_meal_slot(datetime(2026, 12, 24, 7, 30, tzinfo=UTC))[0] == "lunch"  # 13:00
    assert (
        resolve_meal_slot(datetime(2026, 12, 24, 11, 30, tzinfo=UTC))[0] == "evening_snack"
    )  # 17:00
    assert resolve_meal_slot(datetime(2026, 12, 24, 15, 0, tzinfo=UTC))[0] == "dinner"  # 20:30
    assert resolve_meal_slot(datetime(2026, 12, 24, 18, 30, tzinfo=UTC))[0] == "late_night"  # 00:00

    # Check weather classification buckets (rainy, hot, cool, pleasant).
    w_rain = classify_weather(city="Mumbai", temperature_c=26.2, weather_code=61)
    assert w_rain.condition == "rainy" and "Rainy" in w_rain.label
    w_hot = classify_weather(city="Delhi", temperature_c=37.4, weather_code=0)
    assert w_hot.condition == "hot" and "Hot" in w_hot.label
    w_cool = classify_weather(city="Bengaluru", temperature_c=17.5, weather_code=2)
    assert w_cool.condition == "cool" and "Cool" in w_cool.label
    w_ok = classify_weather(city="Pune", temperature_c=25.0, weather_code=1)
    assert w_ok.condition == "pleasant" and "Pleasant" in w_ok.label

    clock = FakeClock(datetime(2026, 12, 24, 7, 30, tzinfo=UTC))  # 13:00 IST lunch
    cfg = _make_settings(test_settings)
    app = create_app(settings=cfg, clock=clock)
    uid_ok: uuid.UUID | None = None
    uid_blk: uuid.UUID | None = None
    try:
        with TestClient(app) as client:
            _, uid_ok, headers_ok = _eval_user(
                client, cfg, clock, diet="veg", allergens=["peanut"], city="Bengaluru"
            )
            res = client.get("/api/restaurants/suggestions/time-of-day?limit=4", headers=headers_ok)
            assert res.status_code == 200
            data = res.json()
            assert data["meal_slot"] == "lunch"
            assert data["timezone"] == "Asia/Kolkata"
            assert data["auto_order"] is False
            assert data["requires_user_confirmation"] is True
            assert len(data["suggestions"]) <= 4
            for card in data["suggestions"]:
                assert card["is_open"] is True
                for dish in card["top_dishes"]:
                    assert dish["veg_type"] == "veg"
                    assert "peanut" not in dish["allergens"]

            # Unsupported allergen blocks time-of-day suggestions conservatively.
            _, uid_blk, headers_blk = _eval_user(
                client, cfg, clock, diet="veg", allergens=["sesame"], city="Bengaluru"
            )
            blk = client.get("/api/restaurants/suggestions/time-of-day", headers=headers_blk).json()
            assert blk["blocked_reason"] == "UNKNOWN_ALLERGEN_POLICY_BLOCK"
            assert blk["suggestions"] == []
            assert "sesame" in blk["unsupported_allergens"]
    finally:
        for uid in (uid_ok, uid_blk):
            if uid is not None:
                _cleanup(seeded_engine_m9, uid)


def test_voice_guards_and_token_issuance(
    seeded_engine_m9: Engine, test_settings: Settings
) -> None:
    # Unit checks for voice assessment guard.
    inc1 = assess_voice_transcript("haan confirm...", is_final=True)
    assert inc1.safe_to_commit is False
    assert inc1.reason == "INCOMPLETE_TRANSCRIPTION"

    inc2 = assess_voice_transcript("order paneer", is_final=False)
    assert inc2.safe_to_commit is False
    assert inc2.reason == "INCOMPLETE_TRANSCRIPTION"

    low = assess_voice_transcript("yes place it", confidence=0.42, is_final=True)
    assert low.safe_to_commit is False
    assert low.reason == "LOW_TRANSCRIPTION_CONFIDENCE"

    alg = assess_voice_transcript("bina peanut wala veg dish", confidence=0.95, is_final=True)
    assert alg.safe_to_commit is True
    assert alg.requires_readback is True

    # Missing LiveKit credentials returns 503 VOICE_NOT_CONFIGURED.
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, tzinfo=UTC))
    cfg_no_lk = _make_settings(test_settings, with_livekit=False)
    app_no_lk = create_app(settings=cfg_no_lk, clock=clock)
    uid_no_lk: uuid.UUID | None = None
    try:
        with TestClient(app_no_lk) as client:
            _, uid_no_lk, headers = _eval_user(client, cfg_no_lk, clock)
            denied = client.post("/api/voice/token", headers=headers, json={})
            assert denied.status_code == 503
            assert denied.json()["error"]["code"] == "VOICE_NOT_CONFIGURED"
    finally:
        if uid_no_lk is not None:
            _cleanup(seeded_engine_m9, uid_no_lk)

    # Configured LiveKit credentials issue a 10-min scoped JWT without Twiggy token/PII.
    cfg = _make_settings(test_settings, with_livekit=True)
    app = create_app(settings=cfg, clock=clock)
    uid: uuid.UUID | None = None
    try:
        with TestClient(app) as client:
            twiggy_tok, uid, headers = _eval_user(client, cfg, clock)
            tok_res = client.post("/api/voice/token", headers=headers, json={})
            assert tok_res.status_code == 200
            body = tok_res.json()
            assert body["url"] == "wss://test.livekit.cloud"
            assert body["expires_in_seconds"] == 600
            assert body["room_name"].startswith(f"twiggy-{uid.hex[:8]}-")

            claims = jwt.decode(
                body["token"],
                cfg.livekit_api_secret.get_secret_value(),  # type: ignore[union-attr]
                algorithms=["HS256"],
            )
            assert claims["sub"] == body["identity"]
            assert claims["video"]["room"] == body["room_name"]
            assert claims["video"]["roomJoin"] is True
            assert twiggy_tok not in json.dumps(claims)
            meta = json.loads(claims["metadata"])
            assert meta["thread_id"] == body["thread_id"]
    finally:
        if uid is not None:
            _cleanup(seeded_engine_m9, uid)


def test_voice_vs_text_parity_and_hinglish_mixed_confirm_guard(
    seeded_engine_m9: Engine, test_settings: Settings
) -> None:
    """Compare voice vs text ordering parity and verify blocked uncertain confirmations."""
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, tzinfo=UTC))
    cfg = _make_settings(test_settings, with_livekit=True)

    with Session(seeded_engine_m9) as s:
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

    adapter = ScriptedModelAdapter(
        intents=[
            # Voice Turn 1: Hinglish order request
            IntentExtraction(
                action="order",
                restaurant_reference="R001",
                dish_reference=dish.id,
                quantity=1,
                excluded_allergens=["peanut"],
            ),
            # Voice Turn 2 (mixed confirm + edit: "haan par 2 kar do"): must NOT place order!
            IntentExtraction(
                action="confirm",
                quantity=2,
                is_mixed_confirm_and_edit=True,
            ),
            # Voice Turn 3: Explicit high-confidence Hinglish confirm
            IntentExtraction(action="confirm"),
            # Text Turn 1: Same order via /api/chat
            IntentExtraction(
                action="order",
                restaurant_reference="R001",
                dish_reference=dish.id,
                quantity=1,
                excluded_allergens=["peanut"],
            ),
            # Text Turn 2: Confirm
            IntentExtraction(action="confirm"),
        ],
        steps=[
            AgentStepDecision(
                tool_call=ToolCallProposal(
                    tool_name="add_to_cart",
                    arguments={"dish_id": dish.id, "quantity": 1},
                )
            ),
            AgentStepDecision(
                tool_call=ToolCallProposal(
                    tool_name="add_to_cart",
                    arguments={"dish_id": dish.id, "quantity": 1},
                )
            ),
        ],
    )
    app = create_app(settings=cfg, clock=clock, model_adapter=adapter)
    uid_v: uuid.UUID | None = None
    uid_t: uuid.UUID | None = None
    try:
        with TestClient(app) as client:
            # --- Voice flow ---
            _, uid_v, h_v = _eval_user(client, cfg, clock, diet="veg", allergens=["peanut"])
            t_v = client.post("/api/chat/threads", headers=h_v).json()["thread_id"]

            v1 = client.post(
                f"/api/voice/threads/{t_v}/utterance",
                headers=h_v,
                json={
                    "transcript": "R001 se ek veg dish bina peanut order karo",
                    "confidence": 0.94,
                },
            ).json()
            assert v1["committed"] is True
            assert v1["voice_assessment"]["requires_readback"] is True
            assert "Preview ready" in v1["spoken_reply"]
            assert v1["phase"] == "AWAITING_CONFIRMATION"

            # Low-confidence confirmation MUST NOT place an order.
            v_low = client.post(
                f"/api/voice/threads/{t_v}/utterance",
                headers=h_v,
                json={"transcript": "haan confirm", "confidence": 0.40},
            ).json()
            assert v_low["guard_blocked"] is True
            assert v_low["committed"] is False
            assert client.get("/api/orders", headers=h_v).json()["total_count"] == 0

            # Incomplete transcript MUST NOT place an order.
            v_inc = client.post(
                f"/api/voice/threads/{t_v}/utterance",
                headers=h_v,
                json={"transcript": "haan...", "is_final": False, "confidence": 0.95},
            ).json()
            assert v_inc["guard_blocked"] is True
            assert client.get("/api/orders", headers=h_v).json()["total_count"] == 0

            # Mixed Hinglish confirm + edit updates cart and re-previews (0 orders yet).
            v2 = client.post(
                f"/api/voice/threads/{t_v}/utterance",
                headers=h_v,
                json={"transcript": "haan par 2 kar do", "confidence": 0.93},
            ).json()
            assert v2["committed"] is True
            assert v2["phase"] == "AWAITING_CONFIRMATION"
            assert client.get("/api/orders", headers=h_v).json()["total_count"] == 0

            # Final high-confidence Hinglish confirm places strictly 1 order.
            v3 = client.post(
                f"/api/voice/threads/{t_v}/utterance",
                headers=h_v,
                json={"transcript": "haan ab place kar do", "confidence": 0.96},
            ).json()
            assert v3["phase"] == "POST_ORDER"
            orders_v = client.get("/api/orders", headers=h_v).json()
            assert orders_v["total_count"] == 1
            assert orders_v["orders"][0]["items"][0]["quantity"] == 2

            # --- Text flow parity ---
            app.state.agent_model_adapter = ScriptedModelAdapter(
                intents=[
                    IntentExtraction(
                        action="order",
                        restaurant_reference="R001",
                        dish_reference=dish.id,
                        quantity=1,
                        excluded_allergens=["peanut"],
                    ),
                    IntentExtraction(action="confirm"),
                ],
                steps=[
                    AgentStepDecision(
                        tool_call=ToolCallProposal(
                            tool_name="add_to_cart",
                            arguments={"dish_id": dish.id, "quantity": 1},
                        )
                    ),
                ],
            )
            _, uid_t, h_t = _eval_user(client, cfg, clock, diet="veg", allergens=["peanut"])
            t_t = client.post("/api/chat/threads", headers=h_t).json()["thread_id"]
            c1 = client.post(
                f"/api/chat/threads/{t_t}/turns",
                headers=h_t,
                json={"message": f"Order 1 of {dish.id} from R001 without peanut"},
            ).json()
            assert c1["phase"] == "AWAITING_CONFIRMATION", (c1["reply"], c1["tool_trace"])
            c2 = client.post(
                f"/api/chat/threads/{t_t}/turns",
                headers=h_t,
                json={"message": "yes confirm"},
            ).json()
            assert c2["phase"] == "POST_ORDER"
            orders_t = client.get("/api/orders", headers=h_t).json()
            assert orders_t["total_count"] == 1
            assert orders_t["orders"][0]["status"] == "PLACED"
    finally:
        for uid in (uid_v, uid_t):
            if uid is not None:
                _cleanup(seeded_engine_m9, uid)


def test_speech_pipeline_selects_gnani_with_key_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.voice.livekit_agent import _build_speech_pipeline

    monkeypatch.delenv("GNANI_API_KEY", raising=False)
    monkeypatch.setenv("LIVEKIT_API_KEY", "test-lk-key")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "test-lk-secret-value-at-least-32-bytes")
    cfg_fallback = Settings(gnani_api_key=None)
    _stt_fb, _tts_fb, provider_fb = _build_speech_pipeline(cfg_fallback)
    assert provider_fb == "livekit_inference"

    cfg_gnani = Settings(
        gnani_api_key=SecretStr("gnani-test-key-not-real"),
        gnani_stt_language="en-IN",
        gnani_tts_model="timbre-v2.5",
        gnani_tts_voice="Nalini",
        gnani_tts_language="auto",
    )
    stt_g, tts_g, provider_g = _build_speech_pipeline(cfg_gnani)
    assert provider_g == "gnani"
    assert stt_g.__class__.__module__.startswith("livekit.plugins.gnani")
    assert tts_g.__class__.__module__.startswith("livekit.plugins.gnani")


def test_voice_room_hmac_worker_auth(
    seeded_engine_m9: Engine, test_settings: Settings
) -> None:
    import hashlib
    import hmac

    clock = FakeClock(datetime(2026, 12, 24, 6, 30, tzinfo=UTC))
    cfg = _make_settings(test_settings, with_livekit=True)
    app = create_app(settings=cfg, clock=clock)
    uid: uuid.UUID | None = None
    try:
        with TestClient(app) as client:
            twiggy_tok, uid, headers = _eval_user(client, cfg, clock)
            tok_res = client.post("/api/voice/token", headers=headers, json={})
            assert tok_res.status_code == 200
            body = tok_res.json()
            room_name = body["room_name"]

            # LiveKit metadata still contains zero Twiggy JWTs.
            claims = jwt.decode(
                body["token"],
                cfg.livekit_api_secret.get_secret_value(),  # type: ignore[union-attr]
                algorithms=["HS256"],
            )
            assert twiggy_tok not in json.dumps(claims)

            # Invalid / missing HMAC is rejected with 401.
            bad = client.post(
                f"/api/voice/rooms/{room_name}/utterance",
                headers={"X-Voice-Worker-Auth": "deadbeef"},
                json={"transcript": "something nice", "is_final": True},
            )
            assert bad.status_code == 401

            # Valid HMAC commits the utterance for the authenticated room owner.
            secret = cfg.livekit_api_secret.get_secret_value()  # type: ignore[union-attr]
            sig = hmac.new(
                secret.encode("utf-8"),
                room_name.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            ok = client.post(
                f"/api/voice/rooms/{room_name}/utterance",
                headers={"X-Voice-Worker-Auth": sig},
                json={"transcript": "something nice", "is_final": True},
            )
            assert ok.status_code == 200
            data = ok.json()
            assert data["committed"] is True
            assert data["guard_blocked"] is False
    finally:
        if uid is not None:
            _cleanup(seeded_engine_m9, uid)


def test_weather_aware_suggestions_fail_open_and_boost_softly(
    seeded_engine_m9: Engine, test_settings: Settings
) -> None:
    clock = FakeClock(datetime(2026, 12, 24, 15, 0, tzinfo=UTC))  # 20:30 IST dinner
    cfg = _make_settings(test_settings)
    app = create_app(settings=cfg, clock=clock)
    uid: uuid.UUID | None = None
    try:
        with TestClient(app) as client:
            _, uid, _ = _eval_user(
                client, cfg, clock, diet="veg", allergens=["peanut"], city="Delhi"
            )
            with Session(seeded_engine_m9) as db:
                rainy_res = suggest_time_of_day(
                    db,
                    user_id=uid,
                    clock=clock,
                    availability_mode="challenge",
                    limit=4,
                    weather_fetcher=lambda city: classify_weather(
                        city=city, temperature_c=23.4, weather_code=61
                    ),
                )
                assert rainy_res["meal_slot"] == "dinner"
                assert rainy_res["auto_order"] is False
                assert rainy_res["requires_user_confirmation"] is True
                assert rainy_res["weather"]["condition"] == "rainy"
                assert "rainy" in rainy_res["greeting"].lower()
                assert len(rainy_res["suggestions"]) > 0
                assert all("weather_match" in s for s in rainy_res["suggestions"])

                # Fail-open: unavailable weather returns weather=None without breaking picks.
                offline_res = suggest_time_of_day(
                    db,
                    user_id=uid,
                    clock=clock,
                    availability_mode="challenge",
                    limit=4,
                    weather_fetcher=lambda _city: None,
                )
                assert offline_res["weather"] is None
                assert len(offline_res["suggestions"]) > 0
    finally:
        if uid is not None:
            _cleanup(seeded_engine_m9, uid)
