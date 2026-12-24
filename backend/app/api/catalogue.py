"""Authenticated catalogue search and menu retrieval REST routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.auth.dependencies import get_authenticated_principal
from app.auth.security import Principal
from app.catalogue.service import SortBy, get_menu, search_restaurants
from app.catalogue.time_of_day import suggest_time_of_day
from app.clock import Clock
from app.config import Settings
from app.db.session import get_db

router = APIRouter(prefix="/api", tags=["catalogue"])


@router.get("/restaurants")
def list_restaurants(
    request: Request,
    query: str | None = None,
    cuisine: str | None = None,
    diet: str | None = None,
    exclude_allergens: list[str] | None = Query(default=None),  # noqa: B008
    max_price_inr: int | None = Query(default=None, gt=0),
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    max_eta_minutes: int | None = Query(default=None, gt=0),
    spice_min: int | None = Query(default=None, ge=0, le=5),
    spice_max: int | None = Query(default=None, ge=0, le=5),
    city: str | None = None,
    include_closed: bool = False,
    sort_by: SortBy = "relevance",
    limit: int = Query(default=10, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return search_restaurants(
        db,
        user_id=principal.user_id,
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


@router.get("/restaurants/suggestions/time-of-day")
def get_time_of_day_suggestions(
    request: Request,
    limit: int = Query(default=5, ge=1, le=20),
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return suggest_time_of_day(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=settings.availability_mode,
        limit=limit,
    )


@router.get("/restaurants/{restaurant_id}/menu")
def read_restaurant_menu(
    restaurant_id: str,
    request: Request,
    query: str | None = None,
    diet: str | None = None,
    exclude_allergens: list[str] | None = Query(default=None),  # noqa: B008
    max_price_inr: int | None = Query(default=None, gt=0),
    spice_min: int | None = Query(default=None, ge=0, le=5),
    spice_max: int | None = Query(default=None, ge=0, le=5),
    eligible_only: bool = True,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    return get_menu(
        db,
        user_id=principal.user_id,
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
