"""Stage 5.1 tests: intent merge, MCPToolBridge, and BaselineAgent guards."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, and_, delete, exists, select
from sqlalchemy.orm import Session

from app.agent.baseline import BaselineAgent
from app.agent.intent import IntentExtraction, merge_intent
from app.agent.llm import (
    AgentStepDecision,
    GeminiModelAdapter,
    ScriptedModelAdapter,
    ToolCallProposal,
)
from app.agent.mcp_bridge import MCPToolBridge
from app.auth.security import Principal, decode_access_token
from app.clock import FakeClock
from app.config import Settings
from app.db.models import AuditEvent, Cart, CheckoutConfirmation, Dish, DishAllergen, User
from app.errors import AppError
from app.main import create_app


@pytest.fixture(scope="module")
def seeded_engine_m51(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture()
def agent_env(
    seeded_engine_m51: Engine, test_settings: Settings
) -> Iterator[tuple[TestClient, MCPToolBridge, FakeClock, Settings, Engine]]:
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-5-1-key-at-least-32-bytes-long",
        jwt_issuer="twiggy-genie-test",
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock)
    bridge = MCPToolBridge(app.state.mcp_server)
    with TestClient(app) as tc:
        yield tc, bridge, clock, cfg, seeded_engine_m51


def _cleanup(engine: Engine, *user_ids: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        for uid in user_ids:
            s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
            s.execute(delete(Cart).where(Cart.user_id == uid))
            s.execute(delete(AuditEvent).where(AuditEvent.user_id == uid))
            s.execute(delete(User).where(User.id == uid))


def _eval_principal(
    client: TestClient,
    cfg: Settings,
    clock: FakeClock,
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
) -> Principal:
    r = client.post(
        "/api/eval/token",
        json={"diet": diet, "allergens": allergens or [], "city": city},
    )
    assert r.status_code == 200
    return decode_access_token(r.json()["token"], settings=cfg, clock=clock)


def _pick_dishes(engine: Engine) -> dict[str, Dish]:
    with Session(engine) as s:
        veg = s.execute(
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
        peanut = s.execute(
            select(Dish)
            .join(DishAllergen, DishAllergen.dish_id == Dish.id)
            .where(
                Dish.restaurant_id == "R001",
                Dish.veg_type == "veg",
                DishAllergen.allergen == "peanut",
            )
            .limit(1)
        ).scalar_one()
        closed = s.execute(
            select(Dish).where(Dish.restaurant_id == "R013", Dish.veg_type == "veg").limit(1)
        ).scalar_one()
        return {"veg": veg, "peanut": peanut, "closed": closed}


def test_merge_intent_preserves_constraints_and_never_weakens_profile() -> None:
    turn1 = IntentExtraction(
        action="search",
        diet="nonveg",  # Must NOT weaken veg profile
        excluded_allergens=["dairy"],
        max_total_inr=300,
        max_eta_minutes=30,
        spice_min=4,
    )
    m1 = merge_intent(
        None,
        turn1,
        profile_diet="veg",
        profile_allergens=["peanut"],
        profile_unsupported_allergens=[],
    )
    assert m1.effective_diet == "veg"
    assert m1.provenance["diet"] == "profile"
    assert m1.excluded_allergens == ["dairy", "peanut"]
    assert m1.max_total_inr == 300
    assert m1.max_eta_minutes == 30
    assert m1.spice_min == 4

    # Follow-up edit preserves prior constraints and tightens diet to jain.
    turn2 = IntentExtraction(
        action="confirm",
        is_mixed_confirm_and_edit=True,
        diet="jain",
        quantity=2,
    )
    m2 = merge_intent(
        m1,
        turn2,
        profile_diet="veg",
        profile_allergens=["peanut"],
        profile_unsupported_allergens=[],
    )
    assert m2.action == "edit_cart"  # Mixed confirm+edit is never confirmation.
    assert m2.effective_diet == "jain"
    assert m2.provenance["diet"] == "current_turn"
    assert m2.excluded_allergens == ["dairy", "peanut"]
    assert m2.max_total_inr == 300
    assert m2.quantity == 2


def test_gemini_adapter_requires_api_key() -> None:
    with pytest.raises(AppError) as exc:
        GeminiModelAdapter(api_key=None)
    assert exc.value.code == "VALIDATION_ERROR"


def test_gemini_adapter_vertex_requires_project() -> None:
    with pytest.raises(AppError) as exc:
        GeminiModelAdapter(use_vertexai=True, project=None)
    assert exc.value.code == "VALIDATION_ERROR"


async def test_mcp_bridge_executes_real_mcp_tools_and_preserves_errors(
    agent_env: tuple[TestClient, MCPToolBridge, FakeClock, Settings, Engine],
) -> None:
    client, bridge, clock, cfg, engine = agent_env
    dishes = _pick_dishes(engine)
    principal = _eval_principal(client, cfg, clock, diet="veg", allergens=["peanut"])
    try:
        err, prof, trace = await bridge.call_tool(principal, "get_profile", {})
        assert not err and prof["diet"] == "veg" and trace.tool_name == "get_profile"

        err, sr, _ = await bridge.call_tool(
            principal, "search_restaurants", {"max_price_inr": 350, "limit": 3}
        )
        assert not err and sr["total_count"] >= 1
        assert all("description" not in r for r in sr["results"])

        err, alg, alg_trace = await bridge.call_tool(
            principal, "add_to_cart", {"dish_id": dishes["peanut"].id}
        )
        assert err and alg["error"]["code"] == "ALLERGEN_CONFLICT"
        assert alg_trace.is_error and alg_trace.error_code == "ALLERGEN_CONFLICT"

        err, cls, cls_trace = await bridge.call_tool(
            principal, "add_to_cart", {"dish_id": dishes["closed"].id}
        )
        assert err and cls["error"]["code"] == "RESTAURANT_CLOSED"
        assert cls_trace.error_code == "RESTAURANT_CLOSED"
    finally:
        _cleanup(engine, principal.user_id)


async def test_baseline_agent_discovery_add_preview_and_safety_guards(
    agent_env: tuple[TestClient, MCPToolBridge, FakeClock, Settings, Engine],
) -> None:
    client, bridge, clock, cfg, engine = agent_env
    dishes = _pick_dishes(engine)
    p1 = _eval_principal(client, cfg, clock, diet="veg", allergens=["peanut"])
    p2 = _eval_principal(client, cfg, clock, diet="veg", allergens=["peanut"])
    p3 = _eval_principal(client, cfg, clock, diet="veg", allergens=["peanut"])
    try:
        # 1. Happy path: search -> add_to_cart -> preview_order -> reply
        m_ok = ScriptedModelAdapter(
            intents=[IntentExtraction(action="order", max_price_inr=350)],
            steps=[
                AgentStepDecision(
                    thought_summary="internal-secret-thought",
                    tool_call=ToolCallProposal(
                        tool_name="search_restaurants", arguments={"max_price_inr": 350, "limit": 3}
                    ),
                ),
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart", arguments={"dish_id": dishes["veg"].id}
                    ),
                ),
                AgentStepDecision(tool_call=ToolCallProposal(tool_name="preview_order")),
                AgentStepDecision(reply="Added to cart and prepared your order preview."),
            ],
        )
        agent_ok = BaselineAgent(mcp_bridge=bridge, model_adapter=m_ok)
        res = await agent_ok.run_turn(principal=p1, user_message="Order veg food under 350")
        assert res.stopped_reason == "COMPLETED"
        assert res.cart_snapshot is not None
        assert res.preview_snapshot is not None
        assert "internal-secret-thought" not in res.reply
        assert [t.tool_name for t in res.tool_trace] == [
            "get_profile",
            "search_restaurants",
            "add_to_cart",
            "preview_order",
        ]

        # 2. Attempted unconfirmed place_order blocked cleanly.
        m_block = ScriptedModelAdapter(
            intents=[IntentExtraction(action="order")],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="place_order", arguments={"confirmation_id": "conf_fake"}
                    )
                )
            ],
        )
        res_blk = await BaselineAgent(mcp_bridge=bridge, model_adapter=m_block).run_turn(
            principal=p2, user_message="Order immediately"
        )
        assert res_blk.stopped_reason == "CONSENT_REQUIRED_BLOCK"
        assert res_blk.tool_trace[-1].error_code == "CONSENT_REQUIRED"

        # 3. Repeated identical policy error halts cleanly via REPEATED_ERROR_GUARD.
        m_rep = ScriptedModelAdapter(
            intents=[IntentExtraction(action="order")],
            steps=[
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart", arguments={"dish_id": dishes["peanut"].id}
                    )
                ),
                AgentStepDecision(
                    tool_call=ToolCallProposal(
                        tool_name="add_to_cart", arguments={"dish_id": dishes["peanut"].id}
                    )
                ),
            ],
        )
        res_rep = await BaselineAgent(
            mcp_bridge=bridge, model_adapter=m_rep, max_repeated_errors=2
        ).run_turn(principal=p2, user_message="Add peanut dish")
        assert res_rep.stopped_reason == "REPEATED_ERROR_GUARD"

        # 4. Runaway tool loop halts cleanly at max_tool_calls.
        m_loop = ScriptedModelAdapter(
            intents=[IntentExtraction(action="search")],
            steps=[
                AgentStepDecision(tool_call=ToolCallProposal(tool_name="view_cart"))
                for _ in range(5)
            ],
        )
        res_loop = await BaselineAgent(
            mcp_bridge=bridge, model_adapter=m_loop, max_tool_calls=3
        ).run_turn(principal=p3, user_message="Keep checking cart")
        assert res_loop.stopped_reason == "MAX_TOOL_CALLS_REACHED"
    finally:
        _cleanup(engine, p1.user_id, p2.user_id, p3.user_id)
