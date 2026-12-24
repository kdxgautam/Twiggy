"""Stage 4.2 live TCP integration proof using official mcp Streamable HTTP client."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, and_, delete, exists, func, select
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

ALL_14_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
    "update_cart_item",
    "remove_from_cart",
    "replace_cart_item",
    "clear_cart",
    "get_profile",
    "approve_high_value_order",
    "get_preference_memory",
    "suggest_usual_order",
    "clear_preference_memory",
    "suggest_time_of_day",
}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _cleanup(engine: Engine, *user_ids: uuid.UUID) -> None:
    with Session(engine) as s, s.begin():
        for uid in user_ids:
            s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == uid))
            s.execute(delete(Order).where(Order.user_id == uid))
            s.execute(delete(CheckoutConfirmation).where(CheckoutConfirmation.user_id == uid))
            s.execute(delete(Cart).where(Cart.user_id == uid))
            s.execute(delete(AuditEvent).where(AuditEvent.user_id == uid))
            s.execute(delete(User).where(User.id == uid))


@pytest.fixture(scope="module")
def seeded_engine_m42(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    return migrated_engine


@pytest.fixture(scope="module")
def live_server(
    seeded_engine_m42: Engine, test_settings: Settings
) -> Iterator[tuple[str, FakeClock, Settings, Engine]]:
    port = _find_free_port()
    clock = FakeClock(datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC))
    cfg = Settings(
        database_url=test_settings.database_url,
        database_url_test=test_settings.database_url_test,
        jwt_secret_key="test-secret-stage-4-2-live-tcp-key-at-least-32-bytes",
        jwt_issuer="twiggy-genie-test",
        availability_mode="challenge",
    )
    app = create_app(settings=cfg, clock=clock)
    uv_cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(uv_cfg)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{base_url}/ready", timeout=1.0)
            if r.status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    else:
        server.should_exit = True
        thread.join(timeout=5.0)
        raise RuntimeError("Live uvicorn test server did not become ready in time.")

    try:
        yield base_url, clock, cfg, seeded_engine_m42
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


@asynccontextmanager
async def _mcp_session(base_url: str, token: str) -> AsyncIterator[ClientSession]:
    async with (
        httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=15.0,
            follow_redirects=False,
        ) as http_client,
        streamable_http_client(f"{base_url}/mcp", http_client=http_client) as (
            read_stream,
            write_stream,
            _get_session_id,
        ),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()
        yield session


def _extract_result(res: Any) -> tuple[bool, dict[str, Any]]:
    is_err = bool(res.isError)
    if res.structuredContent is not None:
        return is_err, dict(res.structuredContent)
    return is_err, dict(json.loads(res.content[0].text))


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
        closed = s.execute(
            select(Dish).where(Dish.restaurant_id == "R013", Dish.veg_type == "veg").limit(1)
        ).scalar_one()
        return {"veg": veg, "peanut": peanut, "closed": closed}


async def test_live_http_mcp_contract_isolation_replay_and_concurrency(
    live_server: tuple[str, FakeClock, Settings, Engine],
) -> None:
    base_url, clock, cfg, engine = live_server
    dishes = _pick_dishes(engine)

    # 1. Invalid / missing auth rejected over live TCP without 307 redirect.
    async with httpx.AsyncClient(follow_redirects=False, timeout=5.0) as raw_client:
        r_missing = await raw_client.post(
            f"{base_url}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r_missing.status_code == 401
        assert r_missing.json()["error"]["code"] == "UNAUTHENTICATED"

        r_invalid = await raw_client.post(
            f"{base_url}/mcp",
            headers={"Authorization": "Bearer invalid-token"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r_invalid.status_code == 401

        # Create isolated User A and User B via mandatory POST /api/eval/token contract.
        ra = await raw_client.post(
            f"{base_url}/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"},
        )
        rb = await raw_client.post(
            f"{base_url}/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
        )
        assert ra.status_code == 200 and rb.status_code == 200
        tok_a = ra.json()["token"]
        tok_b = rb.json()["token"]

    uid_a = decode_access_token(tok_a, settings=cfg, clock=clock).user_id
    uid_b = decode_access_token(tok_b, settings=cfg, clock=clock).user_id

    try:
        # 2. User A full contract flow over real Streamable HTTP MCP client.
        async with _mcp_session(base_url, tok_a) as sa:
            tools_res = await sa.list_tools()
            assert {t.name for t in tools_res.tools} == ALL_14_TOOLS

            err, sr = _extract_result(
                await sa.call_tool("search_restaurants", {"max_price_inr": 350, "limit": 5})
            )
            assert not err and sr["total_count"] >= 1
            assert all("description" not in r for r in sr["results"])

            err, menu = _extract_result(
                await sa.call_tool("get_menu", {"restaurant_id": "R001"})
            )
            assert not err and "description" not in menu["restaurant"]

            # Direct policy enforcement when agent is bypassed.
            err, alg = _extract_result(
                await sa.call_tool("add_to_cart", {"dish_id": dishes["peanut"].id})
            )
            assert err and alg["error"]["code"] == "ALLERGEN_CONFLICT"

            err, cls = _extract_result(
                await sa.call_tool("add_to_cart", {"dish_id": dishes["closed"].id})
            )
            assert err and cls["error"]["code"] == "RESTAURANT_CLOSED"

            err, cart = _extract_result(
                await sa.call_tool("add_to_cart", {"dish_id": dishes["veg"].id, "quantity": 1})
            )
            assert not err and cart["items"][0]["quantity"] == 1

            err, viewed = _extract_result(await sa.call_tool("view_cart"))
            assert not err and viewed["cart_version"] == cart["cart_version"]

            err, prev = _extract_result(await sa.call_tool("preview_order"))
            assert not err
            conf_a = prev["confirmation_id"]

            # 3. Cross-user isolation: User B cannot consume User A's confirmation.
            async with _mcp_session(base_url, tok_b) as sb:
                err_b, cart_b = _extract_result(await sb.call_tool("view_cart"))
                assert not err_b and cart_b["items"] == []

                err_hijack, hijack_body = _extract_result(
                    await sb.call_tool("place_order", {"confirmation_id": conf_a})
                )
                assert err_hijack and hijack_body["error"]["code"] == "CONFIRMATION_INVALID"

            # 4. Concurrent place_order over real HTTP: strictly 1 succeeds, 4 CONSUMED.
            async def _attempt_place() -> tuple[bool, dict[str, Any]]:
                async with _mcp_session(base_url, tok_a) as sc:
                    return _extract_result(
                        await sc.call_tool("place_order", {"confirmation_id": conf_a})
                    )

            race_results = await asyncio.gather(*[_attempt_place() for _ in range(5)])
            ok_results = [body for is_err, body in race_results if not is_err]
            consumed_errs = [
                body
                for is_err, body in race_results
                if is_err and body["error"]["code"] == "CONFIRMATION_CONSUMED"
            ]
            assert len(ok_results) == 1, race_results
            assert len(consumed_errs) == 4, race_results
            order_id_a = ok_results[0]["order_id"]

            # Track & cancel via User A; verify User B cannot track or cancel.
            err, trk = _extract_result(await sa.call_tool("track_order", {"order_id": order_id_a}))
            assert not err and trk["status"] == "PLACED"

            async with _mcp_session(base_url, tok_b) as sb:
                err_t, body_t = _extract_result(
                    await sb.call_tool("track_order", {"order_id": order_id_a})
                )
                assert err_t and body_t["error"]["code"] == "NOT_FOUND"
                err_c, body_c = _extract_result(
                    await sb.call_tool("cancel_order", {"order_id": order_id_a})
                )
                assert err_c and body_c["error"]["code"] == "NOT_FOUND"

            err, cnl = _extract_result(
                await sa.call_tool("cancel_order", {"order_id": order_id_a, "reason": "Stage 4.2"})
            )
            assert not err and cnl["status"] == "CANCELLED"

            # 5. Idempotent replay + high-value gate over real HTTP.
            hv_qty = 1
            while dishes["veg"].price_paise * hv_qty <= 200_000:
                hv_qty += 1
            err, _ = _extract_result(
                await sa.call_tool("add_to_cart", {"dish_id": dishes["veg"].id, "quantity": hv_qty})
            )
            assert not err
            err, hv_prev = _extract_result(await sa.call_tool("preview_order"))
            assert not err and hv_prev["requires_high_value_approval"] is True

            err, hv_blk = _extract_result(
                await sa.call_tool(
                    "place_order", {"confirmation_id": hv_prev["confirmation_id"]}
                )
            )
            assert err and hv_blk["error"]["code"] == "HIGH_VALUE_APPROVAL_REQUIRED"

            err, _ = _extract_result(
                await sa.call_tool(
                    "approve_high_value_order",
                    {
                        "confirmation_id": hv_prev["confirmation_id"],
                        "acknowledged_total_inr": hv_prev["pricing"]["total_inr"],
                    },
                )
            )
            assert not err

            err1, r_ord1 = _extract_result(
                await sa.call_tool(
                    "place_order",
                    {
                        "confirmation_id": hv_prev["confirmation_id"],
                        "idempotency_key": "http-hv-replay-1",
                    },
                )
            )
            err2, r_ord2 = _extract_result(
                await sa.call_tool(
                    "place_order",
                    {
                        "confirmation_id": hv_prev["confirmation_id"],
                        "idempotency_key": "http-hv-replay-1",
                    },
                )
            )
            assert not err1 and not err2
            assert r_ord1["order_id"] == r_ord2["order_id"]

        with Session(engine) as s:
            count_a = s.execute(
                select(func.count()).select_from(Order).where(Order.user_id == uid_a)
            ).scalar_one()
            count_b = s.execute(
                select(func.count()).select_from(Order).where(Order.user_id == uid_b)
            ).scalar_one()
            assert count_a == 2
            assert count_b == 0
    finally:
        _cleanup(engine, uid_a, uid_b)
