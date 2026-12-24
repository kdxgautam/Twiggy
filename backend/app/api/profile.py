"""Authenticated user profile read/update endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.dependencies import get_authenticated_principal, get_web_principal
from app.auth.security import Principal
from app.clock import Clock
from app.config import Settings
from app.db.session import get_db
from app.profiles.preferences import (
    clear_preference_memory,
    compute_preference_memory,
    suggest_usual_order,
)
from app.profiles.service import _UNSET, get_profile, serialize_profile, update_profile

router = APIRouter(prefix="/api", tags=["profile"])


class ProfileUpdateRequest(BaseModel):
    diet: str | None = None
    allergens: list[str] | None = None
    default_budget_inr: int | None = None
    city: str | None = None
    address_line: str | None = None
    lat: float | None = None
    lng: float | None = None


@router.get("/profile")
def read_profile(
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    profile, address = get_profile(db, principal.user_id)
    return serialize_profile(profile, address)


@router.patch("/profile")
def patch_profile(
    payload: ProfileUpdateRequest,
    request: Request,
    principal: Principal = Depends(get_web_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    clock: Clock = request.app.state.clock
    fields = payload.model_fields_set
    profile, address, invalidated = update_profile(
        db,
        clock=clock,
        user_id=principal.user_id,
        diet=payload.diet if "diet" in fields else None,
        allergens=payload.allergens if "allergens" in fields else None,
        default_budget_inr=(
            payload.default_budget_inr if "default_budget_inr" in fields else _UNSET
        ),
        city=payload.city if "city" in fields else None,
        address_line=payload.address_line if "address_line" in fields else _UNSET,
        lat=payload.lat if "lat" in fields else None,
        lng=payload.lng if "lng" in fields else None,
    )
    return {
        **serialize_profile(profile, address),
        "invalidated_confirmations": invalidated,
    }


@router.get("/profile/preferences")
def read_preference_memory(
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    return compute_preference_memory(db, user_id=principal.user_id).to_dict()


@router.delete("/profile/preferences")
def delete_preference_memory(
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    clock: Clock = request.app.state.clock
    return clear_preference_memory(db, user_id=principal.user_id, clock=clock)


@router.get("/profile/usual")
def read_usual_order(
    request: Request,
    principal: Principal = Depends(get_authenticated_principal),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    clock: Clock = request.app.state.clock
    cfg: Settings = request.app.state.settings
    return suggest_usual_order(
        db,
        user_id=principal.user_id,
        clock=clock,
        availability_mode=cfg.availability_mode,
    )
