"""Database engine, session factory, and dependency tests."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.database.session import (
    create_engine,
    create_session_factory,
    get_db,
    normalize_database_url,
)
from app.main import create_app


class DatabaseConfigurationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.settings = Settings(
            _env_file=None,
            database_url="postgresql+psycopg://test:test@localhost:5432/testdb",
            db_pool_size=3,
            db_max_overflow=2,
            db_pool_timeout=10,
            db_pool_recycle=120,
            db_connect_timeout=7,
        )
        self.engine = create_engine(self.settings)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_engine_uses_psycopg_async_driver(self) -> None:
        self.assertIsInstance(self.engine, AsyncEngine)
        self.assertEqual(self.engine.url.drivername, "postgresql+psycopg")

    def test_bare_postgresql_urls_are_upgraded_to_psycopg(self) -> None:
        self.assertEqual(
            normalize_database_url("postgresql://user:pass@host:5432/db"),
            "postgresql+psycopg://user:pass@host:5432/db",
        )
        self.assertEqual(
            normalize_database_url("postgres://user:pass@host:5432/db"),
            "postgresql+psycopg://user:pass@host:5432/db",
        )
        explicit = "postgresql+psycopg://user:pass@host:5432/db"
        self.assertEqual(normalize_database_url(explicit), explicit)

    async def test_engine_pool_configuration(self) -> None:
        self.assertTrue(self.engine.pool._pre_ping)
        self.assertEqual(self.engine.pool._max_overflow, 2)
        self.assertEqual(self.engine.pool._timeout, 10)
        self.assertEqual(self.engine.pool._recycle, 120)
        self.assertEqual(self.engine.pool._pool.maxsize, 3)

    async def test_session_factory_creates_async_sessions(self) -> None:
        factory = create_session_factory(self.engine)

        self.assertIsInstance(factory, async_sessionmaker)
        async with factory() as session:
            self.assertIsInstance(session, AsyncSession)


class GetDbTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_is_closed_after_dependency_finishes(self) -> None:
        class FakeSession:
            def __init__(self) -> None:
                self.closed = False

            async def __aenter__(self) -> "FakeSession":
                return self

            async def __aexit__(self, exc_type, exc, tb) -> bool:
                self.closed = True
                return False

            async def rollback(self) -> None:
                return None

        fake_session = FakeSession()
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    db_session_factory=lambda: fake_session,
                )
            )
        )

        dependency = get_db(request)  # type: ignore[arg-type]
        session = await anext(dependency)

        self.assertIs(session, fake_session)
        with self.assertRaises(StopAsyncIteration):
            await anext(dependency)
        self.assertTrue(fake_session.closed)

    async def test_session_rolls_back_and_closes_on_error(self) -> None:
        class FakeSession:
            def __init__(self) -> None:
                self.closed = False
                self.rolled_back = False

            async def __aenter__(self) -> "FakeSession":
                return self

            async def __aexit__(self, exc_type, exc, tb) -> bool:
                self.closed = True
                return False

            async def rollback(self) -> None:
                self.rolled_back = True

        fake_session = FakeSession()
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    db_session_factory=lambda: fake_session,
                )
            )
        )

        dependency = get_db(request)  # type: ignore[arg-type]
        await anext(dependency)

        with self.assertRaises(RuntimeError):
            await dependency.athrow(RuntimeError("test failure"))

        self.assertTrue(fake_session.rolled_back)
        self.assertTrue(fake_session.closed)


class LifespanTests(unittest.TestCase):
    def test_lifespan_initializes_and_disposes_database_resources(self) -> None:
        settings = Settings(
            _env_file=None,
            database_url="postgresql+psycopg://test:test@localhost:5432/testdb",
        )
        app = create_app(settings)

        with TestClient(app) as client:
            self.assertIsNotNone(app.state.db_engine)
            self.assertIsNotNone(app.state.db_session_factory)
            self.assertEqual(client.get("/health").status_code, 200)

        self.assertIsNone(app.state.db_engine)
        self.assertIsNone(app.state.db_session_factory)


if __name__ == "__main__":
    unittest.main()
