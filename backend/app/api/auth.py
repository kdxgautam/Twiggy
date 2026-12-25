"""Authentication and eval-token FastAPI endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.rate_limit import SlidingWindowRateLimiter
from app.auth.service import create_eval_token, login_user, signup_user
from app.clock import Clock
from app.config import Settings
from app.db.session import get_db
from app.errors import AppError
from app.profiles.service import serialize_profile

router = APIRouter(prefix="/api", tags=["auth"])


class EvalTokenRequest(BaseModel):
    diet: str
    allergens: list[str] = Field(default_factory=list)
    city: str
    budget: int | None = None


class EvalTokenResponse(BaseModel):
    token: str


class SignupRequest(BaseModel):
    email: str
    password: str = Field(min_length=8)
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    default_budget_inr: int | None = None
    address_line: str | None = None
    lat: float | None = None
    lng: float | None = None


class LoginRequest(BaseModel):
    email: str
    password: str


@router.post("/eval/token", response_model=EvalTokenResponse)
def issue_eval_token(
    payload: EvalTokenRequest,
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> EvalTokenResponse:
    limiter: SlidingWindowRateLimiter = request.app.state.eval_rate_limiter
    clock: Clock = request.app.state.clock
    settings: Settings = request.app.state.settings

    client_ip = request.client.host if request.client is not None else "unknown"
    allowed, retry_after = limiter.allow(client_ip, clock)
    if not allowed:
        raise AppError(
            "RATE_LIMITED",
            "Eval token rate limit exceeded. Retry shortly.",
            status_code=429,
            retryable=True,
            headers={"Retry-After": str(retry_after)},
        )

    _user, token = create_eval_token(
        db,
        settings=settings,
        clock=clock,
        diet=payload.diet,
        allergens=payload.allergens,
        city=payload.city,
        budget_inr=payload.budget,
    )
    return EvalTokenResponse(token=token)


@router.post("/auth/signup", status_code=201)
def signup(
    payload: SignupRequest,
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    user, profile, address, token = signup_user(
        db,
        settings=settings,
        clock=clock,
        email=payload.email,
        password=payload.password,
        diet=payload.diet,
        allergens=payload.allergens,
        city=payload.city,
        default_budget_inr=payload.default_budget_inr,
        address_line=payload.address_line,
        lat=payload.lat,
        lng=payload.lng,
    )
    return {
        "token": token,
        "user_id": str(user.id),
        "profile": serialize_profile(profile, address),
    }


@router.post("/auth/login")
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, str]:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    user, token = login_user(
        db,
        settings=settings,
        clock=clock,
        email=payload.email,
        password=payload.password,
    )
    return {"token": token, "user_id": str(user.id)}
