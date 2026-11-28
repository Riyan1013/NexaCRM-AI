"""Read-only customer queries."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import ColumnExpressionArgument, func, or_, select

from app.database.models import Customer, Order
from app.repositories.base import BaseRepository, page_to_offset


@dataclass(frozen=True, slots=True)
class CustomerFilters:
    """Filters applied to the customer listing.

    ``search`` performs a case-insensitive contains match across email,
    first name, last name, and company; ILIKE wildcards in the input are
    escaped so they match literally.
    """

    search: str | None = None
    customer_type: Literal["registered", "guest"] | None = None
    is_paying_customer: bool | None = None
    country: str | None = None


def _customer_conditions(
    filters: CustomerFilters,
) -> list[ColumnExpressionArgument[bool]]:
    """Translate listing filters into parameterized WHERE conditions."""
    conditions: list[ColumnExpressionArgument[bool]] = []

    if filters.search:
        conditions.append(
            or_(
                Customer.email.icontains(filters.search, autoescape=True),
                Customer.first_name.icontains(filters.search, autoescape=True),
                Customer.last_name.icontains(filters.search, autoescape=True),
                Customer.company.icontains(filters.search, autoescape=True),
            )
        )
    if filters.customer_type is not None:
        conditions.append(Customer.customer_type == filters.customer_type)
    if filters.is_paying_customer is not None:
        conditions.append(
            Customer.is_paying_customer == filters.is_paying_customer
        )
    if filters.country is not None:
        conditions.append(Customer.country == filters.country)

    return conditions


class CustomerRepository(BaseRepository):
    """Read-only access to customers and per-customer order history."""

    async def list(
        self,
        *,
        page: int,
        page_size: int,
        filters: CustomerFilters | None = None,
    ) -> tuple[Sequence[Customer], int]:
        """Return one page of customers plus the total matching count.

        Rows are ordered by ``created_at DESC, id DESC`` so pagination is
        deterministic even when creation timestamps collide. ``page`` and
        ``page_size`` are expected to be validated by the API layer.
        """
        resolved = filters or CustomerFilters()
        conditions = _customer_conditions(resolved)

        count_result = await self.session.execute(
            select(func.count()).select_from(Customer).where(*conditions)
        )
        total_records = count_result.scalar_one()

        rows_result = await self.session.execute(
            select(Customer)
            .where(*conditions)
            .order_by(Customer.created_at.desc(), Customer.id.desc())
            .offset(page_to_offset(page, page_size))
            .limit(page_size)
        )
        return rows_result.scalars().all(), total_records

    async def get(self, customer_id: UUID) -> Customer | None:
        """Return one customer by internal identifier, or ``None``."""
        return await self.session.scalar(
            select(Customer).where(Customer.id == customer_id)
        )

    async def list_orders(
        self,
        *,
        customer_id: UUID,
        page: int,
        page_size: int,
    ) -> tuple[Sequence[Order], int]:
        """Return one page of the customer's orders plus the total count.

        Rows are ordered by ``woo_created_at DESC, id DESC``. Orders whose
        ``customer_id`` is null (unmatched guest checkouts) never match.
        """
        conditions = [Order.customer_id == customer_id]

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
