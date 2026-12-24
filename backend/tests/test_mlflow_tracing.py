"""M9.1 Stage 3 tests: correlated MLflow spans, policy tracing, and PII/secret redaction."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import mlflow
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, and_, delete, exists, select
from sqlalchemy.orm import Session

from app.agent.intent import IntentExtraction
from app.agent.llm import AgentStepDecision, ScriptedModelAdapter, ToolCallProposal
from app.auth.security import decode_access_token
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
from app.observability.mlflow_setup import reset_mlflow_state
from app.observability.redaction import REDACTED, pseudonymize_user_id, redact_payload
from app.observability.tracing import (
    get_trace_propagation_headers,
    restore_trace_context_from_headers,
    traced_span,
)


@pytest.fixture(scope="module")
def seeded_engine_m91_s3(migrated_engine: Engine) -> Engine:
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


def test_redaction_strips_secrets_tokens_and_pii() -> None:
    fake_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturepart12345"
    raw: dict[str, Any] = {
        "Authorization": f"Bearer {fake_jwt}",
        "confirmation_id": "conf-secret-abc",
        "email": "alice@example.com",
        "password": "SuperSecretPassword!",
        "nested": {
            "address_line": "42 Secret Lane",
            "lat": 12.9716,
            "lng": 77.5946,
            "note": f"leaked {fake_jwt} inside text",
            "safe_field": "Masala Dosa",
        },
    }
    redacted = redact_payload(raw)
    blob = json.dumps(redacted)
    assert fake_jwt not in blob
    assert "conf-secret-abc" not in blob
    assert "alice@example.com" not in blob
    assert "SuperSecretPassword!" not in blob
    assert "42 Secret Lane" not in blob
    assert "12.9716" not in blob
    assert redacted["Authorization"] == REDACTED
    assert redacted["nested"]["safe_field"] == "Masala Dosa"
    assert pseudonymize_user_id("user-1") == pseudonymize_user_id("user-1")
    assert pseudonymize_user_id("user-1").startswith("u_")


def test_end_to_end_correlated_trace_and_no_pii_leak(
    seeded_engine_m91_s3: Engine,
    test_settings: Settings,
    tmp_path: Path,
) -> None:
    reset_mlflow_state()
    db_path = tmp_path / "mlflow_trace.db"
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key=SecretStr("test-secret-m91-stage3-key-at-least-32-bytes"),
        jwt_issuer="twiggy-genie-test",
        availability_mode="challenge",
        mlflow_enabled=True,
        mlflow_tracking_uri=f"sqlite:///{db_path}",
        mlflow_experiment_name="twiggy-m91-s3-test",
    )

    with Session(seeded_engine_m91_s3) as s:
        safe_dish = s.execute(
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
        bad_dish = s.execute(
            select(Dish)
            .join(DishAllergen, DishAllergen.dish_id == Dish.id)
            .where(Dish.restaurant_id == "R001", DishAllergen.allergen == "peanut")
            .order_by(Dish.id.asc())
            .limit(1)
        ).scalar_one()

    adapter = ScriptedModelAdapter(
        intents=[
            IntentExtraction(
                action="order",
                restaurant_reference="R001",
                dish_reference=safe_dish.id,
            ),
            IntentExtraction(action="confirm"),
        ],
        steps=[
            # Deliberately try peanut-containing dish first -> policy rejection span recorded!
            AgentStepDecision(
                tool_call=ToolCallProposal(
                    tool_name="add_to_cart",
                    arguments={"dish_id": bad_dish.id, "quantity": 1},
                )
            ),
            # Recover with safe dish -> preview created!
            AgentStepDecision(
                tool_call=ToolCallProposal(
                    tool_name="add_to_cart",
                    arguments={"dish_id": safe_dish.id, "quantity": 1},
                )
            ),
        ],
    )
    app = create_app(settings=cfg, clock=clock, model_adapter=adapter)
    uid: uuid.UUID | None = None
    secret_email = f"trace-pii-{uuid.uuid4().hex[:8]}@example.com"
    secret_addr = "42 Secret Trace Lane"
    secret_pwd = "StrongTracePassword123!"
    try:
        with TestClient(app) as client:
            assert app.state.mlflow_active is True
            signup = client.post(
                "/api/auth/signup",
                json={
                    "email": secret_email,
                    "password": secret_pwd,
                    "diet": "veg",
                    "allergens": ["peanut"],
                    "city": "Bengaluru",
                    "address_line": secret_addr,
                },
            )
            assert signup.status_code == 201
            tok = str(signup.json()["token"])
            uid = decode_access_token(tok, settings=cfg, clock=clock).user_id
            headers = {"Authorization": f"Bearer {tok}"}

            thread_id = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
            t1 = client.post(
                f"/api/chat/threads/{thread_id}/turns",
                headers=headers,
                json={"message": f"Order {safe_dish.id} from R001"},
            ).json()
            assert t1["phase"] == "AWAITING_CONFIRMATION"
            assert t1["trace_id"] is not None

            t2 = client.post(
                f"/api/chat/threads/{thread_id}/turns",
                headers=headers,
                json={"message": "yes confirm"},
            ).json()
            assert t2["phase"] == "POST_ORDER"
            assert t2["trace_id"] is not None

            mlflow.flush_trace_async_logging()
            tr1 = mlflow.get_trace(t1["trace_id"])
            tr2 = mlflow.get_trace(t2["trace_id"])
            assert tr1 is not None and tr1.data.spans
            assert tr2 is not None and tr2.data.spans

            names1 = [sp.name for sp in tr1.data.spans]
            names2 = [sp.name for sp in tr2.data.spans]
            assert "genie.turn" in names1
            assert "graph.intake" in names1
            assert "graph.discovery_or_edit" in names1
            assert "graph.preview" in names1
            assert "mcp.client.add_to_cart" in names1
            assert "mcp.server.add_to_cart" in names1
            assert "commerce.policy.evaluate_basket" in names1
            assert "commerce.checkout.preview_order" in names1

            assert "genie.turn" in names2
            assert "graph.place_order" in names2
            assert "mcp.client.place_order" in names2
            assert "mcp.server.place_order" in names2
            assert "commerce.checkout.place_order" in names2

            # Verify zero duplicate root/node spans on turn 2.
            assert names2.count("genie.turn") == 1
            assert names2.count("graph.place_order") == 1
            assert names2.count("commerce.checkout.place_order") == 1

            # Verify policy rejection span captured error_code cleanly.
            policy_spans = [
                sp for sp in tr1.data.spans if sp.name == "commerce.policy.evaluate_basket"
            ]
            assert any(sp.attributes.get("allowed") is False for sp in policy_spans)
            assert any(
                sp.attributes.get("error_code") == "ALLERGEN_CONFLICT" for sp in policy_spans
            )

            # Verify zero secrets or PII leaked into persisted trace payloads.
            for tr in (tr1, tr2):
                blob = json.dumps(tr.to_dict())
                assert tok not in blob
                assert secret_email not in blob
                assert secret_addr not in blob
                assert secret_pwd not in blob
    finally:
        reset_mlflow_state()
        if uid is not None:
            _cleanup(seeded_engine_m91_s3, uid)


def test_http_mcp_distributed_trace_correlation(tmp_path: Path) -> None:
    reset_mlflow_state()
    db_path = tmp_path / "mlflow_dist.db"
    cfg = Settings(
        mlflow_enabled=True,
        mlflow_tracking_uri=f"sqlite:///{db_path}",
        mlflow_experiment_name="twiggy-m91-dist-test",
    )
    from app.observability.mlflow_setup import configure_mlflow

    try:
        assert configure_mlflow(cfg) is True
        with traced_span("mcp.http_client.test_tool", span_type="TOOL") as client_span:
            headers = get_trace_propagation_headers()
            assert "traceparent" in headers
            with (
                restore_trace_context_from_headers(headers),
                traced_span("mcp.server.test_tool", span_type="TOOL"),
            ):
                pass
            _ = client_span

        mlflow.flush_trace_async_logging()
        tid = mlflow.get_last_active_trace_id()
        assert tid is not None
        tr = mlflow.get_trace(tid)
        assert tr is not None
        span_names = {sp.name for sp in tr.data.spans}
        assert {"mcp.http_client.test_tool", "mcp.server.test_tool"}.issubset(span_names)
    finally:
        reset_mlflow_state()
