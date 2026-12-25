"""Formal Pydantic v2 output schemas advertised in MCP tools/list outputSchema."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class _FlexModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class PricingSummary(_FlexModel):
    subtotal_inr: float
    delivery_fee_inr: float
    tax_inr: float
    total_inr: float


class DishSummaryOut(_FlexModel):
    id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    allergen_disclaimer: str | None = None
    price_inr: float
    prep_minutes: int
    estimated_eta_minutes: int
    rating: float
    eligible: bool = True
    ineligible_reasons: list[str] = []


class RestaurantSearchCardOut(_FlexModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    accepts_orders: bool
    open_hours: str
    distance_km: float
    travel_minutes: int
    estimated_eta_minutes: int
    min_price_inr: float
    using_city_centroid: bool
    matching_dish_count: int
    relevance_score: float
    recommendation_reasons: list[str]
    top_dishes: list[DishSummaryOut]


class SearchRestaurantsOutput(_FlexModel):
    results: list[RestaurantSearchCardOut]
    total_count: int
    availability_mode: str
    applied_filters: dict[str, Any]
    allergen_disclaimer: str
    blocked_reason: str | None = None
    unsupported_allergens: list[str] | None = None
    conflict_summary: dict[str, Any] | None = None


class GetMenuOutput(_FlexModel):
    restaurant: dict[str, Any]
    dishes: list[DishSummaryOut]
    total_count: int
    duplicate_name_notice: bool
    availability_mode: str
    allergen_disclaimer: str


class CartOutput(_FlexModel):
    cart_id: str
    cart_version: int
    status: str
    restaurant: dict[str, Any] | None
    items: list[dict[str, Any]]
    pricing: PricingSummary
    eta: dict[str, Any] | None
    constraints: dict[str, Any]
    active_confirmation: dict[str, Any] | None
    allergen_disclaimer: str


class PreviewOrderOutput(_FlexModel):
    confirmation_id: str
    status: str
    expires_at: str
    cart_version: int
    cart_hash: str
    restaurant: dict[str, Any]
    items: list[dict[str, Any]]
    pricing: PricingSummary
    eta: dict[str, Any]
    delivery_address: dict[str, Any]
    requires_high_value_approval: bool
    next_step: str
    allergen_disclaimer: str


class ApproveHighValueOrderOutput(_FlexModel):
    confirmation_id: str
    status: str
    total_inr: float
    expires_at: str
    high_value_approved_at: str
    next_step: str


class PlaceOrderOutput(_FlexModel):
    order_id: str
    order_number: str
    status: str
    restaurant: dict[str, Any]
    items: list[dict[str, Any]]
    pricing: PricingSummary
    eta: dict[str, Any]
    placed_at: str
    cancellable_until_status: str
    simulation_notice: str


class OrderDetailOutput(_FlexModel):
    order_id: str
    order_number: str
    status: str
    cancellable: bool
    restaurant: dict[str, Any]
    items: list[dict[str, Any]]
    pricing: PricingSummary
    eta: dict[str, Any]
    placed_at: str
    cancelled_at: str | None
    cancel_reason: str | None
    events: list[dict[str, Any]]
    simulation_notice: str


class ProfileOutput(_FlexModel):
    user_id: str
    diet: str
    canonical_allergens: list[str]
    raw_allergens: list[str]
    unsupported_allergens: list[str]
    default_budget_inr: int | None
    profile_version: int
    default_address: dict[str, Any] | None


class PreferenceMemoryOutput(_FlexModel):
    has_history: bool
    order_count: int
    favorite_restaurant: dict[str, Any] | None
    favorite_cuisine: str | None
    usual_order_hour_ist: int | None
    typical_spend_inr: float | None
    preferred_spice_level: int | None
    memory_cleared_at: str | None


class SuggestUsualOrderOutput(_FlexModel):
    available: bool
    reason: str | None
    suggestion: dict[str, Any] | None


class SuggestTimeOfDayOutput(_FlexModel):
    meal_slot: str
    greeting: str
    local_time_ist: str
    timezone: str
    preferred_cuisines: list[str]
    weather: dict[str, Any] | None
    auto_order: bool
    requires_user_confirmation: bool
    suggestions: list[dict[str, Any]]
    blocked_reason: str | None = None
    unsupported_allergens: list[str] = []
    allergen_disclaimer: str


MCP_TOOL_OUTPUT_SCHEMAS: dict[str, type[BaseModel]] = {
    "search_restaurants": SearchRestaurantsOutput,
    "get_menu": GetMenuOutput,
    "add_to_cart": CartOutput,
    "view_cart": CartOutput,
    "update_cart_item": CartOutput,
    "remove_from_cart": CartOutput,
    "replace_cart_item": CartOutput,
    "clear_cart": CartOutput,
    "preview_order": PreviewOrderOutput,
    "approve_high_value_order": ApproveHighValueOrderOutput,
    "place_order": PlaceOrderOutput,
    "track_order": OrderDetailOutput,
    "cancel_order": OrderDetailOutput,
    "get_profile": ProfileOutput,
    "get_preference_memory": PreferenceMemoryOutput,
    "clear_preference_memory": PreferenceMemoryOutput,
    "suggest_usual_order": SuggestUsualOrderOutput,
    "suggest_time_of_day": SuggestTimeOfDayOutput,
}
