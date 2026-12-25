"""Stage 5.2 integration tests for LangGraph workflow, PostgresSaver, and Chat API."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, and_, delete, exists, func, select
from sqlalchemy.orm import Session

from app.agent.intent import IntentExtraction
from app.agent.llm import (
    AgentStepDecision,
    ScriptedModelAdapter,
    ToolCallProposal,
)
from app.agent.workflow import GenieWorkflow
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


@pytest.fixture(scope="module")
def seeded_engine_m52(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture()
def chat_env(
    seeded_engine_m52: Engine, test_settings: Settings
) -> Iterator[tuple[TestClient, FakeClock, Settings, Engine]]:
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-5-2-key-at-least-32-bytes-long",
        jwt_issuer="twiggy-genie-test",
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock, model_adapter=ScriptedModelAdapter())
    with TestClient(app) as tc:
        yield tc, clock, cfg, seeded_engine_m52


def _cleanup(engine: Engine, *user_ids: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        for uid in user_ids:
            s.execute(delete(Order).where(Order.user_id == uid))
            s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == uid))
            s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
            s.execute(delete(Cart).where(Cart.user_id == uid))
            s.execute(delete(AgentThread).where(AgentThread.user_id == uid))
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
    default_budget_inr: int | None = 5000,
) -> tuple[uuid.UUID, dict[str, str]]:
    r = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens or [],
            "city": city,
            "budget": default_budget_inr,
        },
    )
    assert r.status_code == 200
    token = r.json()["token"]
    principal = decode_access_token(token, settings=cfg, clock=clock)
    return principal.user_id, {"Authorization": f"Bearer {token}"}


def _order_count(engine: Engine, user_id: uuid.UUID) -> int:
    with Session(engine) as s:
        return int(
            s.execute(
                select(func.count()).select_from(Order).where(Order.user_id == user_id)
            ).scalar_one()
        )


def _pick_r001_veg_dishes(engine: Engine) -> list[Dish]:
    with Session(engine) as s:
        return list(
            s.execute(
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
                .order_by(Dish.price_paise.desc(), Dish.id.asc())
                .limit(3)
            )
            .scalars()
            .all()
        )


def _parse_sse_events(raw_text: str) -> list[tuple[str, dict[str, object]]]:
    events: list[tuple[str, dict[str, object]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_raw = "{}"
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_raw = line.split(":", 1)[1].strip()
        events.append((event_name, json.loads(data_raw)))
    return events


def test_multi_turn_workflow_consent_edit_decline_place_track_cancel(
    chat_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = chat_env
    dishes = _pick_r001_veg_dishes(engine)
    dish = dishes[0]
    uid, headers = _eval_user(
        client, cfg, clock, diet="veg", allergens=["peanut"], default_budget_inr=5000
    )

    try:
        t_resp = client.post("/api/chat/threads", headers=headers)
        assert t_resp.status_code == 201
        thread_id = t_resp.json()["thread_id"]

        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=dish.name),
                IntentExtraction(action="confirm", is_mixed_confirm_and_edit=True, quantity=2),
                IntentExtraction(action="decline"),
                IntentExtraction(action="confirm"),
                IntentExtraction(action="confirm"),
                IntentExtraction(action="track"),
                IntentExtraction(action="cancel"),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="search_restaurants", arguments={"limit": 3}
                    )
                ),
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart",
                        arguments={"dish_id": dish.id, "quantity": 1},
                    )
                ),
                AgentStepDecision(reply="Added to cart."),
            ],
        )

        # Turn 1: Search -> add -> auto-preview -> pause in AWAITING_CONFIRMATION (0 orders)
        r1 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": f"Order 1 {dish.name}"},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["phase"] == "AWAITING_CONFIRMATION"
        assert b1["preview_snapshot"] is not None
        assert "confirmation_id" not in b1["preview_snapshot"]
        assert b1["has_pending_confirmation"] is True
        assert _order_count(engine, uid) == 0

        # Turn 2: Mixed confirm+edit ("yes, but make it two") -> updates qty, re-previews, 0 orders
        r2 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "yes, but make it two"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["phase"] == "AWAITING_CONFIRMATION"
        assert b2["cart_snapshot"]["items"][0]["quantity"] == 2
        assert b2["preview_snapshot"]["items"][0]["quantity"] == 2
        assert _order_count(engine, uid) == 0

        # Turn 3: Decline ("don't order yet") -> disarms confirmation, 0 orders
        r3 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "don't order yet"},
        )
        assert r3.status_code == 200
        b3 = r3.json()
        assert b3["stopped_reason"] == "USER_DECLINED"
        assert b3["phase"] == "DISCOVERY"
        assert b3["has_pending_confirmation"] is False
        assert _order_count(engine, uid) == 0

        # Turn 4: First "yes" after decline refreshes preview only (0 orders)
        r4_prev = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r4_prev.status_code == 200
        b4_prev = r4_prev.json()
        assert b4_prev["phase"] == "AWAITING_CONFIRMATION"
        assert b4_prev["preview_snapshot"] is not None
        assert b4_prev["has_pending_confirmation"] is True
        assert _order_count(engine, uid) == 0

        # Turn 5: Confirm ("yes") -> deterministic place_order creates strictly 1 order
        r4 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r4.status_code == 200
        b4 = r4.json()
        assert b4["phase"] == "POST_ORDER"
        assert b4["stopped_reason"] == "ORDER_PLACED"
        assert b4["last_order_id"] is not None
        assert _order_count(engine, uid) == 1

        # Turn 6: Track -> PLACED
        r5 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "track my order"},
        )
        assert r5.status_code == 200
        assert r5.json()["order_snapshot"]["status"] == "PLACED"

        # Turn 7: Cancel -> CANCELLED
        r6 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "cancel my order"},
        )
        assert r6.status_code == 200
        assert r6.json()["order_snapshot"]["status"] == "CANCELLED"
    finally:
        _cleanup(engine, uid)


def test_yes_without_preview_creates_preview_only(
    chat_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = chat_env
    dish = _pick_r001_veg_dishes(engine)[0]
    uid, headers = _eval_user(client, cfg, clock, default_budget_inr=5000)
    try:
        add = client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": dish.id, "quantity": 1},
        )
        assert add.status_code == 200
        thread_id = client.post("/api/chat/threads", headers=headers).json()["thread_id"]

        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[IntentExtraction(action="confirm")]
        )
        r = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["phase"] == "AWAITING_CONFIRMATION"
        assert body["preview_snapshot"] is not None
        assert _order_count(engine, uid) == 0
    finally:
        _cleanup(engine, uid)


def test_high_value_two_stage_approval_required(
    chat_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = chat_env
    expensive = _pick_r001_veg_dishes(engine)[0]
    qty = max(2, (210_000 // expensive.price_paise) + 1)
    assert expensive.price_paise * qty > 200_000
    uid, headers = _eval_user(client, cfg, clock, default_budget_inr=20000)
    try:
        thread_id = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=expensive.name),
                IntentExtraction(action="confirm"),
                IntentExtraction(action="approve_high_value"),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart",
                        arguments={"dish_id": expensive.id, "quantity": qty},
                    )
                ),
                AgentStepDecision(reply="Added."),
            ],
        )

        # Turn 1: Add & preview (> INR 2,000)
        r1 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": f"Order {qty} {expensive.name}"},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["phase"] == "AWAITING_CONFIRMATION"
        assert b1["requires_high_value_approval"] is True
        assert _order_count(engine, uid) == 0

        # Turn 2: First "yes" escalates to AWAITING_HIGH_VALUE_APPROVAL (0 orders)
        r2 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["phase"] == "AWAITING_HIGH_VALUE_APPROVAL"
        assert _order_count(engine, uid) == 0

        # Turn 3: Explicit second approval approves + places 1 order
        r3 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "approve high value order"},
        )
        assert r3.status_code == 200
        b3 = r3.json()
        assert b3["phase"] == "POST_ORDER"
        assert b3["stopped_reason"] == "ORDER_PLACED"
        tool_names = [t["tool_name"] for t in b3["tool_trace"]]
        assert "approve_high_value_order" in tool_names
        assert "place_order" in tool_names
        assert tool_names.index("approve_high_value_order") < tool_names.index("place_order")
        assert _order_count(engine, uid) == 1
    finally:
        _cleanup(engine, uid)


def test_ambiguity_ask_vs_act_rules(
    chat_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = chat_env
    dishes = _pick_r001_veg_dishes(engine)
    uid, headers = _eval_user(client, cfg, clock, default_budget_inr=5000)
    try:
        thread_id = client.post("/api/chat/threads", headers=headers).json()["thread_id"]

        # 1. Underspecified "something nice" -> CLARIFY
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[IntentExtraction(action="unknown")]
        )
        r1 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "something nice"},
        )
        assert r1.status_code == 200
        assert r1.json()["phase"] == "CLARIFY"

        # 2. "make it two" on empty cart -> CLARIFY
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[IntentExtraction(action="edit_cart", quantity=2)]
        )
        r2 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "make it two"},
        )
        assert r2.status_code == 200
        assert r2.json()["phase"] == "CLARIFY"

        # 3. Add 1 item via REST, then "make it two" -> updates qty to 2 & previews
        assert (
            client.post(
                "/api/cart/items",
                headers=headers,
                json={"dish_id": dishes[0].id, "quantity": 1},
            ).status_code
            == 200
        )
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[IntentExtraction(action="edit_cart", quantity=2)]
        )
        r3 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "make it two"},
        )
        assert r3.status_code == 200
        assert r3.json()["phase"] == "AWAITING_CONFIRMATION"
        assert r3.json()["cart_snapshot"]["items"][0]["quantity"] == 2

        # 4. Add a 2nd distinct item, then "make it three" -> CLARIFY listing both items
        assert (
            client.post(
                "/api/cart/items",
                headers=headers,
                json={"dish_id": dishes[1].id, "quantity": 1},
            ).status_code
            == 200
        )
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[IntentExtraction(action="edit_cart", quantity=3)]
        )
        r4 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "make it three"},
        )
        assert r4.status_code == 200
        b4 = r4.json()
        assert b4["phase"] == "CLARIFY"
        assert dishes[0].name in b4["reply"]
        assert dishes[1].name in b4["reply"]
    finally:
        _cleanup(engine, uid)


def test_discovery_phase_blocks_cart_mutation(
    chat_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = chat_env
    dish = _pick_r001_veg_dishes(engine)[0]
    uid, headers = _eval_user(client, cfg, clock, default_budget_inr=5000)
    try:
        thread_id = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[IntentExtraction(action="search", query=dish.name)],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart",
                        arguments={"dish_id": dish.id, "quantity": 1},
                    )
                )
            ],
        )
        r = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": f"Just show me {dish.name}"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["stopped_reason"] == "PHASE_ALLOWLIST_BLOCK"
        assert body["tool_trace"][-1]["error_code"] == "TOOL_NOT_ALLOWED_IN_PHASE"
        assert body["cart_snapshot"]["items"] == []
    finally:
        _cleanup(engine, uid)


def test_external_cart_edit_invalidates_pending_confirmation(
    chat_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = chat_env
    dish = _pick_r001_veg_dishes(engine)[0]
    uid, headers = _eval_user(client, cfg, clock, default_budget_inr=5000)
    try:
        thread_id = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=dish.name),
                IntentExtraction(action="confirm"),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart",
                        arguments={"dish_id": dish.id, "quantity": 1},
                    )
                ),
                AgentStepDecision(reply="Added."),
            ],
        )

        # Turn 1: Add & preview qty 1
        r1 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": f"Order {dish.name}"},
        )
        assert r1.status_code == 200
        assert r1.json()["phase"] == "AWAITING_CONFIRMATION"

        # External manual REST edit bumps cart_version -> invalidates preview
        upd = client.patch(
            f"/api/cart/items/{dish.id}",
            headers=headers,
            json={"quantity": 2},
        )
        assert upd.status_code == 200

        # Turn 2: "yes" must NOT place stale preview — must re-preview qty 2 (0 orders)
        r2 = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["phase"] == "AWAITING_CONFIRMATION"
        assert "changed" in b2["reply"].lower()
        assert b2["preview_snapshot"]["items"][0]["quantity"] == 2
        assert _order_count(engine, uid) == 0
    finally:
        _cleanup(engine, uid)


def test_thread_isolation_checkpoint_resume_and_sse_streaming(
    chat_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = chat_env
    dish = _pick_r001_veg_dishes(engine)[0]
    uid_a, headers_a = _eval_user(client, cfg, clock, default_budget_inr=5000)
    uid_b, headers_b = _eval_user(client, cfg, clock, default_budget_inr=5000)
    try:
        thread_id = client.post("/api/chat/threads", headers=headers_a).json()["thread_id"]

        # Cross-user isolation: User B gets 404 on User A's thread.
        assert (
            client.get(f"/api/chat/threads/{thread_id}/messages", headers=headers_b).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/chat/threads/{thread_id}/turns",
                headers=headers_b,
                json={"message": "yes"},
            ).status_code
            == 404
        )

        # SSE streaming turn
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[IntentExtraction(action="order", query=dish.name)],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart",
                        arguments={"dish_id": dish.id, "quantity": 1},
                    )
                ),
                AgentStepDecision(reply="Added."),
            ],
        )
        sse_resp = client.post(
            f"/api/chat/threads/{thread_id}/turns",
            headers=headers_a,
            json={"message": f"Order {dish.name}", "stream": True},
        )
        assert sse_resp.status_code == 200
        assert "text/event-stream" in sse_resp.headers["content-type"]
        event_names = [name for name, _ in _parse_sse_events(sse_resp.text)]
        assert "tool_end" in event_names
        assert "cart_snapshot" in event_names
        assert "preview" in event_names
        assert "message_delta" in event_names
        assert event_names[-1] == "done"

        # Messages endpoint exposes authoritative cart + state without leaking confirmation_id
        msgs = client.get(f"/api/chat/threads/{thread_id}/messages", headers=headers_a)
        assert msgs.status_code == 200
        mb = msgs.json()
        assert mb["phase"] == "AWAITING_CONFIRMATION"
        assert mb["has_pending_confirmation"] is True
        assert "pending_confirmation_id" not in mb
        assert len(mb["messages"]) == 2
        assert mb["cart_snapshot"]["items"][0]["dish_id"] == dish.id

        # Durable resume across a completely fresh FastAPI app & GenieWorkflow instance
        app2 = create_app(
            settings=cfg,
            clock=clock,
            model_adapter=ScriptedModelAdapter(intents=[IntentExtraction(action="confirm")]),
        )
        with TestClient(app2) as client2:
            assert isinstance(app2.state.genie_workflow, GenieWorkflow)
            r_resume = client2.post(
                f"/api/chat/threads/{thread_id}/turns",
                headers=headers_a,
                json={"message": "yes"},
            )
            assert r_resume.status_code == 200
            rb = r_resume.json()
            assert rb["phase"] == "POST_ORDER"
            assert rb["stopped_reason"] == "ORDER_PLACED"
            assert _order_count(engine, uid_a) == 1
    finally:
        _cleanup(engine, uid_a, uid_b)
