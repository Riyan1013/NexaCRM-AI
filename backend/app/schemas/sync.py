"""Response schemas for the WooCommerce synchronization API.

These models expose only aggregate counters, timing, and the sanitized error
summaries produced by the synchronization services (a WooCommerce record ID and
a fixed message such as ``"WooCommerce product failed validation."``). They
never carry credentials, customer data, raw WooCommerce payloads, exception
text, or database error details.

Adding a field here is a deliberate API change: the router tests assert the
exact set of keys returned by each endpoint.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

SyncRunStatus = Literal["succeeded", "partial", "failed"]


class SyncErrorOut(BaseModel):
    """One rejected record, described without personal data."""

    woo_id: int | None = Field(
        description="WooCommerce ID of the rejected record, when it could be read.",
    )
    message: str = Field(
        description="Fixed, application-generated summary of why it was rejected.",
    )


class SyncRunOut(BaseModel):
    """Fields shared by every synchronization result."""

    status: SyncRunStatus = Field(
        description=(
            "Run outcome, computed exactly as for the sync_logs row: 'succeeded' "
            "(no invalid records), 'partial' (some records stored, some rejected) "
            "or 'failed' (records were rejected and nothing was stored)."
        ),
    )
    successful: bool = Field(description="True when no record was rejected.")
    started_at: datetime
    completed_at: datetime | None
    duration_seconds: float | None = Field(
        description="Wall-clock duration of the run, when it completed.",
    )
    pages_processed: int = Field(ge=0, description="WooCommerce pages fetched.")
    records_received: int = Field(
        ge=0, description="Records returned by WooCommerce, valid or not.",
    )
    records_skipped: int = Field(
        ge=0, description="Duplicate records inside a page that were collapsed.",
    )
    invalid_records: int = Field(
        ge=0, description="Records rejected by validation and not stored.",
    )
    error_count: int = Field(ge=0, description="Total number of rejected records.")
    errors: list[SyncErrorOut] = Field(
        description="The first rejected records (the list is capped; see error_count).",
    )
    errors_truncated: bool = Field(
        description="True when error_count is larger than the number of errors listed.",
    )


class ProductSyncOut(SyncRunOut):
    """Result of ``POST /sync/products``."""

    products_fetched: int = Field(ge=0)
    products_created: int = Field(ge=0)
    products_updated: int = Field(ge=0)


class CustomerSyncOut(SyncRunOut):
    """Result of ``POST /sync/customers`` (registered customers only)."""

    customers_fetched: int = Field(ge=0)
    customers_created: int = Field(ge=0)
    customers_updated: int = Field(ge=0)


class OrderSyncOut(SyncRunOut):
    """Result of ``POST /sync/orders``."""

    orders_fetched: int = Field(ge=0)
    orders_created: int = Field(ge=0)
    orders_updated: int = Field(ge=0)
    items_created: int = Field(ge=0)
    items_updated: int = Field(ge=0)
    items_deleted: int = Field(ge=0)
    guests_created: int = Field(ge=0)
    guests_reused: int = Field(ge=0)
    orders_ambiguous_guest: int = Field(ge=0)
    orders_unlinked: int = Field(ge=0)
    orders_relinked: int = Field(ge=0)
    orders_link_preserved: int = Field(ge=0)


class SyncErrorResponse(BaseModel):
    """Body of every non-2xx response from the sync API.

    ``detail`` is a fixed human-readable sentence. ``error_code`` is a stable
    machine-readable identifier (absent on authentication failures).
    """

    detail: str
    error_code: str | None = None
