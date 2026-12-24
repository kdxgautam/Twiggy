"""Central domain policy engine enforced on every commerce mutation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.catalogue.eligibility import (
    dish_ineligibility_reasons,
    effective_diet,
    merge_excluded_allergens,
)
from app.catalogue.geo import (
    BasketPricing,
    calculate_basket_pricing,
    estimate_basket_prep_minutes,
    estimate_eta_minutes,
    haversine_km,
    is_restaurant_accepting_orders,
    travel_minutes_from_km,
)
from app.catalogue.service import AvailabilityMode
from app.clock import Clock
from app.db.models import Address, Dish, Profile, Restaurant
from app.errors import AppError
from app.observability.tracing import traced_span
from app.profiles.normalization import CITY_CENTROIDS

HIGH_VALUE_THRESHOLD_PAISE = 200_000  # Strictly above INR 2,000 requires second approval.
MIN_ITEM_QTY = 1
MAX_ITEM_QTY = 50
MAX_DISTINCT_ITEMS = 25
MAX_TOTAL_ITEMS = 100


@dataclass(frozen=True)
class BasketEvaluation:
    pricing: BasketPricing
    prep_minutes: int
    travel_minutes: int
    eta_minutes: int
    distance_km: float
    using_city_centroid: bool
    requires_high_value_approval: bool
    effective_diet: str
    effective_excluded_allergens: list[str]
    effective_unsupported_allergens: list[str]


def validate_quantity(quantity: int) -> None:
    if quantity < MIN_ITEM_QTY or quantity > MAX_ITEM_QTY:
        raise AppError(
            "VALIDATION_ERROR",
            f"Quantity must be between {MIN_ITEM_QTY} and {MAX_ITEM_QTY}.",
            status_code=422,
            details={"quantity": quantity, "min": MIN_ITEM_QTY, "max": MAX_ITEM_QTY},
        )


def resolve_delivery_reference(
    address: Address, restaurant_city: str
) -> tuple[float, float, bool]:
    if restaurant_city != address.city:
        c_lat, c_lng = CITY_CENTROIDS[restaurant_city]
        return c_lat, c_lng, True
    return address.lat, address.lng, address.is_synthetic_centroid


def evaluate_basket_policy(
    *,
    profile: Profile,
    address: Address,
    restaurant: Restaurant,
    basket_items: Sequence[tuple[Dish, list[str], int]],
    clock: Clock,
    availability_mode: AvailabilityMode,
    explicit_diet: str | None = None,
    explicit_excluded_allergens: Sequence[str] | None = None,
    explicit_max_total_paise: int | None = None,
    explicit_max_eta_minutes: int | None = None,
    budget_override_authorized: bool = False,
) -> BasketEvaluation:
    """Validate an entire proposed basket against all hard domain policies.

    Raises AppError with typed error codes on the first violated invariant.
    """
    with traced_span(
        "commerce.policy.evaluate_basket",
        span_type="CHAIN",
        attributes={
            "restaurant_id": restaurant.id,
            "item_count": len(basket_items),
            "availability_mode": availability_mode,
        },
    ) as span:
        try:
            res = _evaluate_basket_policy_impl(
                profile=profile,
                address=address,
                restaurant=restaurant,
                basket_items=basket_items,
                clock=clock,
                availability_mode=availability_mode,
                explicit_diet=explicit_diet,
                explicit_excluded_allergens=explicit_excluded_allergens,
                explicit_max_total_paise=explicit_max_total_paise,
                explicit_max_eta_minutes=explicit_max_eta_minutes,
                budget_override_authorized=budget_override_authorized,
            )
            span.set_attributes(
                {
                    "allowed": True,
                    "effective_diet": res.effective_diet,
                    "total_paise": res.pricing.total_paise,
                    "eta_minutes": res.eta_minutes,
                    "requires_high_value_approval": res.requires_high_value_approval,
                }
            )
            span.set_outputs(
                {
                    "allowed": True,
                    "total_inr": res.pricing.total_paise / 100.0,
                    "eta_minutes": res.eta_minutes,
                    "requires_high_value_approval": res.requires_high_value_approval,
                }
            )
            return res
        except AppError as exc:
            span.set_attributes({"allowed": False, "error_code": exc.code})
            span.set_outputs({"allowed": False, "error_code": exc.code})
            raise


def _evaluate_basket_policy_impl(
    *,
    profile: Profile,
    address: Address,
    restaurant: Restaurant,
    basket_items: Sequence[tuple[Dish, list[str], int]],
    clock: Clock,
    availability_mode: AvailabilityMode,
    explicit_diet: str | None = None,
    explicit_excluded_allergens: Sequence[str] | None = None,
    explicit_max_total_paise: int | None = None,
    explicit_max_eta_minutes: int | None = None,
    budget_override_authorized: bool = False,
) -> BasketEvaluation:
    if not basket_items:
        raise AppError("EMPTY_CART", "Cart is empty.", status_code=409)

    if len(basket_items) > MAX_DISTINCT_ITEMS:
        raise AppError(
            "VALIDATION_ERROR",
            f"Cart cannot contain more than {MAX_DISTINCT_ITEMS} distinct items.",
            status_code=422,
            details={"max_distinct_items": MAX_DISTINCT_ITEMS},
        )

    total_qty = 0
    for dish, _allergens, qty in basket_items:
        validate_quantity(qty)
        total_qty += qty
        if dish.restaurant_id != restaurant.id:
            raise AppError(
                "RESTAURANT_MISMATCH",
                "All items in a cart must belong to the same restaurant.",
                status_code=409,
                details={
                    "cart_restaurant_id": restaurant.id,
                    "dish_restaurant_id": dish.restaurant_id,
                    "dish_id": dish.id,
                },
            )
    if total_qty > MAX_TOTAL_ITEMS:
        raise AppError(
            "VALIDATION_ERROR",
            f"Cart cannot exceed {MAX_TOTAL_ITEMS} total units.",
            status_code=422,
            details={"max_total_items": MAX_TOTAL_ITEMS, "total_quantity": total_qty},
        )

    # Availability check (challenge vs injectable Asia/Kolkata schedule mode).
    if not is_restaurant_accepting_orders(
        restaurant.is_open,
        restaurant.open_hours,
        mode=availability_mode,
        now_utc=clock.now(),
    ):
        raise AppError(
            "RESTAURANT_CLOSED",
            f"Restaurant '{restaurant.name}' ({restaurant.id}) is not accepting orders right now.",
            status_code=409,
            details={
                "restaurant_id": restaurant.id,
                "is_open": restaurant.is_open,
                "open_hours": restaurant.open_hours,
                "availability_mode": availability_mode,
            },
        )

    eff_diet = effective_diet(profile.diet, explicit_diet)
    excluded_canonical, unsupported_allergens = merge_excluded_allergens(
        profile, explicit_excluded_allergens
    )
    if unsupported_allergens:
        raise AppError(
            "UNKNOWN_ALLERGEN_POLICY_BLOCK",
            "Order blocked conservatively because dataset metadata cannot verify "
            "unsupported allergen exclusions.",
            status_code=409,
            details={"unsupported_allergens": unsupported_allergens},
        )

    # Full-basket dietary & allergen checks (never allow intermediate violations).
    for dish, dish_allergens, _qty in basket_items:
        reasons = dish_ineligibility_reasons(
            dish,
            dish_allergens,
            eff_diet=eff_diet,
            excluded_canonical=excluded_canonical,
            unsupported_allergens=unsupported_allergens,
        )
        if "UNKNOWN_ALLERGEN_POLICY_BLOCK" in reasons:
            raise AppError(
                "UNKNOWN_ALLERGEN_POLICY_BLOCK",
                f"Dish {dish.id} lacks verified allergen metadata.",
                status_code=409,
                details={"dish_id": dish.id},
            )
        if "DIET_CONFLICT" in reasons:
            raise AppError(
                "DIET_CONFLICT",
                f"Dish {dish.id} ({dish.name}) conflicts with diet '{eff_diet}'.",
                status_code=409,
                details={
                    "dish_id": dish.id,
                    "dish_veg_type": dish.veg_type,
                    "dish_jain_friendly": dish.jain_friendly,
                    "effective_diet": eff_diet,
                },
            )
        if "ALLERGEN_CONFLICT" in reasons:
            conflicting = sorted(set(excluded_canonical).intersection(dish_allergens))
            raise AppError(
                "ALLERGEN_CONFLICT",
                f"Dish {dish.id} ({dish.name}) contains excluded allergen(s): "
                f"{', '.join(conflicting)}.",
                status_code=409,
                details={
                    "dish_id": dish.id,
                    "conflicting_allergens": conflicting,
                    "source": "profile_or_request",
                },
            )

    # Authoritative live DB pricing (never trust client-provided prices).
    pricing = calculate_basket_pricing([(dish.price_paise, qty) for dish, _a, qty in basket_items])

    ref_lat, ref_lng, using_centroid = resolve_delivery_reference(address, restaurant.city)
    dist_km = haversine_km(ref_lat, ref_lng, restaurant.lat, restaurant.lng)
    travel_min = travel_minutes_from_km(dist_km)
    prep_min = estimate_basket_prep_minutes([dish.prep_minutes for dish, _a, _q in basket_items])
    eta_min = estimate_eta_minutes(prep_min, travel_min)

    if explicit_max_eta_minutes is not None and eta_min > explicit_max_eta_minutes:
        raise AppError(
            "ETA_EXCEEDED",
            f"Estimated ETA ({eta_min} min) exceeds limit ({explicit_max_eta_minutes} min).",
            status_code=409,
            details={
                "estimated_eta_minutes": eta_min,
                "max_eta_minutes": explicit_max_eta_minutes,
            },
        )

    # Explicit hard budget cap cannot be bypassed with budget_override_authorized.
    if explicit_max_total_paise is not None and pricing.total_paise > explicit_max_total_paise:
        raise AppError(
            "BUDGET_EXCEEDED",
            f"Basket total (INR {pricing.total_paise / 100:.2f}) exceeds explicit hard limit "
            f"(INR {explicit_max_total_paise / 100:.2f}).",
            status_code=409,
            details={
                "limit_type": "explicit_hard_limit",
                "override_possible": False,
                "total_inr": pricing.total_paise / 100.0,
                "limit_inr": explicit_max_total_paise / 100.0,
            },
        )

    # Default profile budget requires explicit single-order authorization to exceed.
    if (
        profile.default_budget_paise is not None
        and pricing.total_paise > profile.default_budget_paise
        and not budget_override_authorized
    ):
        raise AppError(
            "BUDGET_EXCEEDED",
            f"Basket total (INR {pricing.total_paise / 100:.2f}) exceeds default profile budget "
            f"(INR {profile.default_budget_paise / 100:.2f}). Explicit authorization required.",
            status_code=409,
            details={
                "limit_type": "profile_default_budget",
                "override_possible": True,
                "total_inr": pricing.total_paise / 100.0,
                "limit_inr": profile.default_budget_paise / 100.0,
            },
        )

    return BasketEvaluation(
        pricing=pricing,
        prep_minutes=prep_min,
        travel_minutes=travel_min,
        eta_minutes=eta_min,
        distance_km=dist_km,
        using_city_centroid=using_centroid,
        requires_high_value_approval=pricing.total_paise > HIGH_VALUE_THRESHOLD_PAISE,
        effective_diet=eff_diet,
        effective_excluded_allergens=excluded_canonical,
        effective_unsupported_allergens=unsupported_allergens,
    )
