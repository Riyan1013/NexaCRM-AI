"""API tests for the sync log endpoints of the integrated application.

The repository class is patched at the router's import site
(``app.api.v1.sync_logs.SyncLogRepository``) so tests exercise the HTTP
layer exactly as deployed: request parsing, enum filter validation,
response schemas, pagination envelopes, and error contracts. No database,
WooCommerce, or Gemini access ever happens.
"""

from __future__ import annotations

import unittest
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.models import SyncLog
from app.database.session import get_db
from app.main import create_app
from app.repositories.sync_logs import SyncLogFilters
from app.schemas.sync_logs import SyncLogOut

API = "/api/v1/sync-logs"

FORBIDDEN_RESPONSE_KEYS = {
    "raw_data",
    "email_normalized",
    "guest_identity_key",
    "billing_email_normalized",
    "billing_guest_key",
    "deleted_at",
    "link_reviewed_by",
}


def make_test_settings() -> Settings:
    """Isolated settings; ``_env_file=None`` keeps ``backend/.env`` unread."""
    return Settings(
        _env_file=None,
        app_name="NexaCRM AI Test",
        app_env="testing",
        debug=False,
        cors_origins=["http://localhost:3000"],
        database_url="postgresql://nexa:unit-test-marker@db.example.test/nexacrm",
    )


def make_sync_log_row(**overrides: Any) -> SyncLog:
    """Transient ORM row covering every ``SyncLogOut`` field."""
    values: dict[str, Any] = dict(
        id=uuid4(),
        entity_type="orders",
        sync_mode="incremental",
        triggered_by="scheduled",
        status="succeeded",
        started_at=datetime(2026, 1, 15, 3, 0, 0),
        finished_at=datetime(2026, 1, 15, 3, 4, 0),
        heartbeat_at=datetime(2026, 1, 15, 3, 4, 0),
        lease_seconds=600,
        modified_after=datetime(2026, 1, 14, 3, 0, 0),
        watermark_to=datetime(2026, 1, 15, 3, 0, 0),
        pages_fetched=4,
        records_fetched=210,
        records_created=12,
        records_updated=190,
        records_skipped=8,
        records_failed=0,
        error_message=None,
        error_details=None,
        created_at=datetime(2026, 1, 15, 3, 5, 0),
    )
    values.update(overrides)
    return SyncLog(**values)


class SyncLogApiTestCase(unittest.TestCase):
    """Base fixture: integrated app, stub DB session, patched repository."""

    def setUp(self) -> None:
        self.app = create_app(make_test_settings())
        self.db_session = MagicMock()
        self.db_session.execute = AsyncMock()

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.db_session

        self.app.dependency_overrides[get_db] = override_get_db
        self.addCleanup(self.app.dependency_overrides.clear)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

        patcher = patch(
            "app.api.v1.sync_logs.SyncLogRepository",
            autospec=True,
        )
        self.repository_cls = self.enterContext(patcher)
        self.repository = self.repository_cls.return_value
        self.repository.list = AsyncMock(return_value=([], 0))
        self.repository.get = AsyncMock(return_value=None)


class SyncLogListTests(SyncLogApiTestCase):
    """GET /api/v1/sync-logs."""

    def test_returns_page_envelope(self) -> None:
        row = make_sync_log_row()
        self.repository.list = AsyncMock(return_value=([row], 1))

        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_records"], 1)
        self.assertEqual(body["total_pages"], 1)
        self.assertEqual(len(body["items"]), 1)
        self.assertEqual(set(body["items"][0]), set(SyncLogOut.model_fields))
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(body["items"][0]))

    def test_list_item_fields_serialize(self) -> None:
        row = make_sync_log_row()
        self.repository.list = AsyncMock(return_value=([row], 1))

        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        item = response.json()["items"][0]
        self.assertEqual(item["id"], str(row.id))
        self.assertEqual(item["entity_type"], "orders")
        self.assertEqual(item["sync_mode"], "incremental")
        self.assertEqual(item["triggered_by"], "scheduled")
        self.assertEqual(item["status"], "succeeded")
        self.assertEqual(item["started_at"], "2026-01-15T03:00:00")
        self.assertIsNone(item["error_message"])
        self.assertIsNone(item["error_details"])
        self.assertEqual(item["records_fetched"], 210)

    def test_default_pagination_is_page_1_size_20(self) -> None:
        self.repository.list = AsyncMock(return_value=([], 0))

        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        self.repository_cls.assert_called_once_with(self.db_session)
        self.repository.list.assert_called_once_with(
            page=1,
            page_size=20,
            filters=SyncLogFilters(),
        )

    def test_custom_pagination_is_forwarded(self) -> None:
        self.repository.list = AsyncMock(return_value=([], 26))

        response = self.client.get(API, params={"page": 2, "page_size": 25})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 2)
        self.assertEqual(body["page_size"], 25)
        self.assertEqual(body["total_records"], 26)
        self.assertEqual(body["total_pages"], 2)
        self.repository.list.assert_called_once_with(
            page=2,
            page_size=25,
            filters=SyncLogFilters(),
        )

    def test_filters_are_passed_to_repository(self) -> None:
        self.repository.list = AsyncMock(return_value=([], 0))

        response = self.client.get(
            API,
            params={"entity_type": "orders", "status": "succeeded"},
        )

        self.assertEqual(response.status_code, 200)
        self.repository.list.assert_called_once_with(
            page=1,
            page_size=20,
            filters=SyncLogFilters(entity_type="orders", status="succeeded"),
        )

    def test_every_valid_entity_type_is_accepted(self) -> None:
        for entity_type in ("customers", "products", "orders"):
            with self.subTest(entity_type=entity_type):
                self.repository.list = AsyncMock(return_value=([], 0))

                response = self.client.get(
                    API,
                    params={"entity_type": entity_type},
                )

                self.assertEqual(response.status_code, 200)
                self.repository.list.assert_called_once_with(
                    page=1,
                    page_size=20,
                    filters=SyncLogFilters(
                        entity_type=entity_type,  # type: ignore[arg-type]
                        status=None,
                    ),
                )

    def test_every_valid_status_is_accepted(self) -> None:
        for status in ("running", "succeeded", "partial", "failed", "abandoned"):
            with self.subTest(status=status):
                self.repository.list = AsyncMock(return_value=([], 0))

                response = self.client.get(API, params={"status": status})

                self.assertEqual(response.status_code, 200)
                self.repository.list.assert_called_once_with(
                    page=1,
                    page_size=20,
                    filters=SyncLogFilters(
                        entity_type=None,
                        status=status,  # type: ignore[arg-type]
                    ),
                )

    def test_invalid_entity_type_returns_422(self) -> None:
        for entity_type in ("carts", "Customers", ""):
            with self.subTest(entity_type=entity_type):
                response = self.client.get(
                    API,
                    params={"entity_type": entity_type},
                )

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()

    def test_invalid_status_returns_422(self) -> None:
        for status in ("queued", "SUCCEEDED", ""):
            with self.subTest(status=status):
                response = self.client.get(API, params={"status": status})

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()

    def test_invalid_pagination_returns_422(self) -> None:
        for params in ({"page": 0}, {"page_size": 0}, {"page_size": 101}):
            with self.subTest(params=params):
                response = self.client.get(API, params=params)

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()


class SyncLogDetailTests(SyncLogApiTestCase):
    """GET /api/v1/sync-logs/{sync_log_id}."""

    def test_returns_complete_record(self) -> None:
        row = make_sync_log_row()
        self.repository.get = AsyncMock(return_value=row)

        response = self.client.get(f"{API}/{row.id}")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), set(SyncLogOut.model_fields))
        self.assertEqual(body["id"], str(row.id))
        self.assertEqual(body["entity_type"], "orders")
        self.assertEqual(body["status"], "succeeded")
        self.assertEqual(body["started_at"], "2026-01-15T03:00:00")
        self.assertEqual(body["finished_at"], "2026-01-15T03:04:00")
        self.assertEqual(body["pages_fetched"], 4)
        self.assertEqual(body["records_created"], 12)
        self.assertEqual(body["records_updated"], 190)
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(body))
        self.repository.get.assert_called_once_with(row.id)

    def test_unknown_sync_log_returns_404(self) -> None:
        sync_log_id = UUID("00000000-0000-4000-8000-000000000201")
        self.repository.get = AsyncMock(return_value=None)

        response = self.client.get(f"{API}/{sync_log_id}")

        self.assertEqual(response.status_code, 404)
        self.assertIn(str(sync_log_id), response.json()["detail"])
        self.repository.get.assert_called_once_with(sync_log_id)

    def test_invalid_uuid_returns_422(self) -> None:
        response = self.client.get(f"{API}/not-a-uuid")

        self.assertEqual(response.status_code, 422)
        self.repository_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
