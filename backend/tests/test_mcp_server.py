"""Stage 4.1 tests: authenticated Streamable HTTP MCP server at /mcp."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, and_, delete, exists, select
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
    User,
)
from app.main import create_app

MANDATORY_8 = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}
EXTENDED_6 = {
    "update_cart_item",
    "remove_from_cart",
    "replace_cart_item",
    "clear_cart",
    "get_profile",
    "approve_high_value_order",
}
PREFERENCE_3 = {
    "get_preference_memory",
    "suggest_usual_order",
    "clear_preference_memory",
    "suggest_time_of_day",
}
ALL_14 = MANDATORY_8 | EXTENDED_6 | PREFERENCE_3


@pytest.fixture(scope="module")
def seeded_engine_m41(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture()
def mcp_env(
    seeded_engine_m41: Engine, test_settings: Settings
) -> Iterator[tuple[TestClient, FakeClock, Settings, Engine]]:
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-4-1-key-at-least-32-bytes-long",
        jwt_issuer="twiggy-genie-test",
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock)
    with TestClient(app) as tc:
        yield tc, clock, cfg, seeded_engine_m41


def _cleanup(engine: Engine, *user_ids: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        for uid in user_ids:
            s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == uid))
            s.execute(delete(Order).where(Order.user_id == uid))
            s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
            s.execute(delete(Cart).where(Cart.user_id == uid))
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
) -> tuple[str, uuid.UUID]:
    r = client.post(
        "/api/eval/token",
        json={"diet": diet, "allergens": allergens or [], "city": city},
    )
    assert r.status_code == 200
    tok = r.json()["token"]
    return tok, decode_access_token(tok, settings=cfg, clock=clock).user_id


def _mcp_rpc(
    client: TestClient,
    token: str,
    method: str,
    params: dict[str, Any] | None = None,
    req_id: int = 1,
) -> dict[str, Any]:
    resp = client.post(
        "/mcp",
        follow_redirects=False,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        json={
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params or {},
        },
    )
    assert resp.status_code == 200, f"Unexpected status {resp.status_code}: {resp.text}"
    return resp.json()  # type: ignore[no-any-return]


def _call_tool(
    client: TestClient, token: str, name: str, arguments: dict[str, Any] | None = None
) -> tuple[bool, dict[str, Any]]:
    rpc = _mcp_rpc(
        client,
        token,
        "tools/call",
        {"name": name, "arguments": arguments or {}},
    )
    assert "result" in rpc, rpc
    result = rpc["result"]
    is_error = bool(result.get("isError", False))
    structured = result.get("structuredContent")
    if structured is not None:
        return is_error, dict(structured)
    text_body = result["content"][0]["text"]
    return is_error, dict(json.loads(text_body))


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
            .order_by(Dish.price_paise.desc(), Dish.id.asc())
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
        nonveg = s.execute(
            select(Dish).where(Dish.restaurant_id == "R001", Dish.veg_type == "nonveg").limit(1)
        ).scalar_one()
        closed = s.execute(
            select(Dish).where(Dish.restaurant_id == "R013", Dish.veg_type == "veg").limit(1)
        ).scalar_one()
        return {"veg": veg, "peanut": peanut, "nonveg": nonveg, "closed": closed}


def test_mcp_auth_and_no_redirect(
    mcp_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = mcp_env
    tok, uid = _eval_user(client, cfg, clock)
    try:
        # Missing auth -> 401
        r_no_auth = client.post(
            "/mcp",
            follow_redirects=False,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r_no_auth.status_code == 401
        assert r_no_auth.json()["error"]["code"] == "UNAUTHENTICATED"

        # Invalid token -> 401
        r_bad = client.post(
            "/mcp",
            follow_redirects=False,
            headers={"Authorization": "Bearer bogus"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r_bad.status_code == 401

        # Valid token on exact /mcp -> 200 (no 307 redirect!)
        init_res = _mcp_rpc(
            client,
            tok,
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest-client", "version": "1.0"},
            },
        )
        assert init_res["result"]["serverInfo"]["name"] == "twiggy-genie"
    finally:
        _cleanup(engine, uid)


def test_mcp_tools_list_schemas_and_annotations(
    mcp_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = mcp_env
    tok, uid = _eval_user(client, cfg, clock)
    try:
        resp = _mcp_rpc(client, tok, "tools/list")
        tools = {t["name"]: t for t in resp["result"]["tools"]}
        assert set(tools.keys()) == ALL_14

        # Zero tools may accept a user_id parameter, and every tool advertises outputSchema.
        for name, tool in tools.items():
            props = tool.get("inputSchema", {}).get("properties", {})
            assert "user_id" not in props, f"Tool {name} must not expose user_id"
            output_schema = tool.get("outputSchema")
            assert isinstance(output_schema, dict) and output_schema, (
                f"Tool {name} must advertise a non-empty outputSchema"
            )
            assert output_schema.get("type") == "object", (
                f"Tool {name} outputSchema must have type 'object'"
            )
            out_props = output_schema.get("properties")
            assert isinstance(out_props, dict) and len(out_props) > 0, (
                f"Tool {name} outputSchema must declare properties"
            )

        # Verify read-only and destructive annotations.
        for ro in ("search_restaurants", "get_menu", "view_cart", "track_order", "get_profile"):
            assert tools[ro]["annotations"]["readOnlyHint"] is True
            assert tools[ro]["annotations"]["destructiveHint"] is False
        for des in (
            "place_order",
            "cancel_order",
            "approve_high_value_order",
            "remove_from_cart",
            "clear_cart",
        ):
            assert tools[des]["annotations"]["destructiveHint"] is True
    finally:
        _cleanup(engine, uid)


def test_mcp_end_to_end_flow_high_value_and_policy_errors(
    mcp_env: tuple[TestClient, FakeClock, Settings, Engine],
) -> None:
    client, clock, cfg, engine = mcp_env
    dishes = _pick_dishes(engine)
    tok, uid = _eval_user(client, cfg, clock, diet="veg", allergens=["peanut"])
    try:
        # Profile read
        err, prof = _call_tool(client, tok, "get_profile")
        assert not err and prof["diet"] == "veg" and prof["canonical_allergens"] == ["peanut"]

        # Search omits descriptions
        err, sr = _call_tool(
            client, tok, "search_restaurants", {"max_price_inr": 350, "limit": 5}
        )
        assert not err and sr["total_count"] >= 1
        for r in sr["results"]:
            assert "description" not in r

        # Menu omits descriptions (check injected R007)
        err, m007 = _call_tool(client, tok, "get_menu", {"restaurant_id": "R007"})
        assert not err and "description" not in m007["restaurant"]

        # Policy errors return structured isError=True payloads
        err, alg_err = _call_tool(client, tok, "add_to_cart", {"dish_id": dishes["peanut"].id})
        assert err and alg_err["error"]["code"] == "ALLERGEN_CONFLICT"

        err, diet_err = _call_tool(client, tok, "add_to_cart", {"dish_id": dishes["nonveg"].id})
        assert err and diet_err["error"]["code"] == "DIET_CONFLICT"

        err, cls_err = _call_tool(client, tok, "add_to_cart", {"dish_id": dishes["closed"].id})
        assert err and cls_err["error"]["code"] == "RESTAURANT_CLOSED"

        # Normal ordering flow through MCP tools
        err, cart = _call_tool(
            client, tok, "add_to_cart", {"dish_id": dishes["veg"].id, "quantity": 1}
        )
        assert not err and cart["items"][0]["quantity"] == 1

        err, cart = _call_tool(
            client, tok, "update_cart_item", {"dish_id": dishes["veg"].id, "quantity": 2}
        )
        assert not err and cart["items"][0]["quantity"] == 2

        err, prev = _call_tool(client, tok, "preview_order")
        assert not err and prev["requires_high_value_approval"] is False

        err, ord_res = _call_tool(
            client, tok, "place_order", {"confirmation_id": prev["confirmation_id"]}
        )
        assert not err and ord_res["status"] == "PLACED"
        oid = ord_res["order_id"]

        err, trk = _call_tool(client, tok, "track_order", {"order_id": oid})
        assert not err and trk["status"] == "PLACED"

        err, cnl = _call_tool(client, tok, "cancel_order", {"order_id": oid, "reason": "MCP test"})
        assert not err and cnl["status"] == "CANCELLED"

        # High-value >INR 2,000 gate through MCP tools
        hv_qty = 1
        while dishes["veg"].price_paise * hv_qty <= 200_000:
            hv_qty += 1
        err, _ = _call_tool(
            client, tok, "add_to_cart", {"dish_id": dishes["veg"].id, "quantity": hv_qty}
        )
        assert not err
        err, hv_prev = _call_tool(client, tok, "preview_order")
        assert not err and hv_prev["requires_high_value_approval"] is True

        err, blk = _call_tool(
            client, tok, "place_order", {"confirmation_id": hv_prev["confirmation_id"]}
        )
        assert err and blk["error"]["code"] == "HIGH_VALUE_APPROVAL_REQUIRED"

        err, appr = _call_tool(
            client,
            tok,
            "approve_high_value_order",
            {
                "confirmation_id": hv_prev["confirmation_id"],
                "acknowledged_total_inr": hv_prev["pricing"]["total_inr"],
            },
        )
        assert not err and appr["status"] == "HIGH_VALUE_APPROVED"

        err, hv_ord = _call_tool(
            client, tok, "place_order", {"confirmation_id": hv_prev["confirmation_id"]}
        )
        assert not err and hv_ord["status"] == "PLACED"
    finally:
        _cleanup(engine, uid)
