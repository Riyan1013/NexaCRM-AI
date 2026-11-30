"""Tests for the synchronization-run logging shared by the WooCommerce services.

These tests never touch a database. They verify the status mapping, the
PII-safe error summaries, and the exact row values passed to the sync-log
insert.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from app.services.sync_logging import (
    DEFAULT_LEASE_SECONDS,
    SyncLogRecord,
    failure_message,
    invalid_records_message,
    record_sync_log,
    resolve_sync_status,
    safe_error_details,
)


class SyncStatusTests(unittest.TestCase):
    """Final status is derived from persisted and failed record counts."""

    def test_run_without_failures_succeeded(self) -> None:
        self.assertEqual(
            resolve_sync_status(created=1, updated=2, failed=0),
            "succeeded",
        )
        self.assertEqual(
            resolve_sync_status(created=0, updated=0, failed=0),
            "succeeded",
        )

    def test_run_with_some_persisted_records_is_partial(self) -> None:
        self.assertEqual(
            resolve_sync_status(created=1, updated=0, failed=1),
            "partial",
        )
        self.assertEqual(
            resolve_sync_status(created=0, updated=2, failed=3),
            "partial",
        )

    def test_run_with_no_persisted_records_and_failures_failed(self) -> None:
        self.assertEqual(
            resolve_sync_status(created=0, updated=0, failed=2),
            "failed",
        )


class SafeErrorSummaryTests(unittest.TestCase):
    """Stored error text contains only application-generated information."""

    def test_failure_message_uses_only_the_exception_type(self) -> None:
        exc = RuntimeError("secret@example.com +1 555 0100")

        message = failure_message("customers", exc)

        self.assertIn("customers", message)
        self.assertIn("RuntimeError", message)
        self.assertNotIn("secret@example.com", message)
        self.assertNotIn("555", message)

    def test_invalid_records_message_has_no_record_details(self) -> None:
        self.assertEqual(
            invalid_records_message(3),
            "3 record(s) failed validation.",
        )

    def test_error_details_are_optional_and_sanitized(self) -> None:
        self.assertIsNone(safe_error_details())
        self.assertEqual(
            safe_error_details(invalid_records=2),
            {"invalid_records": 2},
        )
        self.assertEqual(
            safe_error_details(error_type="RuntimeError"),
            {"error_type": "RuntimeError"},
        )
        self.assertEqual(
            safe_error_details(error_type="RuntimeError", invalid_records=1),
            {"error_type": "RuntimeError", "invalid_records": 1},
        )


class RecordSyncLogTests(unittest.IsolatedAsyncioTestCase):
    """The shared recorder inserts one completed run row."""

    async def test_inserts_one_completed_run(self) -> None:
        session = AsyncMock()
        started = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        finished = started + timedelta(seconds=5)

        await record_sync_log(
            session,
            SyncLogRecord(
                entity_type="orders",
                sync_mode="incremental",
                triggered_by="scheduled",
                started_at=started,
                finished_at=finished,
                status="partial",
                pages_fetched=2,
                records_fetched=10,
                records_created=4,
                records_updated=3,
                records_skipped=1,
                records_failed=2,
                error_message="2 record(s) failed validation.",
                error_details={"invalid_records": 2},
                modified_after=started,
            ),
        )

        session.execute.assert_awaited_once()
        statement = session.execute.await_args.args[0]
        self.assertEqual(statement.table.name, "sync_logs")

        params = statement.compile().params
        self.assertEqual(params["entity_type"], "orders")
        self.assertEqual(params["sync_mode"], "incremental")
        self.assertEqual(params["triggered_by"], "scheduled")
        self.assertEqual(params["status"], "partial")
        self.assertEqual(params["started_at"], started)
        self.assertEqual(params["finished_at"], finished)
        self.assertEqual(params["heartbeat_at"], finished)
        self.assertEqual(params["lease_seconds"], DEFAULT_LEASE_SECONDS)
        self.assertEqual(params["modified_after"], started)
        self.assertIsNone(params["watermark_to"])
        self.assertEqual(params["pages_fetched"], 2)
        self.assertEqual(params["records_fetched"], 10)
        self.assertEqual(params["records_created"], 4)
        self.assertEqual(params["records_updated"], 3)
        self.assertEqual(params["records_skipped"], 1)
        self.assertEqual(params["records_failed"], 2)
        self.assertEqual(
            params["error_message"],
            "2 record(s) failed validation.",
        )
        self.assertEqual(params["error_details"], {"invalid_records": 2})

    async def test_clean_run_has_no_error_fields(self) -> None:
        session = AsyncMock()
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        await record_sync_log(
            session,
            SyncLogRecord(
                entity_type="products",
                sync_mode="full",
                started_at=now,
                finished_at=now,
                status="succeeded",
            ),
        )

        params = session.execute.await_args.args[0].compile().params
        self.assertEqual(params["status"], "succeeded")
        self.assertIsNone(params["modified_after"])
        self.assertIsNone(params["error_message"])
        self.assertIsNone(params["error_details"])


if __name__ == "__main__":
    unittest.main()
