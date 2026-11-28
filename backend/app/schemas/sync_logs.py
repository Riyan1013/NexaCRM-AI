"""Response schemas for the Sync Logs API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SyncLogOut(BaseModel):
    """One WooCommerce synchronization run record."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Internal sync log identifier.")
    entity_type: Literal["customers", "products", "orders"] = Field(
        description="Entity type that was synchronized."
    )
    sync_mode: Literal["full", "incremental"] = Field(
        description="Synchronization mode."
    )
    triggered_by: Literal["manual", "scheduled", "webhook"] = Field(
        description="What triggered the synchronization run."
    )
    status: Literal["running", "succeeded", "partial", "failed", "abandoned"] = (
        Field(description="Synchronization run status.")
    )
    started_at: datetime = Field(description="Run start time.")
    finished_at: datetime | None = Field(
        description="Run finish time; null while running."
    )
    heartbeat_at: datetime = Field(
        description="Latest heartbeat proving the run is alive."
    )
    lease_seconds: int = Field(
        description="Lease window after which a running sync is abandoned."
    )
    modified_after: datetime | None = Field(
        description="Incremental lower bound used by the run, when any."
    )
    watermark_to: datetime | None = Field(
        description="Upper watermark captured by the run, when any."
    )
    pages_fetched: int = Field(description="Pages fetched from WooCommerce.")
    records_fetched: int = Field(description="Records fetched in total.")
    records_created: int = Field(description="Records created by the run.")
    records_updated: int = Field(description="Records updated by the run.")
    records_skipped: int = Field(description="Records skipped by the run.")
    records_failed: int = Field(description="Records failed in the run.")
    error_message: str | None = Field(
        description="Human-readable error summary, when the run failed."
    )
    error_details: dict[str, Any] | None = Field(
        description=(
            "Sanitized, application-generated error metadata only. Must never "
            "contain credentials, secrets, personal information, or raw "
            "WooCommerce request/response payloads."
        )
    )
    created_at: datetime = Field(description="Row creation time.")
