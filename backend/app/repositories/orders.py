"""Read-only order queries."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnExpressionArgument, func, select
from sqlalchemy.orm import selectinload

from app.database.models import Order
from app.repositories.base import BaseRepository, page_to_offset


@dataclass(frozen=True, slots=True)
class OrderFilters:
    """Filters applied to the order listing.

    ``created_from`` and ``created_to`` are inclusive bounds applied to
    the WooCommerce creation time (``woo_created_at``).
    """

    status: str | None = None
    customer_id: UUID | None = None
    currency: str | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None


def _order_conditions(
    filters: OrderFilters,
) -> list[ColumnExpressionArgument[bool]]:
    """Translate listing filters into parameterized WHERE conditions."""
    conditions: list[ColumnExpressionArgument[bool]] = []

    if filters.status is not None:
        conditions.append(Order.status == filters.status)
    if filters.customer_id is not None:
        conditions.append(Order.customer_id == filters.customer_id)
    if filters.currency is not None:
        conditions.append(Order.currency == filters.currency)
    if filters.created_from is not None:
        conditions.append(Order.woo_created_at >= filters.created_from)
    if filters.created_to is not None:
        conditions.append(Order.woo_created_at <= filters.created_to)

    return conditions


class OrderRepository(BaseRepository):
    """Read-only access to orders and their line items."""

    async def list(
        self,
        *,
        page: int,
        page_size: int,
        filters: OrderFilters | None = None,
    ) -> tuple[Sequence[Order], int]:
        """Return one page of orders plus the total matching count.

        Rows are ordered by ``woo_created_at DESC, id DESC``. Line items
        are deliberately not loaded: the listing schema does not include
        them, which keeps the query free of N+1 access patterns.
        """
        resolved = filters or OrderFilters()
        conditions = _order_conditions(resolved)

        count_result = await self.session.execute(
            select(func.count()).select_from(Order).where(*conditions)
        )
        total_records = count_result.scalar_one()

        rows_result = await self.session.execute(
            select(Order)
            .where(*conditions)
            .order_by(Order.woo_created_at.desc(), Order.id.desc())
            .offset(page_to_offset(page, page_size))
            .limit(page_size)
        )
        return rows_result.scalars().all(), total_records

    async def get(self, order_id: UUID) -> Order | None:
        """Return one order with its line items eagerly loaded.

        ``selectinload`` fetches all line items in one additional query,
        avoiding N+1 access while guaranteeing ``Order.items`` is populated
        before the detail schema is built.
        """
        statement = (
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.id == order_id)
        )
        return await self.session.scalar(statement)
