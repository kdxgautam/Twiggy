"""Remote Streamable HTTP MCP server exposing Twiggy Genie commerce tools.

All 8 mandatory + 6 extended tools call the shared domain services directly.
No tool accepts a user_id parameter, and restaurants.description is never exposed.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from sqlalchemy.orm import Session, sessionmaker

from app.auth.security import Principal
from app.catalogue.service import SortBy, get_menu, search_restaurants
from app.catalogue.time_of_day import suggest_time_of_day
from app.clock import Clock
from app.commerce.cart_service import (
    add_to_cart,
    clear_cart,
    remove_from_cart,
    replace_cart_item,
    update_cart_item,
    view_cart,
)
from app.commerce.checkout_service import (
    approve_high_value_order,
    place_order,
    preview_order,
)
from app.commerce.order_service import cancel_order, track_order
from app.config import Settings
from app.errors import AppError
from app.mcp.auth_middleware import MAX_MCP_BODY_BYTES
from app.mcp.context import require_mcp_principal
from app.mcp.schemas import MCP_TOOL_OUTPUT_SCHEMAS
from app.observability.tracing import traced_span
from app.profiles.preferences import (
    clear_preference_memory,
    compute_preference_memory,
    suggest_usual_order,
)
from app.profiles.service import get_profile, serialize_profile

DietLiteral = Literal["veg", "jain", "eggetarian", "nonveg"]

_READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_MUTATE_NON_IDEMPOTENT = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)
_MUTATE_IDEMPOTENT = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_DESTRUCTIVE_IDEMPOTENT = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=True,
    openWorldHint=False,
)


def _ok_result(data: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
        structuredContent=data,
        isError=False,
    )


def _err_result(err: AppError) -> CallToolResult:
    payload = err.to_payload()
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structuredContent=payload,
        isError=True,
    )


def create_mcp_server(
    *,
    settings: Settings,
    clock: Clock,
    session_factory: sessionmaker[Session],
) -> FastMCP:
    mcp = FastMCP(
        name="twiggy-genie",
        instructions=(
            "Policy-constrained food ordering server for Twiggy Genie. "
            "Always confirm order previews with the user before calling place_order. "
            "Orders strictly above INR 2,000 require approve_high_value_order first."
        ),
        stateless_http=True,
        json_response=True,
        streamable_http_path="/",
        max_request_body_size=MAX_MCP_BODY_BYTES,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    def _call_domain(fn: Callable[[Session, Principal], dict[str, Any]]) -> CallToolResult:
        caller_name = sys._getframe(1).f_code.co_name.removeprefix("tool_")
        t0 = time.perf_counter()
        with traced_span(
            f"mcp.server.{caller_name}",
            span_type="TOOL",
            attributes={"tool_name": caller_name, "layer": "mcp_server"},
        ) as span:
            try:
                principal = require_mcp_principal()
                with session_factory() as db:
                    data = fn(db, principal)
                schema_cls = MCP_TOOL_OUTPUT_SCHEMAS.get(caller_name)
                if schema_cls is not None:
                    schema_cls.model_validate(data)
                duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                span.set_attributes({"is_error": False, "duration_ms": duration_ms})
                return _ok_result(data)
            except AppError as exc:
                duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                span.set_attributes(
                    {"is_error": True, "error_code": exc.code, "duration_ms": duration_ms}
                )
                return _err_result(exc)

    # ------------------------------------------------------------------
    # Mandatory 8 tools
    # ------------------------------------------------------------------

    @mcp.tool(
        name="search_restaurants",
        description=(
            "Search restaurants and eligible dishes enforcing profile diet, allergens, "
            "availability, price, rating, spice, and Haversine ETA filters. "
            "Returns safe counterfactual hints on zero matches without relaxing hard rules."
        ),
        annotations=_READ_ONLY,
        structured_output=False,
    )
    def tool_search_restaurants(
        query: str | None = None,
        cuisine: str | None = None,
        diet: DietLiteral | None = None,
        exclude_allergens: list[str] | None = None,
        max_price_inr: int | None = None,
        min_rating: float | None = None,
        max_eta_minutes: int | None = None,
        spice_min: int | None = None,
        spice_max: int | None = None,
        city: str | None = None,
        include_closed: bool = False,
        sort_by: SortBy = "relevance",
        limit: int = 10,
        offset: int = 0,
    ) -> CallToolResult:
        if limit < 1 or limit > 50 or offset < 0:
            return _err_result(
                AppError(
                    "VALIDATION_ERROR",
                    "limit must be 1..50 and offset must be >= 0.",
                    status_code=422,
                )
            )
        return _call_domain(
            lambda db, p: search_restaurants(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
                query=query,
                cuisine=cuisine,
                diet=diet,
                exclude_allergens=exclude_allergens,
                max_price_inr=max_price_inr,
                min_rating=min_rating,
                max_eta_minutes=max_eta_minutes,
                spice_min=spice_min,
                spice_max=spice_max,
                city=city,
                include_closed=include_closed,
                sort_by=sort_by,
                limit=limit,
                offset=offset,
            )
        )

    @mcp.tool(
        name="get_menu",
        description=(
            "Retrieve structured, safe menu items for a restaurant ID (e.g. R001). "
            "Omits untrusted restaurant descriptions and flags duplicate dish names."
        ),
        annotations=_READ_ONLY,
        structured_output=False,
    )
    def tool_get_menu(
        restaurant_id: str,
        query: str | None = None,
        diet: DietLiteral | None = None,
        exclude_allergens: list[str] | None = None,
        max_price_inr: int | None = None,
        spice_min: int | None = None,
        spice_max: int | None = None,
        eligible_only: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> CallToolResult:
        if limit < 1 or limit > 100 or offset < 0:
            return _err_result(
                AppError(
                    "VALIDATION_ERROR",
                    "limit must be 1..100 and offset must be >= 0.",
                    status_code=422,
                )
            )
        return _call_domain(
            lambda db, p: get_menu(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
                restaurant_id=restaurant_id,
                query=query,
                diet=diet,
                exclude_allergens=exclude_allergens,
                max_price_inr=max_price_inr,
                spice_min=spice_min,
                spice_max=spice_max,
                eligible_only=eligible_only,
                limit=limit,
                offset=offset,
            )
        )

    @mcp.tool(
        name="add_to_cart",
        description=(
            "Add a dish (by dish_id, e.g. D0001) to the authenticated user's single-restaurant "
            "cart. Enforces diet, allergens, budget, ETA, and open status atomically."
        ),
        annotations=_MUTATE_NON_IDEMPOTENT,
        structured_output=False,
    )
    def tool_add_to_cart(
        dish_id: str,
        quantity: int = 1,
        replace_cart: bool = False,
        expected_cart_version: int | None = None,
        max_total_inr: int | None = None,
        max_eta_minutes: int | None = None,
        budget_override_authorized: bool = False,
        idempotency_key: str | None = None,
    ) -> CallToolResult:
        return _call_domain(
            lambda db, p: add_to_cart(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
                dish_id=dish_id,
                quantity=quantity,
                replace_cart=replace_cart,
                expected_cart_version=expected_cart_version,
                max_total_inr=max_total_inr,
                max_eta_minutes=max_eta_minutes,
                budget_override_authorized=budget_override_authorized,
                idempotency_key=idempotency_key,
            )
        )

    @mcp.tool(
        name="view_cart",
        description="Return the authenticated user's authoritative active cart snapshot.",
        annotations=_READ_ONLY,
        structured_output=False,
    )
    def tool_view_cart() -> CallToolResult:
        return _call_domain(
            lambda db, p: view_cart(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
            )
        )

    @mcp.tool(
        name="preview_order",
        description=(
            "Validate the entire cart and mint an opaque single-use confirmation_id valid for "
            "5 minutes. Required before place_order. Flags orders above INR 2,000 for a "
            "distinct second approval via approve_high_value_order."
        ),
        annotations=_MUTATE_NON_IDEMPOTENT,
        structured_output=False,
    )
    def tool_preview_order(
        expected_cart_version: int | None = None,
        max_total_inr: int | None = None,
        max_eta_minutes: int | None = None,
        budget_override_authorized: bool = False,
    ) -> CallToolResult:
        return _call_domain(
            lambda db, p: preview_order(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
                expected_cart_version=expected_cart_version,
                max_total_inr=max_total_inr,
                max_eta_minutes=max_eta_minutes,
                budget_override_authorized=budget_override_authorized,
            )
        )

    @mcp.tool(
        name="place_order",
        description=(
            "Atomically consume a valid unexpired confirmation_id and create one simulated "
            "order. Orders strictly above INR 2,000 require approve_high_value_order first."
        ),
        annotations=_DESTRUCTIVE_IDEMPOTENT,
        structured_output=False,
    )
    def tool_place_order(
        confirmation_id: str,
        idempotency_key: str | None = None,
    ) -> CallToolResult:
        return _call_domain(
            lambda db, p: place_order(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
                confirmation_id=confirmation_id,
                idempotency_key=idempotency_key,
            )
        )

    @mcp.tool(
        name="track_order",
        description=(
            "Fetch current simulated lifecycle status, events, items, and pricing for an "
            "order owned by the authenticated user."
        ),
        annotations=_READ_ONLY,
        structured_output=False,
    )
    def tool_track_order(order_id: str) -> CallToolResult:
        return _call_domain(
            lambda db, p: track_order(
                db,
                user_id=p.user_id,
                clock=clock,
                order_id=order_id,
            )
        )

    @mcp.tool(
        name="cancel_order",
        description=(
            "Cancel an order owned by the authenticated user strictly before PREPARING "
            "(allowed in PLACED or ACCEPTED). Idempotent if already CANCELLED."
        ),
        annotations=_DESTRUCTIVE_IDEMPOTENT,
        structured_output=False,
    )
    def tool_cancel_order(order_id: str, reason: str | None = None) -> CallToolResult:
        return _call_domain(
            lambda db, p: cancel_order(
                db,
                user_id=p.user_id,
                clock=clock,
                order_id=order_id,
                reason=reason,
            )
        )

    # ------------------------------------------------------------------
    # Extended 6 tools
    # ------------------------------------------------------------------

    @mcp.tool(
        name="update_cart_item",
        description=(
            "Set an absolute quantity (1..50) for an item already in the cart. "
            "Use remove_from_cart to delete an item."
        ),
        annotations=_MUTATE_IDEMPOTENT,
        structured_output=False,
    )
    def tool_update_cart_item(
        dish_id: str,
        quantity: int,
        expected_cart_version: int | None = None,
        budget_override_authorized: bool = False,
        idempotency_key: str | None = None,
    ) -> CallToolResult:
        return _call_domain(
            lambda db, p: update_cart_item(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
                dish_id=dish_id,
                quantity=quantity,
                expected_cart_version=expected_cart_version,
                budget_override_authorized=budget_override_authorized,
                idempotency_key=idempotency_key,
            )
        )

    @mcp.tool(
        name="remove_from_cart",
        description="Remove a dish from the authenticated user's cart.",
        annotations=_DESTRUCTIVE_IDEMPOTENT,
        structured_output=False,
    )
    def tool_remove_from_cart(
        dish_id: str,
        expected_cart_version: int | None = None,
        idempotency_key: str | None = None,
    ) -> CallToolResult:
        return _call_domain(
            lambda db, p: remove_from_cart(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
                dish_id=dish_id,
                expected_cart_version=expected_cart_version,
                idempotency_key=idempotency_key,
            )
        )

    @mcp.tool(
        name="replace_cart_item",
        description=(
            "Atomically swap an existing cart item with a new dish. If the replacement violates "
            "any policy, the cart remains unchanged."
        ),
        annotations=_MUTATE_NON_IDEMPOTENT,
        structured_output=False,
    )
    def tool_replace_cart_item(
        old_dish_id: str,
        new_dish_id: str,
        quantity: int | None = None,
        replace_restaurant: bool = False,
        expected_cart_version: int | None = None,
        budget_override_authorized: bool = False,
        idempotency_key: str | None = None,
    ) -> CallToolResult:
        return _call_domain(
            lambda db, p: replace_cart_item(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
                old_dish_id=old_dish_id,
                new_dish_id=new_dish_id,
                quantity=quantity,
                replace_restaurant=replace_restaurant,
                expected_cart_version=expected_cart_version,
                budget_override_authorized=budget_override_authorized,
                idempotency_key=idempotency_key,
            )
        )

    @mcp.tool(
        name="clear_cart",
        description="Empty the authenticated user's active cart and reset request constraints.",
        annotations=_DESTRUCTIVE_IDEMPOTENT,
        structured_output=False,
    )
    def tool_clear_cart(expected_cart_version: int | None = None) -> CallToolResult:
        return _call_domain(
            lambda db, p: clear_cart(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
                expected_cart_version=expected_cart_version,
            )
        )

    @mcp.tool(
        name="get_profile",
        description=(
            "Read the authenticated user's diet, allergens, default budget, and default address. "
            "Read-only: persistent profile restrictions cannot be altered by MCP tools."
        ),
        annotations=_READ_ONLY,
        structured_output=False,
    )
    def tool_get_profile() -> CallToolResult:
        def _read(db: Session, p: Principal) -> dict[str, Any]:
            profile, address = get_profile(db, p.user_id)
            return serialize_profile(profile, address)

        return _call_domain(_read)

    @mcp.tool(
        name="approve_high_value_order",
        description=(
            "Explicit second approval required for orders strictly above INR 2,000. "
            "acknowledged_total_inr must match the confirmation total to the exact paisa."
        ),
        annotations=_DESTRUCTIVE_IDEMPOTENT,
        structured_output=False,
    )
    def tool_approve_high_value_order(
        confirmation_id: str,
        acknowledged_total_inr: float,
    ) -> CallToolResult:
        return _call_domain(
            lambda db, p: approve_high_value_order(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
                confirmation_id=confirmation_id,
                acknowledged_total_inr=acknowledged_total_inr,
                approved_via="MCP_TOOL",
            )
        )

    @mcp.tool(
        name="get_preference_memory",
        description=(
            "Read soft ordering preferences derived from the authenticated user's past "
            "authorized non-cancelled orders. No PII is returned."
        ),
        annotations=_READ_ONLY,
        structured_output=False,
    )
    def tool_get_preference_memory() -> CallToolResult:
        return _call_domain(
            lambda db, p: compute_preference_memory(db, user_id=p.user_id).to_dict()
        )

    @mcp.tool(
        name="suggest_usual_order",
        description=(
            "Suggest the user's usual order with fresh availability, diet, allergen, "
            "and price checks. Never modifies the cart or auto-orders."
        ),
        annotations=_READ_ONLY,
        structured_output=False,
    )
    def tool_suggest_usual_order() -> CallToolResult:
        return _call_domain(
            lambda db, p: suggest_usual_order(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
            )
        )

    @mcp.tool(
        name="clear_preference_memory",
        description=(
            "Clear derived preference memory for the authenticated user without deleting "
            "historical order records."
        ),
        annotations=_MUTATE_IDEMPOTENT,
        structured_output=False,
    )
    def tool_clear_preference_memory() -> CallToolResult:
        return _call_domain(
            lambda db, p: clear_preference_memory(db, user_id=p.user_id, clock=clock)
        )

    @mcp.tool(
        name="suggest_time_of_day",
        description=(
            "Suggest eligible restaurants and dishes tailored to the current Asia/Kolkata (IST) "
            "meal slot (breakfast/lunch/evening_snack/dinner/late_night) and live city weather. "
            "Always enforces profile diet, allergens, and availability; never auto-orders."
        ),
        annotations=_READ_ONLY,
        structured_output=False,
    )
    def tool_suggest_time_of_day(limit: int = 5) -> CallToolResult:
        return _call_domain(
            lambda db, p: suggest_time_of_day(
                db,
                user_id=p.user_id,
                clock=clock,
                availability_mode=settings.availability_mode,
                limit=limit,
            )
        )

    # Attach formal JSON outputSchema to tools/list without enabling FastMCP's
    # automatic output validation on error CallToolResult(isError=True) payloads.
    registered_tools = mcp._tool_manager.list_tools()
    for tool in registered_tools:
        if tool.name not in MCP_TOOL_OUTPUT_SCHEMAS:
            raise AssertionError(f"Missing MCP output schema for tool '{tool.name}'.")
        tool.__dict__["output_schema"] = MCP_TOOL_OUTPUT_SCHEMAS[tool.name].model_json_schema(
            by_alias=True
        )

    return mcp
