"""FastAPI application factory for Twiggy Genie."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.auth import router as auth_router
from app.api.cart import router as cart_router
from app.api.catalogue import router as catalogue_router
from app.api.checkout import router as checkout_router
from app.api.health import router as health_router
from app.api.orders import router as orders_router
from app.api.profile import router as profile_router
from app.auth.rate_limit import SlidingWindowRateLimiter
from app.clock import Clock, SystemClock
from app.config import Settings, get_settings
from app.db.session import get_engine, make_session_factory
from app.errors import register_error_handlers


def create_app(settings: Settings | None = None, clock: Clock | None = None) -> FastAPI:
    cfg = settings or get_settings()
    engine = get_engine(cfg.database_url)
    session_factory = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        title="Twiggy Genie API",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.clock = clock or SystemClock()
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.eval_rate_limiter = SlidingWindowRateLimiter(
        max_requests=cfg.eval_token_rate_limit_per_minute,
        window_seconds=60,
    )

    register_error_handlers(app)
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(profile_router)
    app.include_router(catalogue_router)
    app.include_router(cart_router)
    app.include_router(checkout_router)
    app.include_router(orders_router)
    return app


app = create_app()
