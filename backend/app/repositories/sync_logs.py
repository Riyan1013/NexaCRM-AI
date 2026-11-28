"""Read-only sync log queries."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import ColumnExpressionArgument, func, select

from app.database.models import SyncLog
from app.repositories.base import BaseRepository, page_to_offset


@dataclass(frozen=True, slots=True)
class SyncLogFilters:
    """Filters applied to the synchronization history listing."""

    entity_type: Literal["customers", "products", "orders"] | None = None
    status: Literal[
        "running", "succeeded", "partial", "failed", "abandoned"
    ] | None = None


def _sync_log_conditions(
    filters: SyncLogFilters,
) -> list[ColumnExpressionArgument[bool]]:
    """Translate listing filters into parameterized WHERE conditions."""
    conditions: list[ColumnExpressionArgument[bool]] = []

    if filters.entity_type is not None:
        conditions.append(SyncLog.entity_type == filters.entity_type)
    if filters.status is not None:
        conditions.append(SyncLog.status == filters.status)

    return conditions


class SyncLogRepository(BaseRepository):
    """Read-only access to WooCommerce synchronization history."""

    async def list(
        self,
        *,
        page: int,
        page_size: int,
        filters: SyncLogFilters | None = None,
    ) -> tuple[Sequence[SyncLog], int]:
        """Return one page of sync runs plus the total matching count.

        Rows are ordered by ``started_at DESC, id DESC`` so the most
        recent runs lead and pagination is deterministic.
        """
        resolved = filters or SyncLogFilters()
        conditions = _sync_log_conditions(resolved)

        count_result = await self.session.execute(
            select(func.count()).select_from(SyncLog).where(*conditions)
        )
        total_records = count_result.scalar_one()

        rows_result = await self.session.execute(
            select(SyncLog)
            .where(*conditions)
            .order_by(SyncLog.started_at.desc(), SyncLog.id.desc())
            .offset(page_to_offset(page, page_size))
            .limit(page_size)
        )
        return rows_result.scalars().all(), total_records

    async def get(self, sync_log_id: UUID) -> SyncLog | None:
        """Return one sync run by internal identifier, or ``None``."""
        return await self.session.scalar(
            select(SyncLog).where(SyncLog.id == sync_log_id)
        )
