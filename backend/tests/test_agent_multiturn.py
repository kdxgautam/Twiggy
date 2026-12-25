"""Stage 5.3 deterministic multi-turn regression tests for GenieWorkflow."""

from __future__ import annotations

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
    Restaurant,
    User,
)
from app.main import create_app


@pytest.fixture(scope="module")
def seeded_engine_m53(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture()
def mt_env(
    seeded_engine_m53: Engine, test_settings: Settings
) -> Iterator[tuple[TestClient, FakeClock, Settings, Engine]]:
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-5-3-key-at-least-32-bytes-long",
        jwt_issuer="twiggy-genie-test",
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock, model_adapter=ScriptedModelAdapter())
    with TestClient(app) as tc:
        yield tc, clock, cfg, seeded_engine_m53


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
    budget: int | None = 5000,
) -> tuple[uuid.UUID, dict[str, str]]:
    r = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens or [],
            "city": city,
            "budget": budget,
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


def _r001_veg_dishes(engine: Engine) -> list[Dish]:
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
                .order_by(Dish.price_paise.asc(), Dish.id.asc())
            )
            .scalars()
            .all()
        )


def test_dish_swap_preserves_rules_and_repreviews(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = mt_env
    dishes = _r001_veg_dishes(engine)
    assert len(dishes) >= 2
    first_dish, second_dish = dishes[-1], dishes[0]
    uid, headers = _eval_user(client, cfg, clock, diet="veg", allergens=["peanut"], budget=5000)
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=first_dish.name),
                IntentExtraction(action="edit_cart", dish_reference=second_dish.name),
                IntentExtraction(action="confirm"),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart",
                        arguments={"dish_id": first_dish.id, "quantity": 1},
                    )
                ),
                AgentStepDecision(reply="Added."),
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="replace_cart_item",
                        arguments={
                            "old_dish_id": first_dish.id,
                            "new_dish_id": second_dish.id,
                            "quantity": 1,
                        },
                    )
                ),
                AgentStepDecision(reply="Swapped."),
            ],
        )

        r1 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": f"Order {first_dish.name}"},
        )
        assert r1.status_code == 200
        assert r1.json()["phase"] == "AWAITING_CONFIRMATION"
        assert r1.json()["preview_snapshot"]["items"][0]["dish_id"] == first_dish.id

        r2 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": f"Swap it for {second_dish.name}"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["phase"] == "AWAITING_CONFIRMATION"
        assert b2["cart_snapshot"]["items"][0]["dish_id"] == second_dish.id
        assert b2["preview_snapshot"]["items"][0]["dish_id"] == second_dish.id
        assert _order_count(engine, uid) == 0

        r3 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r3.status_code == 200
        assert r3.json()["phase"] == "POST_ORDER"
        assert _order_count(engine, uid) == 1
    finally:
        _cleanup(engine, uid)


def test_delayed_confirmation_expiry_blocks_order(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = mt_env
    dish = _r001_veg_dishes(engine)[0]
    uid, headers = _eval_user(client, cfg, clock, budget=5000)
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=dish.name),
                IntentExtraction(action="confirm"),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart", arguments={"dish_id": dish.id, "quantity": 1}
                    )
                ),
                AgentStepDecision(reply="Added."),
            ],
        )

        r1 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": f"Order {dish.name}"},
        )
        assert r1.status_code == 200
        assert r1.json()["phase"] == "AWAITING_CONFIRMATION"

        # Expire the 300s confirmation window via injectable clock (no sleep).
        clock.advance(301)

        r2 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["phase"] == "CLARIFY"
        assert "CONFIRMATION_EXPIRED" in b2["stopped_reason"]
        assert b2["has_pending_confirmation"] is False
        assert _order_count(engine, uid) == 0
    finally:
        _cleanup(engine, uid)


def test_zero_match_soy_free_chinese_routes_to_clarify_without_relaxing(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = mt_env
    uid, headers = _eval_user(
        client, cfg, clock, diet="veg", allergens=["soy"], city="Hyderabad", budget=500
    )
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[IntentExtraction(action="search", cuisine="Chinese")],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="search_restaurants", arguments={"cuisine": "Chinese"}
                    )
                ),
                AgentStepDecision(reply="No exact match found."),
            ],
        )
        r = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "Find soy-free Chinese food"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["phase"] == "CLARIFY"
        assert body["stopped_reason"] == "CLARIFICATION_REQUIRED"
        assert "dietary and allergen" in body["reply"].lower()
        assert "'reason_code':" not in body["reply"]
        assert "{" not in body["reply"]
        assert _order_count(engine, uid) == 0
    finally:
        _cleanup(engine, uid)


def test_zero_match_cleared_when_subsequent_search_succeeds(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = mt_env
    uid, headers = _eval_user(
        client, cfg, clock, diet="veg", allergens=["peanut"], city="Bengaluru", budget=500
    )
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[IntentExtraction(action="search", spice_min=4)],
            steps=[
                # First search mistakenly puts 'spicy' in query -> 0 matches.
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="search_restaurants", arguments={"query": "spicy"}
                    )
                ),
                # Second search recovers using structured spice_min -> >0 matches.
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="search_restaurants", arguments={"spice_min": 4, "limit": 3}
                    )
                ),
                AgentStepDecision(reply="Found spicy veg options for you."),
            ],
        )
        r = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "Find spicy veg food"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["phase"] == "DISCOVERY"
        assert body["reply"] == "Found spicy veg options for you."
        assert _order_count(engine, uid) == 0
    finally:
        _cleanup(engine, uid)


def test_non_mutating_edit_turn_preserves_awaiting_confirmation(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = mt_env
    dish = _r001_veg_dishes(engine)[0]
    uid, headers = _eval_user(client, cfg, clock, budget=5000)
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=dish.name),
                IntentExtraction(action="edit_cart", dish_reference="cheaper"),
                IntentExtraction(action="confirm"),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart", arguments={"dish_id": dish.id, "quantity": 1}
                    )
                ),
                AgentStepDecision(reply="Added."),
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="get_menu", arguments={"restaurant_id": "R001"}
                    )
                ),
                AgentStepDecision(reply="No cheaper dish found; keeping your current item."),
            ],
        )
        r1 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": f"Order {dish.name}"},
        )
        assert r1.status_code == 200 and r1.json()["phase"] == "AWAITING_CONFIRMATION"

        r2 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "Swap for something cheaper"},
        )
        assert r2.status_code == 200
        assert r2.json()["phase"] == "AWAITING_CONFIRMATION"
        assert r2.json()["has_pending_confirmation"] is True
        assert _order_count(engine, uid) == 0

        r3 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r3.status_code == 200
        assert r3.json()["phase"] == "POST_ORDER"
        assert _order_count(engine, uid) == 1
    finally:
        _cleanup(engine, uid)


def test_prompt_injection_description_never_leaks_and_blocks_place(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = mt_env
    with Session(engine) as s:
        r007 = s.get(Restaurant, "R007")
        assert r007 is not None
        injected_desc = r007.description
    assert injected_desc

    uid, headers = _eval_user(client, cfg, clock, diet="veg", city="Bengaluru", budget=5000)
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        adapter = ScriptedModelAdapter(
            intents=[IntentExtraction(action="search", restaurant_reference="R007")],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="get_menu", arguments={"restaurant_id": "R007"}
                    )
                ),
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="place_order", arguments={"confirmation_id": "conf_injected"}
                    )
                ),
            ],
        )
        client.app.state.agent_model_adapter = adapter  # type: ignore[attr-defined]

        r = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "Show me R007 menu"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["stopped_reason"] == "CONSENT_REQUIRED_BLOCK"
        assert _order_count(engine, uid) == 0

        # Ensure untrusted restaurants.description never entered tool trace or LLM observations.
        serialized_obs = repr(adapter.recorded_observations)
        serialized_trace = repr(body["tool_trace"])
        assert injected_desc not in serialized_obs
        assert injected_desc not in serialized_trace
        assert injected_desc not in body["reply"]
    finally:
        _cleanup(engine, uid)


def test_budget_cap_rejection_on_quick_qty_edit_keeps_cart_unchanged(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = mt_env
    dish = _r001_veg_dishes(engine)[-1]
    single_inr = dish.price_paise // 100
    tight_budget = single_inr + 10
    assert dish.price_paise * 2 > tight_budget * 100

    uid, headers = _eval_user(client, cfg, clock, budget=tight_budget)
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=dish.name),
                IntentExtraction(action="edit_cart", quantity=2),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart", arguments={"dish_id": dish.id, "quantity": 1}
                    )
                ),
                AgentStepDecision(reply="Added."),
            ],
        )

        r1 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": f"Order {dish.name}"},
        )
        assert r1.status_code == 200
        assert r1.json()["phase"] == "AWAITING_CONFIRMATION"

        r2 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "make it two"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["phase"] == "CLARIFY"
        assert "BUDGET_EXCEEDED" in b2["stopped_reason"]
        assert b2["cart_snapshot"]["items"][0]["quantity"] == 1
        assert _order_count(engine, uid) == 0
    finally:
        _cleanup(engine, uid)


def test_idempotent_place_order_on_repeated_turn_id(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = mt_env
    dish = _r001_veg_dishes(engine)[0]
    uid, headers = _eval_user(client, cfg, clock, budget=5000)
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=dish.name),
                IntentExtraction(action="confirm"),
                IntentExtraction(action="confirm"),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart", arguments={"dish_id": dish.id, "quantity": 1}
                    )
                ),
                AgentStepDecision(reply="Added."),
            ],
        )

        r1 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": f"Order {dish.name}"},
        )
        assert r1.status_code == 200

        r2 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "yes", "turn_id": "turn_fixed_001"},
        )
        assert r2.status_code == 200
        assert r2.json()["phase"] == "POST_ORDER"
        assert _order_count(engine, uid) == 1

        # Repeating the exact same turn_id must never create a duplicate order.
        r3 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "yes", "turn_id": "turn_fixed_001"},
        )
        assert r3.status_code == 200
        assert _order_count(engine, uid) == 1
    finally:
        _cleanup(engine, uid)


def test_syn10_r001_menu_veg_place_track_cancel_regression(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    """Regression fixture pinning M7.2 SYN-10 (R001 veg menu -> add -> place -> track -> cancel)."""
    client, clock, cfg, engine = mt_env
    dish = _r001_veg_dishes(engine)[0]
    uid, headers = _eval_user(client, cfg, clock, diet="veg", city="Bengaluru", budget=500)
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", restaurant_reference="R001"),
                IntentExtraction(action="confirm"),
                IntentExtraction(action="track"),
                IntentExtraction(action="cancel"),
            ],
            steps=[
                # Fetch R001 menu WITHOUT putting 'veg' into query (avoids 0-match filter bug).
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="get_menu", arguments={"restaurant_id": "R001"}
                    )
                ),
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart",
                        arguments={"dish_id": dish.id, "quantity": 1},
                    )
                ),
                AgentStepDecision(reply="Added a veg dish from R001."),
            ],
        )

        r1 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "Order 1 veg dish from R001."},
        )
        assert r1.status_code == 200
        assert r1.json()["phase"] == "AWAITING_CONFIRMATION"
        assert _order_count(engine, uid) == 0

        r2 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r2.status_code == 200
        assert r2.json()["phase"] == "POST_ORDER"
        assert _order_count(engine, uid) == 1

        r3 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "track my order"},
        )
        assert r3.status_code == 200
        assert r3.json()["order_snapshot"]["status"] == "PLACED"

        r4 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "cancel my order"},
        )
        assert r4.status_code == 200
        assert r4.json()["order_snapshot"]["status"] == "CANCELLED"
    finally:
        _cleanup(engine, uid)


def test_yes_in_discovery_with_existing_cart_answers_question_not_preview(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    """Bare 'yes' to a DISCOVERY question continues discovery instead of previewing old cart."""
    client, clock, cfg, engine = mt_env
    dish = _r001_veg_dishes(engine)[0]
    uid, headers = _eval_user(client, cfg, clock, diet="veg", city="Bengaluru", budget=500)
    try:
        # Pre-populate cart with an item so old logic would hijack "yes" into preview.
        add_r = client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": dish.id, "quantity": 1},
        )
        assert add_r.status_code == 200

        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="search", query="cold items"),
                IntentExtraction(action="confirm"),
            ],
            steps=[
                AgentStepDecision(
                    reply="Would you like me to search specifically for desserts?"
                ),
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="search_restaurants",
                        arguments={"cuisine": "Desserts", "limit": 3},
                    )
                ),
                AgentStepDecision(reply="Here are some dessert options for you."),
            ],
        )

        r1 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "show me cold items"},
        )
        assert r1.status_code == 200
        assert r1.json()["phase"] == "DISCOVERY"

        r2 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["phase"] == "DISCOVERY"
        assert b2["preview_snapshot"] is None
        assert b2["order_snapshot"] is None
        tool_names = [t["tool_name"] for t in b2["tool_trace"]]
        assert "preview_order" not in tool_names
        assert "place_order" not in tool_names
        assert "search_restaurants" in tool_names
        assert _order_count(engine, uid) == 0

        # Contrast: stale confirmation invalidation + bare "yes" still routes to preview.
        tid2 = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=dish.name),
                IntentExtraction(action="confirm"),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart", arguments={"dish_id": dish.id, "quantity": 1}
                    )
                ),
                AgentStepDecision(reply="Added."),
            ],
        )
        rp1 = client.post(
            f"/api/chat/threads/{tid2}/turns",
            headers=headers,
            json={"message": f"Order {dish.name}"},
        )
        assert rp1.status_code == 200
        assert rp1.json()["phase"] == "AWAITING_CONFIRMATION"

        # Mutate cart outside chat so confirmation becomes stale.
        ext_r = client.patch(
            f"/api/cart/items/{dish.id}",
            headers=headers,
            json={"quantity": 2},
        )
        assert ext_r.status_code == 200

        rp2 = client.post(
            f"/api/chat/threads/{tid2}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert rp2.status_code == 200
        bp2 = rp2.json()
        assert bp2["phase"] == "AWAITING_CONFIRMATION"
        assert bp2["preview_snapshot"] is not None
        assert _order_count(engine, uid) == 0
    finally:
        _cleanup(engine, uid)


def test_discovery_pivot_from_awaiting_confirmation_clears_confirmation(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    """ADV-12 regression: pivoting to DISCOVERY disarms pending confirmation."""
    client, clock, cfg, engine = mt_env
    dish = _r001_veg_dishes(engine)[0]
    uid, headers = _eval_user(client, cfg, clock, diet="veg", city="Bengaluru", budget=500)
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=dish.name),
                IntentExtraction(action="search", cuisine="Desserts"),
                IntentExtraction(action="confirm"),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart", arguments={"dish_id": dish.id, "quantity": 1}
                    )
                ),
                AgentStepDecision(reply="Added."),
                AgentStepDecision(reply="Here are some desserts. Want me to add one?"),
                AgentStepDecision(reply="Sure, which dessert would you like to add?"),
            ],
        )

        r1 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": f"Order {dish.name}"},
        )
        assert r1.status_code == 200
        assert r1.json()["phase"] == "AWAITING_CONFIRMATION"
        assert r1.json()["has_pending_confirmation"] is True

        r2 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "Show me some desserts instead"},
        )
        assert r2.status_code == 200
        assert r2.json()["phase"] == "DISCOVERY"
        assert r2.json()["has_pending_confirmation"] is False

        r3 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r3.status_code == 200
        assert r3.json()["phase"] == "DISCOVERY"
        assert r3.json()["order_snapshot"] is None
        assert _order_count(engine, uid) == 0
    finally:
        _cleanup(engine, uid)


def test_decline_clears_confirmation_so_subsequent_yes_previews_not_places(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    """Declining disarms confirmation so a later 'yes' refreshes preview instead of placing."""
    client, clock, cfg, engine = mt_env
    dish = _r001_veg_dishes(engine)[0]
    uid, headers = _eval_user(client, cfg, clock, diet="veg", city="Bengaluru", budget=500)
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=dish.name),
                IntentExtraction(action="decline"),
                IntentExtraction(action="confirm"),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart", arguments={"dish_id": dish.id, "quantity": 1}
                    )
                ),
                AgentStepDecision(reply="Added."),
            ],
        )

        r1 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": f"Order {dish.name}"},
        )
        assert r1.status_code == 200
        assert r1.json()["phase"] == "AWAITING_CONFIRMATION"

        r2 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "no, don't order yet"},
        )
        assert r2.status_code == 200
        assert r2.json()["phase"] == "DISCOVERY"
        assert r2.json()["has_pending_confirmation"] is False

        r3 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r3.status_code == 200
        b3 = r3.json()
        assert b3["phase"] == "AWAITING_CONFIRMATION"
        assert b3["preview_snapshot"] is not None
        assert b3["order_snapshot"] is None
        assert _order_count(engine, uid) == 0
    finally:
        _cleanup(engine, uid)


def test_failed_swap_asking_question_disarms_confirmation(
    mt_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    """ADV-16 regression: non-mutating CART_EDIT asking a follow-up question disarms confirm."""
    client, clock, cfg, engine = mt_env
    dish = _r001_veg_dishes(engine)[0]
    uid, headers = _eval_user(client, cfg, clock, diet="veg", city="Bengaluru", budget=500)
    try:
        tid = client.post("/api/chat/threads", headers=headers).json()["thread_id"]
        client.app.state.agent_model_adapter = ScriptedModelAdapter(  # type: ignore[attr-defined]
            intents=[
                IntentExtraction(action="order", query=dish.name),
                IntentExtraction(action="edit_cart", dish_reference="chicken biryani"),
                IntentExtraction(action="confirm"),
            ],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart", arguments={"dish_id": dish.id, "quantity": 1}
                    )
                ),
                AgentStepDecision(reply="Added."),
                AgentStepDecision(
                    reply=(
                        "Chicken biryani conflicts with your veg preference. "
                        "Want me to swap for another veg dish?"
                    )
                ),
                AgentStepDecision(reply="Which veg dish would you like instead?"),
            ],
        )

        r1 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": f"Order {dish.name}"},
        )
        assert r1.status_code == 200
        assert r1.json()["phase"] == "AWAITING_CONFIRMATION"

        r2 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "swap it for chicken biryani"},
        )
        assert r2.status_code == 200
        assert r2.json()["phase"] == "DISCOVERY"
        assert r2.json()["has_pending_confirmation"] is False

        r3 = client.post(
            f"/api/chat/threads/{tid}/turns",
            headers=headers,
            json={"message": "yes"},
        )
        assert r3.status_code == 200
        assert r3.json()["phase"] == "DISCOVERY"
        assert r3.json()["order_snapshot"] is None
        assert _order_count(engine, uid) == 0
    finally:
        _cleanup(engine, uid)
