"""Profile read/update service with confirmation invalidation."""

from __future__ import annotations

import uuid
from typing import Any, cast

from sqlalchemy import CursorResult, select, update
from sqlalchemy.orm import Session

from app.clock import Clock
from app.db.models import Address, AuditEvent, CheckoutConfirmation, Profile
from app.errors import AppError
from app.profiles.normalization import (
    CITY_CENTROIDS,
    normalize_allergens,
    normalize_city,
    normalize_diet,
)

_UNSET: Any = object()


def serialize_profile(profile: Profile, address: Address | None) -> dict[str, Any]:
    return {
        "user_id": str(profile.user_id),
        "diet": profile.diet,
        "canonical_allergens": list(profile.canonical_allergens),
        "raw_allergens": list(profile.raw_allergens),
        "unsupported_allergens": list(profile.unsupported_allergens),
        "default_budget_inr": (
            profile.default_budget_paise // 100
            if profile.default_budget_paise is not None
            else None
        ),
        "profile_version": profile.profile_version,
        "default_address": (
            {
                "city": address.city,
                "address_line": address.address_line,
                "lat": address.lat,
                "lng": address.lng,
                "using_city_centroid": address.is_synthetic_centroid,
            }
            if address is not None
            else None
        ),
    }


def get_profile(db: Session, user_id: uuid.UUID) -> tuple[Profile, Address | None]:
    profile = db.get(Profile, user_id)
    if profile is None:
        raise AppError("NOT_FOUND", "Profile not found.", status_code=404)
    address = db.execute(
        select(Address).where(Address.user_id == user_id, Address.is_default.is_(True))
    ).scalar_one_or_none()
    return profile, address


def update_profile(
    db: Session,
    *,
    clock: Clock,
    user_id: uuid.UUID,
    diet: str | None = None,
    allergens: list[str] | None = None,
    default_budget_inr: int | None = _UNSET,
    city: str | None = None,
    address_line: str | None = _UNSET,
    lat: float | None = None,
    lng: float | None = None,
) -> tuple[Profile, Address | None, int]:
    profile = db.execute(
        select(Profile).where(Profile.user_id == user_id).with_for_update()
    ).scalar_one_or_none()
    if profile is None:
        raise AppError("NOT_FOUND", "Profile not found.", status_code=404)

    address = db.execute(
        select(Address)
        .where(Address.user_id == user_id, Address.is_default.is_(True))
        .with_for_update()
    ).scalar_one_or_none()

    changed_fields: list[str] = []
    now = clock.now()

    if diet is not None:
        profile.diet = normalize_diet(diet)
        changed_fields.append("diet")

    if allergens is not None:
        norm = normalize_allergens(allergens)
        profile.canonical_allergens = norm.canonical
        profile.raw_allergens = norm.raw
        profile.unsupported_allergens = norm.unsupported
        changed_fields.append("allergens")

    if default_budget_inr is not _UNSET:
        if default_budget_inr is not None and default_budget_inr <= 0:
            raise AppError(
                "VALIDATION_ERROR",
                "Budget must be a positive integer in INR.",
                status_code=422,
            )
        profile.default_budget_paise = (
            default_budget_inr * 100 if default_budget_inr is not None else None
        )
        changed_fields.append("default_budget_inr")

    if city is not None or address_line is not _UNSET or lat is not None or lng is not None:
        if address is None:
            if city is None:
                raise AppError(
                    "VALIDATION_ERROR",
                    "City is required when creating a default address.",
                    status_code=422,
                )
            canonical_city = normalize_city(city)
            c_lat, c_lng = CITY_CENTROIDS[canonical_city]
            address = Address(
                user_id=user_id,
                label="Default",
                city=canonical_city,
                lat=c_lat,
                lng=c_lng,
                is_synthetic_centroid=True,
                is_default=True,
                updated_at=now,
            )
            db.add(address)
        elif city is not None:
            canonical_city = normalize_city(city)
            address.city = canonical_city
            if lat is None and lng is None:
                c_lat, c_lng = CITY_CENTROIDS[canonical_city]
                address.lat = c_lat
                address.lng = c_lng
                address.is_synthetic_centroid = True
            changed_fields.append("city")

        if lat is not None or lng is not None:
            if lat is None or lng is None:
                raise AppError(
                    "VALIDATION_ERROR",
                    "Both lat and lng must be provided together.",
                    status_code=422,
                )
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
                raise AppError(
                    "VALIDATION_ERROR",
                    "Coordinates out of valid latitude/longitude bounds.",
                    status_code=422,
                )
            address.lat = lat
            address.lng = lng
            address.is_synthetic_centroid = False
            changed_fields.append("coordinates")

        if address_line is not _UNSET:
            address.address_line = address_line.strip() if address_line else None
            changed_fields.append("address_line")
        address.updated_at = now

    invalidated_count = 0
    if changed_fields:
        profile.profile_version += 1
        profile.updated_at = now

        res = cast(
            CursorResult[Any],
            db.execute(
                update(CheckoutConfirmation)
                .where(
                    CheckoutConfirmation.user_id == user_id,
                    CheckoutConfirmation.status.in_(("PREVIEWED", "HIGH_VALUE_APPROVED")),
                )
                .values(
                    status="INVALIDATED",
                    invalidated_reason="PROFILE_UPDATED",
                )
            ),
        )
        invalidated_count = int(res.rowcount or 0)

        db.add(
            AuditEvent(
                user_id=user_id,
                actor_type="USER",
                event_type="PROFILE_UPDATED",
                entity_type="profile",
                entity_id=str(user_id),
                payload={
                    "changed_fields": changed_fields,
                    "profile_version": profile.profile_version,
                    "invalidated_confirmations": invalidated_count,
                },
                created_at=now,
            )
        )
        db.commit()
        db.refresh(profile)
        if address is not None:
            db.refresh(address)

    return profile, address, invalidated_count
