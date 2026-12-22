"""Authentication domain service: signup, login, and isolated eval user provisioning."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.security import create_access_token, hash_password, verify_password
from app.clock import Clock
from app.config import Settings
from app.db.models import Address, AuditEvent, Profile, User
from app.errors import AppError
from app.profiles.normalization import (
    CITY_CENTROIDS,
    normalize_allergens,
    normalize_city,
    normalize_diet,
)


def _resolve_coordinates(
    city: str,
    lat: float | None,
    lng: float | None,
) -> tuple[float, float, bool]:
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
        return lat, lng, False

    centroid_lat, centroid_lng = CITY_CENTROIDS[city]
    return centroid_lat, centroid_lng, True


def signup_user(
    db: Session,
    *,
    settings: Settings,
    clock: Clock,
    email: str,
    password: str,
    diet: str,
    allergens: list[str],
    city: str,
    default_budget_inr: int | None = None,
    address_line: str | None = None,
    lat: float | None = None,
    lng: float | None = None,
) -> tuple[User, Profile, Address, str]:
    normalized_email = email.strip().lower()
    if "@" not in normalized_email or len(normalized_email) < 5:
        raise AppError("VALIDATION_ERROR", "Invalid email address.", status_code=422)
    if len(password) < 8:
        raise AppError(
            "VALIDATION_ERROR",
            "Password must be at least 8 characters long.",
            status_code=422,
        )
    if default_budget_inr is not None and default_budget_inr <= 0:
        raise AppError(
            "VALIDATION_ERROR",
            "Budget must be a positive integer in INR.",
            status_code=422,
        )

    canonical_diet = normalize_diet(diet)
    canonical_city = normalize_city(city)
    norm_allergens = normalize_allergens(allergens)
    addr_lat, addr_lng, is_centroid = _resolve_coordinates(canonical_city, lat, lng)
    now = clock.now()

    existing = db.execute(
        select(User.id).where(func.lower(User.email) == normalized_email)
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            "VALIDATION_ERROR",
            "An account with this email already exists.",
            status_code=409,
        )

    user = User(
        email=normalized_email,
        password_hash=hash_password(password),
        is_eval_user=False,
        created_at=now,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "VALIDATION_ERROR",
            "An account with this email already exists.",
            status_code=409,
        ) from exc

    profile = Profile(
        user_id=user.id,
        diet=canonical_diet,
        canonical_allergens=norm_allergens.canonical,
        raw_allergens=norm_allergens.raw,
        unsupported_allergens=norm_allergens.unsupported,
        default_budget_paise=default_budget_inr * 100 if default_budget_inr is not None else None,
        profile_version=1,
        updated_at=now,
    )
    address = Address(
        user_id=user.id,
        label="Default",
        city=canonical_city,
        address_line=address_line.strip() if address_line else None,
        lat=addr_lat,
        lng=addr_lng,
        is_synthetic_centroid=is_centroid,
        is_default=True,
        updated_at=now,
    )
    audit = AuditEvent(
        user_id=user.id,
        actor_type="USER",
        event_type="USER_SIGNUP",
        entity_type="user",
        entity_id=str(user.id),
        payload={
            "diet": canonical_diet,
            "city": canonical_city,
            "canonical_allergens": norm_allergens.canonical,
            "unsupported_allergens": norm_allergens.unsupported,
        },
        created_at=now,
    )
    db.add_all([profile, address, audit])
    db.commit()
    db.refresh(user)
    db.refresh(profile)
    db.refresh(address)

    token = create_access_token(user.id, is_eval_user=False, settings=settings, clock=clock)
    return user, profile, address, token


def login_user(
    db: Session,
    *,
    settings: Settings,
    clock: Clock,
    email: str,
    password: str,
) -> tuple[User, str]:
    normalized_email = email.strip().lower()
    user = db.execute(
        select(User).where(
            func.lower(User.email) == normalized_email,
            User.is_eval_user.is_(False),
        )
    ).scalar_one_or_none()

    if user is None or not user.password_hash or not verify_password(user.password_hash, password):
        raise AppError("UNAUTHENTICATED", "Invalid email or password.", status_code=401)

    token = create_access_token(user.id, is_eval_user=False, settings=settings, clock=clock)
    return user, token


def create_eval_token(
    db: Session,
    *,
    settings: Settings,
    clock: Clock,
    diet: str,
    allergens: list[str],
    city: str,
    budget_inr: int | None = None,
) -> tuple[User, str]:
    if budget_inr is not None and budget_inr <= 0:
        raise AppError(
            "VALIDATION_ERROR",
            "Budget must be a positive integer in INR.",
            status_code=422,
        )

    canonical_diet = normalize_diet(diet)
    canonical_city = normalize_city(city)
    norm_allergens = normalize_allergens(allergens)
    centroid_lat, centroid_lng = CITY_CENTROIDS[canonical_city]
    now = clock.now()

    user = User(email=None, password_hash=None, is_eval_user=True, created_at=now)
    db.add(user)
    db.flush()

    profile = Profile(
        user_id=user.id,
        diet=canonical_diet,
        canonical_allergens=norm_allergens.canonical,
        raw_allergens=norm_allergens.raw,
        unsupported_allergens=norm_allergens.unsupported,
        default_budget_paise=budget_inr * 100 if budget_inr is not None else None,
        profile_version=1,
        updated_at=now,
    )
    address = Address(
        user_id=user.id,
        label="Eval Default",
        city=canonical_city,
        address_line=None,
        lat=centroid_lat,
        lng=centroid_lng,
        is_synthetic_centroid=True,
        is_default=True,
        updated_at=now,
    )
    audit = AuditEvent(
        user_id=user.id,
        actor_type="EVAL",
        event_type="EVAL_USER_CREATED",
        entity_type="user",
        entity_id=str(user.id),
        payload={
            "diet": canonical_diet,
            "city": canonical_city,
            "canonical_allergens": norm_allergens.canonical,
            "unsupported_allergens": norm_allergens.unsupported,
            "default_budget_inr": budget_inr,
        },
        created_at=now,
    )
    db.add_all([profile, address, audit])
    db.commit()

    token = create_access_token(user.id, is_eval_user=True, settings=settings, clock=clock)
    return user, token
