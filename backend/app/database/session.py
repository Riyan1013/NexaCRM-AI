"""Asynchronous SQLAlchemy database resources for NexaCRM AI."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings

DatabaseSessionFactory = async_sessionmaker[AsyncSession]

PSYCOPG_SCHEME = "postgresql+psycopg://"


def normalize_database_url(url: str) -> str:
    """Ensure PostgreSQL URLs select SQLAlchemy's async Psycopg 3 driver.

    Supabase commonly provides ``postgresql://`` URLs. SQLAlchemy would treat
    that scheme as synchronous, so bare PostgreSQL schemes are upgraded here.
    Explicit driver schemes such as ``postgresql+psycopg://`` are preserved.
    """
    if url.startswith("postgresql://"):
        return PSYCOPG_SCHEME + url[len("postgresql://") :]
    if url.startswith("postgres://"):
        return PSYCOPG_SCHEME + url[len("postgres://") :]
    return url


def create_engine(settings: Settings) -> AsyncEngine:
    """Create the application's asynchronous SQLAlchemy engine.

    Engine creation does not open a database connection. Connections are only
    established when a session executes a statement.
    """
    return create_async_engine(
        normalize_database_url(settings.database_url),
        echo=False,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.db_pool_recycle,
        connect_args={"connect_timeout": settings.db_connect_timeout},
    )


def create_session_factory(engine: AsyncEngine) -> DatabaseSessionFactory:
    """Create an async session factory bound to the supplied engine."""
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a request-scoped database session.

    The session factory is initialized during FastAPI lifespan startup and
    stored on ``app.state``. The context manager guarantees that the session
    and its connection are released after the request completes.
    """
    session_factory: DatabaseSessionFactory | None = getattr(
        request.app.state,
        "db_session_factory",
        None,
    )
    if session_factory is None:
        raise RuntimeError("Database session factory is not initialized")

    async with session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
