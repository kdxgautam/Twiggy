"""Tests for latency optimizations: fast-path intent, compact payloads, live SSE."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from app.agent.intent import IntentExtraction, MergedIntent, merge_intent, try_fast_path_intent
from app.agent.llm import (
    AgentStepDecision,
    FallbackModelAdapter,
    ScriptedModelAdapter,
    _compact_observation,
    _compact_tools,
    _detect_response_language,
    _normalize_intent_payload,
    _parse_step_decision,
)
from app.agent.workflow import _format_conflict_summary, _format_preview_reply
from app.clock import FakeClock
from app.config import Settings
from app.db.models import (
    AgentThread,
    AuditEvent,
    Cart,
    CheckoutConfirmation,
    IdempotencyRecord,
    Order,
    User,
)
from app.main import create_app


def test_fast_path_intent_handles_unambiguous_turns_and_blocks_mixed_edits() -> None:
    c1 = try_fast_path_intent("Yes!", phase="AWAITING_CONFIRMATION")
    assert c1 is not None and c1.action == "confirm"

    c2 = try_fast_path_intent("haan kar do", phase="AWAITING_CONFIRMATION")
    assert c2 is not None and c2.action == "confirm"

    hv = try_fast_path_intent("yes", phase="AWAITING_HIGH_VALUE_APPROVAL")
    assert hv is not None and hv.action == "approve_high_value"

    hv2 = try_fast_path_intent(
        "yes, I approve this high-value order", phase="AWAITING_HIGH_VALUE_APPROVAL"
    )
    assert hv2 is not None and hv2.action == "approve_high_value"

    dec = try_fast_path_intent("don't order yet", phase="AWAITING_CONFIRMATION")
    assert dec is not None and dec.action == "decline"

    tr = try_fast_path_intent("track my order", phase="POST_ORDER")
    assert tr is not None and tr.action == "track"

    cn = try_fast_path_intent("cancel my order", phase="POST_ORDER")
    assert cn is not None and cn.action == "cancel"

    qty = try_fast_path_intent("make it two", phase="AWAITING_CONFIRMATION")
    assert qty is not None and qty.action == "edit_cart" and qty.quantity == 2

    qty_stt = try_fast_path_intent("actually make it too", phase="AWAITING_CONFIRMATION")
    assert qty_stt is not None and qty_stt.action == "edit_cart" and qty_stt.quantity == 2

    qty_pls = try_fast_path_intent("please make it 3", phase="AWAITING_CONFIRMATION")
    assert qty_pls is not None and qty_pls.action == "edit_cart" and qty_pls.quantity == 3

    vg = try_fast_path_intent("something nice", phase="INTAKE")
    assert vg is not None and vg.action == "unknown"

    # Safety: mixed confirm+edit MUST NEVER hit fast-path confirm!
    assert try_fast_path_intent("yes, but make it two", phase="AWAITING_CONFIRMATION") is None
    assert try_fast_path_intent("haan par 2 kar do", phase="AWAITING_CONFIRMATION") is None
    assert try_fast_path_intent("yes, add veg thali too", phase="AWAITING_CONFIRMATION") is None
    assert try_fast_path_intent("spicy veg under 300", phase="DISCOVERY") is None

    # Deterministic order / search fast-paths (zero LLM calls)
    ord_fast = try_fast_path_intent(
        "order something spicy under 400 that arrives in 45 minutes", phase="INTAKE"
    )
    assert ord_fast is not None
    assert ord_fast.action == "order"
    assert ord_fast.spice_min == 3
    assert ord_fast.max_total_inr == 400
    assert ord_fast.max_eta_minutes == 45
    assert ord_fast.query is None

    ord_dish = try_fast_path_intent("order chicken biryani", phase="INTAKE")
    assert (
        ord_dish is not None
        and ord_dish.action == "order"
        and ord_dish.query == "chicken biryani"
    )

    srch_fast = try_fast_path_intent("Find a veg dish under INR 300", phase="INTAKE")
    assert srch_fast is not None and srch_fast.action == "search" and srch_fast.diet == "veg"
    assert srch_fast.max_total_inr == 300

    # Allergen / Hinglish / restaurant-specific prompts still go to LLM
    assert try_fast_path_intent("order peanut free paneer", phase="INTAKE") is None
    assert (
        try_fast_path_intent("bhai koi achha paneer dish batao 400 ke andar", phase="INTAKE")
        is None
    )

    # Time-of-day & weather prompts trigger suggest_time_of_day, while bare vague prompts clarify
    tw1 = try_fast_path_intent("suggest something for this weather", phase="INTAKE")
    assert tw1 is not None and tw1.action == "search"
    assert "time_of_day_weather" in tw1.soft_preferences

    tw2 = try_fast_path_intent("what should I eat tonight?", phase="INTAKE")
    assert tw2 is not None and tw2.action == "search"
    assert "time_of_day_weather" in tw2.soft_preferences

    vague_sugg = try_fast_path_intent("suggest me something", phase="INTAKE")
    assert vague_sugg is not None and vague_sugg.action == "unknown"

    sweet = try_fast_path_intent("something sweet", phase="CLARIFY")
    assert sweet is not None and sweet.action == "search" and sweet.cuisine == "Desserts"
    assert sweet.query is None

    sweet2 = try_fast_path_intent("do we have something sweet", phase="DISCOVERY")
    assert sweet2 is not None and sweet2.action == "search" and sweet2.cuisine == "Desserts"

    # Single-turn time_of_day_weather trigger must not stick into subsequent turns.
    prev_tw = MergedIntent(action="search", soft_preferences=["time_of_day_weather"])
    merged_next = merge_intent(
        prev_tw,
        IntentExtraction(action="search", cuisine="Desserts"),
        profile_diet="veg",
        profile_allergens=[],
        profile_unsupported_allergens=[],
    )
    assert "time_of_day_weather" not in merged_next.soft_preferences
    assert merged_next.cuisine == "Desserts"


def test_detect_response_language_enforces_english_vs_hinglish() -> None:
    assert _detect_response_language("do we have something sweet") == "English"
    assert _detect_response_language("order paneer butter masala") == "English"
    assert _detect_response_language("bhai koi achha paneer dish batao 400 ke andar") == "Hinglish"
    assert _detect_response_language("haan kar do") == "Hinglish"


def test_compact_tools_and_observations_preserve_essential_fields() -> None:
    tools = [
        {
            "name": "search_restaurants",
            "description": "A very long verbose description " * 20,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "long desc"},
                    "max_price_inr": {"type": "integer", "description": "long desc"},
                },
                "required": [],
            },
        }
    ]
    comp_tools = _compact_tools(tools)
    assert comp_tools == [
        {"name": "search_restaurants", "params": ["query", "max_price_inr"], "required": []}
    ]

    obs = {
        "tool": "search_restaurants",
        "is_error": False,
        "result": {
            "total_count": 1,
            "allergen_disclaimer": "very long disclaimer " * 10,
            "results": [
                {
                    "restaurant_id": "R001",
                    "name": "Test Rest",
                    "cuisine": "North Indian",
                    "rating": 4.5,
                    "estimated_eta_minutes": 25,
                    "min_price_inr": 150,
                    "recommendation_reasons": ["HIGH_RATING", "FAST_ETA"],
                    "top_dishes": [
                        {
                            "id": "D0001",
                            "name": "Dal Tadka",
                            "price_inr": 150,
                            "veg_type": "veg",
                            "jain_friendly": True,
                            "spice_level": 2,
                            "allergens": ["dairy"],
                            "estimated_eta_minutes": 20,
                        }
                    ],
                }
            ],
        },
    }
    comp = _compact_observation(obs)
    assert comp["result"]["results"][0]["restaurant_id"] == "R001"
    dish = comp["result"]["results"][0]["top_dishes"][0]
    assert dish["dish_id"] == "D0001"
    assert dish["price_inr"] == 150
    assert dish["allergens"] == ["dairy"]
    assert dish["eta"] == 20
    assert "allergen_disclaimer" not in comp["result"]

    menu_obs = {
        "tool": "get_menu",
        "is_error": False,
        "result": {
            "restaurant": {
                "id": "R001",
                "name": "Test Rest",
                "cuisine": "North Indian",
                "is_open": True,
            },
            "dishes": [
                {
                    "id": "D0002",
                    "name": "Paneer Tikka",
                    "price_inr": 250,
                    "veg_type": "veg",
                    "jain_friendly": False,
                    "spice_level": 3,
                    "allergens": ["dairy"],
                    "estimated_eta_minutes": 22,
                }
            ],
            "total_count": 1,
        },
    }
    comp_menu = _compact_observation(menu_obs)
    assert comp_menu["result"]["restaurant"]["restaurant_id"] == "R001"
    menu_dish = comp_menu["result"]["items"][0]
    assert menu_dish["dish_id"] == "D0002"
    assert menu_dish["eta"] == 22


def test_conflict_and_preview_replies_are_structured_and_concise() -> None:
    zero = {
        "hard_constraints_preserved": {
            "city": "Delhi",
            "effective_diet": "veg",
            "effective_excluded_allergens": ["egg", "gluten"],
        },
        "negotiable_alternatives": [
            {
                "relaxation": "RELAX_QUERY",
                "matching_dish_count": 38,
                "sample_dishes": [
                    {"dish_name": "Chilli Paneer", "price_inr": 184.0},
                    {
                        "dish_name": "Fruit Custard",
                        "restaurant_name": "Sweet Co 111",
                        "price_inr": 100.0,
                    },
                    {"dish_name": "Kadai Paneer", "price_inr": 272.5},
                ],
            }
        ],
    }
    msg = _format_conflict_summary(zero)
    assert "dietary and allergen" in msg.lower()
    assert "relaxing query" not in msg.lower()
    assert "open restaurants only" not in msg.lower()
    assert "- **Chilli Paneer** — ₹184" in msg
    assert "- **Fruit Custard** — ₹100 · Sweet Co 111" in msg
    assert "- **Kadai Paneer** — ₹272.50" in msg
    assert "{" not in msg

    desert_intent = try_fast_path_intent("show me whats in desert", phase="DISCOVERY")
    assert desert_intent is not None
    assert desert_intent.action == "search"
    assert desert_intent.cuisine == "Desserts"
    assert desert_intent.query is None

    desserts_budget = try_fast_path_intent("show me desserts under 200", phase="DISCOVERY")
    assert desserts_budget is not None
    assert desserts_budget.action == "search"
    assert desserts_budget.cuisine == "Desserts"
    assert desserts_budget.max_total_inr == 200
    assert desserts_budget.query is None

    biryani_order = try_fast_path_intent("order chicken biryani under 350", phase="DISCOVERY")
    assert biryani_order is not None
    assert biryani_order.action == "order"
    assert biryani_order.cuisine is None
    assert biryani_order.query == "chicken biryani"
    assert biryani_order.max_total_inr == 350

    preview_msg = _format_preview_reply(
        {
            "restaurant": {"name": "Spice Kitchen"},
            "items": [{"name": "Dal Makhani", "quantity": 1}],
            "pricing": {"total_inr": 272.0},
            "eta": {"estimated_eta_minutes": 17},
            "requires_high_value_approval": False,
        }
    )
    assert "**Order preview — Spice Kitchen**" in preview_msg
    assert "- 1× Dal Makhani" in preview_msg
    assert "₹272" in preview_msg
    assert "17 min" in preview_msg


def test_openai_compat_helpers_and_fallback_adapter() -> None:
    norm = _normalize_intent_payload(
        {
            "action": "recommend",
            "query": "paneer",
            "excluded_allergens": None,
            "hard_constraints": None,
            "is_mixed_confirm_and_edit": None,
        }
    )
    parsed = IntentExtraction.model_validate(norm)
    assert parsed.action == "search"
    assert parsed.query == "paneer"
    assert parsed.excluded_allergens == []
    assert parsed.is_mixed_confirm_and_edit is False

    step = _parse_step_decision(
        '```json\n{"thought_summary":"pick top","tool_name":"add_to_cart",'
        '"tool_arguments":{"dish_id":"D001","quantity":1},"reply":null}\n```'
    )
    assert step.tool_name == "add_to_cart"
    assert '"D001"' in step.tool_arguments_json

    class _FailingAdapter:
        model_id = "primary-fast"

        def extract_intent(self, **_: object) -> tuple[IntentExtraction, object]:
            raise RuntimeError("boom")

        def plan_next_step(self, **_: object) -> AgentStepDecision:
            raise RuntimeError("boom")

    fallback = ScriptedModelAdapter(
        intents=[IntentExtraction(action="order", query="dosa")],
        steps=[AgentStepDecision(reply="Fallback reply")],
        model_id="fallback-gemini",
    )
    router = FallbackModelAdapter(primary=_FailingAdapter(), fallback=fallback)  # type: ignore[arg-type]
    intent, _ = router.extract_intent(
        user_message="order dosa", profile={}, previous_intent=None
    )
    assert intent.action == "order" and intent.query == "dosa"
    dec = router.plan_next_step(
        user_message="order dosa",
        intent=MergedIntent(action="order"),
        profile={},
        allowed_tools=[],
        observations=[],
    )
    assert dec.reply == "Fallback reply"


def test_live_sse_streaming_endpoint_emits_events(
    migrated_engine: Engine, test_settings: Settings
) -> None:
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, tzinfo=UTC))
    adapter = ScriptedModelAdapter(intents=[IntentExtraction(action="unknown")])
    app = create_app(settings=test_settings, clock=clock, model_adapter=adapter)
    uid: uuid.UUID | None = None
    try:
        with TestClient(app) as client:
            tok_resp = client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
            )
            assert tok_resp.status_code == 200
            token = tok_resp.json()["token"]
            headers = {"Authorization": f"Bearer {token}"}
            prof = client.get("/api/profile", headers=headers).json()
            uid = uuid.UUID(prof["user_id"])

            thr = client.post("/api/chat/threads", headers=headers).json()
            tid = thr["thread_id"]
            with client.stream(
                "POST",
                f"/api/chat/threads/{tid}/turns",
                headers=headers,
                json={"message": "something nice", "stream": True},
            ) as resp:
                assert resp.status_code == 200
                assert "text/event-stream" in resp.headers["content-type"]
                body = "".join(resp.iter_text())
            assert "event: tool_start" in body
            assert "event: tool_end" in body
            assert "event: message_delta" in body
            assert "event: done" in body
    finally:
        if uid is not None:
            with Session(migrated_engine) as s, s.begin():
                s.execute(delete(Order).where(Order.user_id == uid))
                s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == uid))
                s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
                s.execute(delete(Cart).where(Cart.user_id == uid))
                s.execute(delete(AgentThread).where(AgentThread.user_id == uid))
                s.execute(delete(AuditEvent).where(AuditEvent.user_id == uid))
                s.execute(delete(User).where(User.id == uid))
