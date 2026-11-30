"""Shared synchronization-run logging for the WooCommerce services.

The services call :func:`record_sync_log` inside their own transaction so a
successful run commits its data and its log atomically. When a run fails, the
service rolls the synchronization transaction back first, then records the
failure through a new transaction. This keeps the failure row out of the
rolled-back transaction and prevents it from being erased with the data.

Only aggregate counters and exception class names are stored. Exception
messages, request/response payloads, credentials, and customer data are never
written to ``sync_logs``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.sync_logs import SyncLogRepository

EntityType = Literal["customers", "products", "orders"]
SyncMode = Literal["full", "incremental"]
SyncStatus = Literal["succeeded", "partial", "failed"]
TriggeredBy = Literal["manual", "scheduled", "webhook"]

DEFAULT_LEASE_SECONDS = 300


def resolve_sync_status(
    *,
    created: int,
    updated: int,
    failed: int,
) -> SyncStatus:
    """Return the final run status from its persisted and failed counts.

    A run with no failures succeeded. If some records were persisted and others
    failed, the run is partial. If nothing was persisted and at least one
    record failed, the run failed.
    """

    if failed <= 0:
        return "succeeded"
    if created + updated > 0:
        return "partial"
    return "failed"


def invalid_records_message(failed: int) -> str:
    """Build a PII-safe summary for records rejected during validation."""
    return f"{failed} record(s) failed validation."


def failure_message(entity_type: EntityType, exc: BaseException) -> str:
    """Build a PII-safe summary using only the exception class name."""
    return (
        f"WooCommerce {entity_type} synchronization failed "
        f"({type(exc).__name__})."
    )


def safe_error_details(
    *,
    error_type: str | None = None,
    invalid_records: int = 0,
) -> dict[str, Any] | None:
    """Return sanitized, application-generated error metadata."""
    details: dict[str, Any] = {}
    if invalid_records:
        details["invalid_records"] = invalid_records
    if error_type:
        details["error_type"] = error_type
    return details or None


@dataclass(frozen=True, slots=True)
class SyncLogRecord:
    """Final counters and timestamps for one synchronization attempt."""

    entity_type: EntityType
    sync_mode: SyncMode
    started_at: datetime
    finished_at: datetime
    status: SyncStatus
    pages_fetched: int = 0
    records_fetched: int = 0
    records_created: int = 0
    records_updated: int = 0
    records_skipped: int = 0
    records_failed: int = 0
    error_message: str | None = None
    error_details: dict[str, Any] | None = None
    modified_after: datetime | None = None
    triggered_by: TriggeredBy = "manual"


async def record_sync_log(
    session: AsyncSession,
    record: SyncLogRecord,
) -> None:
    """Insert the final run row into the caller's current transaction."""
    await SyncLogRepository(session).record(
        entity_type=record.entity_type,
        sync_mode=record.sync_mode,
        triggered_by=record.triggered_by,
        status=record.status,
        started_at=record.started_at,
        finished_at=record.finished_at,
        heartbeat_at=record.finished_at,
        lease_seconds=DEFAULT_LEASE_SECONDS,
        modified_after=record.modified_after,
        watermark_to=None,
        pages_fetched=record.pages_fetched,
        records_fetched=record.records_fetched,
        records_created=record.records_created,
        records_updated=record.records_updated,
        records_skipped=record.records_skipped,
        records_failed=record.records_failed,
        error_message=record.error_message,
        error_details=record.error_details,
    )
