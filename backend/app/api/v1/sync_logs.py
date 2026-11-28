"""Sync Logs API routes.

Read-only endpoints over the WooCommerce synchronization history recorded
by NexaCRM. Log rows are written by the sync service; this API never
starts, modifies, or cancels a run.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.repositories.sync_logs import SyncLogFilters, SyncLogRepository
from app.schemas.pagination import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    Page,
)
from app.schemas.sync_logs import SyncLogOut

router = APIRouter(prefix="/sync-logs", tags=["Sync Logs"])


@router.get(
    "",
    response_model=Page[SyncLogOut],
    summary="List sync runs",
    description=(
        "Return one page of synchronization runs, newest first. Optional "
        "filters narrow by exact entity type and run status. Pages beyond "
        "the last one return an empty item list."
    ),
)
async def list_sync_logs(
    session: AsyncSession = Depends(get_db),
    entity_type: Annotated[
        Literal["customers", "products", "orders"] | None,
        Query(description="Entity type that was synchronized."),
    ] = None,
    status: Annotated[
        Literal["running", "succeeded", "partial", "failed", "abandoned"] | None,
        Query(description="Synchronization run status."),
    ] = None,
    page: Annotated[
        int,
        Query(ge=1, description="Requested 1-based page number."),
    ] = DEFAULT_PAGE,
    page_size: Annotated[
        int,
        Query(
            ge=1,
            le=MAX_PAGE_SIZE,
            description="Requested page size, between 1 and 100.",
        ),
    ] = DEFAULT_PAGE_SIZE,
) -> Page[SyncLogOut]:
    """Return one page of sync runs."""
    repository = SyncLogRepository(session)
    logs, total_records = await repository.list(
        page=page,
        page_size=page_size,
        filters=SyncLogFilters(
            entity_type=entity_type,
            status=status,
        ),
    )
    return Page.create(
        items=logs,
        page=page,
        page_size=page_size,
        total_records=total_records,
    )


@router.get(
    "/{sync_log_id}",
    response_model=SyncLogOut,
    summary="Get sync run",
    description=(
        "Return one synchronization run by its internal identifier, "
        "including its counters and any recorded error summary. Unknown "
        "identifiers return 404."
    ),
)
async def get_sync_log(
    sync_log_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> SyncLogOut:
    """Return one sync run."""
    log = await SyncLogRepository(session).get(sync_log_id)
    if log is None:
        raise HTTPException(
            status_code=404,
            detail=f"Sync log {sync_log_id} not found",
        )
    return log