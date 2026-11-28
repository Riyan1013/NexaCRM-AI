"""Readiness endpoint tests using mocked database sessions."""

from __future__ import annotations

import unittest
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.database.session import get_db
from app.main import APP_VERSION, create_app


class ReadinessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = Settings(
            _env_file=None,
            app_name="NexaCRM AI Test",
            app_env="testing",
            debug=False,
            cors_origins=["http://localhost:3000"],
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.addCleanup(self.app.dependency_overrides.clear)

    def _override_database(self, session: AsyncMock) -> None:
        async def override_get_db() -> AsyncIterator[AsyncSession]:
            yield session  # type: ignore[misc]

        self.app.dependency_overrides[get_db] = override_get_db

    def test_readiness_returns_200_when_database_is_available(self) -> None:
        session = AsyncMock()
        self._override_database(session)

        response = self.client.get("/health/ready")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "status": "ready",
                "service": "NexaCRM AI Test",
                "version": APP_VERSION,
                "environment": "testing",
            },
        )
        session.execute.assert_awaited_once()
        statement = session.execute.await_args.args[0]
        self.assertEqual(str(statement), "SELECT 1")

    def test_readiness_returns_503_when_database_is_unavailable(self) -> None:
        session = AsyncMock()
        session.execute.side_effect = SQLAlchemyError(
            "sensitive internal database detail"
        )
        self._override_database(session)

        with self.assertLogs("app.main", level="WARNING") as captured_logs:
            response = self.client.get("/health/ready")

        self.assertIn("Database readiness check failed", captured_logs.output[0])
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {
                "status": "unavailable",
                "service": "NexaCRM AI Test",
                "version": APP_VERSION,
                "environment": "testing",
            },
        )
        self.assertNotIn("sensitive internal database detail", response.text)
        self.assertNotIn("postgres", response.text.lower())
        self.assertNotIn("password", response.text.lower())

    def test_basic_health_remains_independent_of_database(self) -> None:
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")


if __name__ == "__main__":
    unittest.main()
