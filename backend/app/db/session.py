"""SQLAlchemy engine and session management."""

from __future__ import annotations

from collections.abc import Generator

from fastapi import Request
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker


def normalize_sqlalchemy_url(database_url: str) -> str:
    """Normalize postgres:// or postgresql:// URLs to SQLAlchemy psycopg v3 dialect."""
    if database_url.startswith("postgres://"):
        return "postgresql+psycopg://" + database_url.removeprefix("postgres://")
    if database_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + database_url.removeprefix("postgresql://")
    return database_url


def normalize_psycopg_url(database_url: str) -> str:
    """Normalize SQLAlchemy or postgres:// URLs for direct psycopg3 / AsyncConnectionPool."""
    if database_url.startswith("postgresql+psycopg://"):
        return "postgresql://" + database_url.removeprefix("postgresql+psycopg://")
    if database_url.startswith("postgres://"):
        return "postgresql://" + database_url.removeprefix("postgres://")
    return database_url


def get_engine(database_url: str) -> Engine:
    # prepare_threshold=0 keeps psycopg3 compatible with Neon PgBouncer transaction pooling.
    return create_engine(
        normalize_sqlalchemy_url(database_url),
        pool_pre_ping=True,
        pool_recycle=240,
        connect_args={"prepare_threshold": 0},
        future=True,
    )


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def check_db_ready(engine: Engine) -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def get_db(request: Request) -> Generator[Session, None, None]:
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    with session_factory() as session:
        yield session
