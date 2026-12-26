"""FastAPI application factory for Twiggy Genie."""

from __future__ import annotations

import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from starlette.datastructures import URLPath
from starlette.routing import BaseRoute, Match
from starlette.types import ASGIApp, Receive, Scope, Send

from app.agent.llm import (
    FallbackModelAdapter,
    GeminiModelAdapter,
    ModelAdapter,
    OpenAICompatibleModelAdapter,
    ScriptedModelAdapter,
)
from app.agent.mcp_bridge import MCPToolBridge
from app.agent.workflow import GenieWorkflow
from app.api.auth import router as auth_router
from app.api.cart import router as cart_router
from app.api.catalogue import router as catalogue_router
from app.api.chat import router as chat_router
from app.api.checkout import router as checkout_router
from app.api.group_orders import router as group_orders_router
from app.api.health import router as health_router
from app.api.orders import router as orders_router
from app.api.profile import router as profile_router
from app.api.voice import router as voice_router
from app.auth.rate_limit import SlidingWindowRateLimiter
from app.clock import Clock, SystemClock
from app.config import Settings, get_settings
from app.db.session import get_engine, make_session_factory, normalize_psycopg_url
from app.errors import register_error_handlers
from app.mcp.auth_middleware import MCPAuthMiddleware
from app.mcp.server import create_mcp_server
from app.observability.mlflow_setup import configure_mlflow


class _ExactPathASGIRoute(BaseRoute):
    def __init__(self, paths: frozenset[str], app: ASGIApp) -> None:
        self.paths = paths
        self.app = app

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] == "http" and scope.get("path") in self.paths:
            return Match.FULL, {}
        return Match.NONE, {}

    def url_path_for(self, name: str, /, **path_params: object) -> URLPath:
        raise NotImplementedError

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)


def _psycopg_conninfo(sqlalchemy_url: str) -> str:
    return normalize_psycopg_url(sqlalchemy_url)


def _prefer_ipv4() -> None:
    orig = socket.getaddrinfo

    def _ipv4_getaddrinfo(
        host: Any,
        port: Any,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[Any]:
        _ = family
        return orig(host, port, socket.AF_INET, type, proto, flags)

    socket.getaddrinfo = _ipv4_getaddrinfo  # type: ignore[assignment]


def _default_model_adapter(cfg: Settings) -> ModelAdapter:
    gemini_adapter: ModelAdapter | None = None
    if cfg.google_genai_use_vertexai and cfg.google_cloud_project:
        _prefer_ipv4()
        gemini_adapter = GeminiModelAdapter(
            use_vertexai=True,
            project=cfg.google_cloud_project,
            location=cfg.google_cloud_location,
            model_id=cfg.llm_model,
            temperature=cfg.llm_temperature,
            thinking_level=cfg.llm_thinking_level,
        )
    elif cfg.gemini_api_key is not None and cfg.gemini_api_key.get_secret_value().strip():
        gemini_adapter = GeminiModelAdapter(
            api_key=cfg.gemini_api_key.get_secret_value(),
            model_id=cfg.llm_model,
            temperature=cfg.llm_temperature,
            thinking_level=cfg.llm_thinking_level,
        )

    if (
        cfg.superlinked_api_url
        and cfg.superlinked_api_url.strip()
        and cfg.superlinked_api_key is not None
        and cfg.superlinked_api_key.get_secret_value().strip()
    ):
        _prefer_ipv4()
        superlinked_adapter = OpenAICompatibleModelAdapter(
            base_url=cfg.superlinked_api_url,
            api_key=cfg.superlinked_api_key.get_secret_value(),
            model_id=cfg.superlinked_model,
            temperature=cfg.llm_temperature,
            timeout_seconds=cfg.superlinked_timeout_seconds,
            provider="superlinked",
        )
        if gemini_adapter is not None:
            return FallbackModelAdapter(primary=superlinked_adapter, fallback=gemini_adapter)
        return superlinked_adapter

    if gemini_adapter is not None:
        return gemini_adapter
    return ScriptedModelAdapter()


def create_app(
    settings: Settings | None = None,
    clock: Clock | None = None,
    model_adapter: ModelAdapter | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    clk = clock or SystemClock()
    engine = get_engine(cfg.database_url)
    session_factory = make_session_factory(engine)
    mcp_server = create_mcp_server(
        settings=cfg,
        clock=clk,
        session_factory=session_factory,
    )
    mcp_bridge = MCPToolBridge(mcp_server)
    mcp_raw_app = mcp_server.streamable_http_app()
    mcp_authed_app = MCPAuthMiddleware(
        mcp_raw_app,
        settings=cfg,
        clock=clk,
        session_factory=session_factory,
    )
    adapter = model_adapter or _default_model_adapter(cfg)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
            conninfo=_psycopg_conninfo(cfg.database_url),
            min_size=0,
            max_size=10,
            max_idle=120,
            check=AsyncConnectionPool.check_connection,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
            open=False,
        )
        await pool.open()
        checkpointer = AsyncPostgresSaver(pool)
        await checkpointer.setup()
        app_instance.state.checkpoint_pool = pool
        app_instance.state.genie_checkpointer = checkpointer
        app_instance.state.mlflow_active = configure_mlflow(cfg)
        app_instance.state.genie_workflow = GenieWorkflow(
            mcp_bridge=mcp_bridge,
            model_adapter=adapter,
            model_adapter_provider=lambda: app_instance.state.agent_model_adapter,
            checkpointer=checkpointer,
        )
        async with mcp_server.session_manager.run():
            try:
                yield
            finally:
                await pool.close()
                engine.dispose()

    app = FastAPI(
        title="Twiggy Genie API",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.clock = clk
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.mcp_server = mcp_server
    app.state.mcp_bridge = mcp_bridge
    app.state.agent_model_adapter = adapter
    app.state.eval_rate_limiter = SlidingWindowRateLimiter(
        max_requests=cfg.eval_token_rate_limit_per_minute,
        window_seconds=60,
    )
    app.state.group_rate_limiter = SlidingWindowRateLimiter(
        max_requests=60,
        window_seconds=60,
    )

    register_error_handlers(app)
    cors_list = [o.strip() for o in cfg.cors_origins.split(",") if o.strip()]
    if cors_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_list,
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Accept",
                "Last-Event-ID",
                "X-Group-Participant-Token",
            ],
        )
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(profile_router)
    app.include_router(catalogue_router)
    app.include_router(cart_router)
    app.include_router(group_orders_router)
    app.include_router(checkout_router)
    app.include_router(orders_router)
    app.include_router(chat_router)
    app.include_router(voice_router)
    # Register /mcp and /mcp/ directly with zero trailing-slash 307 redirect.
    app.router.routes.append(
        _ExactPathASGIRoute(frozenset({"/mcp", "/mcp/"}), mcp_authed_app)
    )
    return app


app = create_app()
