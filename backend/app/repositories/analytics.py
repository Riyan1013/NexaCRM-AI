"""Read-only queries against the PostgreSQL analytics views.

Every method selects from a view mapped in
``app.database.analytics_views``. Views are owned by PostgreSQL; the
repository only ever reads them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy import ColumnExpressionArgument, func, select

from app.database.analytics_views import (
    CustomerMetricsView,
    DailySalesView,
    GuestLinkCandidateView,
    ProductSalesView,
)
from app.repositories.base import BaseRepository, page_to_offset


@dataclass(frozen=True, slots=True)
class CustomerMetricsFilters:
    """Filters applied to the customer metrics listing."""

    customer_id: UUID | None = None
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class DailySalesFilters:
    """Filters applied to the daily sales listing.

    ``date_from`` and ``date_to`` are inclusive bounds applied to the
    UTC sales day.
    """

    currency: str | None = None
    date_from: date | None = None
    date_to: date | None = None


@dataclass(frozen=True, slots=True)
class ProductSalesFilters:
    """Filters applied to the product sales listing."""

    currency: str | None = None
    woo_product_id: int | None = None


def _customer_metrics_conditions(
    filters: CustomerMetricsFilters,
) -> list[ColumnExpressionArgument[bool]]:
    """Translate customer metrics filters into WHERE conditions."""
    conditions: list[ColumnExpressionArgument[bool]] = []

    if filters.customer_id is not None:
        conditions.append(CustomerMetricsView.customer_id == filters.customer_id)
    if filters.currency is not None:
        conditions.append(CustomerMetricsView.currency == filters.currency)

    return conditions


def _daily_sales_conditions(
    filters: DailySalesFilters,
) -> list[ColumnExpressionArgument[bool]]:
    """Translate daily sales filters into WHERE conditions."""
    conditions: list[ColumnExpressionArgument[bool]] = []

    if filters.currency is not None:
        conditions.append(DailySalesView.currency == filters.currency)
    if filters.date_from is not None:
        conditions.append(DailySalesView.order_date_utc >= filters.date_from)
    if filters.date_to is not None:
        conditions.append(DailySalesView.order_date_utc <= filters.date_to)

    return conditions


def _product_sales_conditions(
    filters: ProductSalesFilters,
) -> list[ColumnExpressionArgument[bool]]:
    """Translate product sales filters into WHERE conditions."""
    conditions: list[ColumnExpressionArgument[bool]] = []

    if filters.currency is not None:
        conditions.append(ProductSalesView.currency == filters.currency)
    if filters.woo_product_id is not None:
        conditions.append(ProductSalesView.woo_product_id == filters.woo_product_id)

    return conditions


class AnalyticsRepository(BaseRepository):
    """Read-only access to the analytics views."""

    async def list_customer_metrics(
        self,
        *,
        page: int,
        page_size: int,
        filters: CustomerMetricsFilters | None = None,
    ) -> tuple[Sequence[CustomerMetricsView], int]:
        """Return one page of per-customer, per-currency metrics.

        Rows are ordered by ``net_revenue DESC`` so the highest-value
        customers lead, with the view's ``(customer_id, currency)``
        uniqueness as a deterministic tiebreaker.
        """
        resolved = filters or CustomerMetricsFilters()
        conditions = _customer_metrics_conditions(resolved)

        count_result = await self.session.execute(
            select(func.count())
            .select_from(CustomerMetricsView)
            .where(*conditions)
        )
        total_records = count_result.scalar_one()

        rows_result = await self.session.execute(
            select(CustomerMetricsView)
            .where(*conditions)
            .order_by(
                CustomerMetricsView.net_revenue.desc(),
                CustomerMetricsView.customer_id.asc(),
                CustomerMetricsView.currency.asc(),
            )
            .offset(page_to_offset(page, page_size))
            .limit(page_size)
        )
        return rows_result.scalars().all(), total_records

    async def list_daily_sales(
        self,
        *,
        page: int,
        page_size: int,
        filters: DailySalesFilters | None = None,
    ) -> tuple[Sequence[DailySalesView], int]:
        """Return one page of daily sales, newest days first.

        Rows are ordered by ``order_date_utc DESC, currency ASC`` for
        deterministic pagination.
        """
        resolved = filters or DailySalesFilters()
        conditions = _daily_sales_conditions(resolved)

        count_result = await self.session.execute(
            select(func.count())
            .select_from(DailySalesView)
            .where(*conditions)
        )
        total_records = count_result.scalar_one()

        rows_result = await self.session.execute(
            select(DailySalesView)
            .where(*conditions)
            .order_by(
                DailySalesView.order_date_utc.desc(),
                DailySalesView.currency.asc(),
            )
            .offset(page_to_offset(page, page_size))
            .limit(page_size)
        )
        return rows_result.scalars().all(), total_records

    async def list_product_sales(
        self,
        *,
        page: int,
        page_size: int,
        filters: ProductSalesFilters | None = None,
    ) -> tuple[Sequence[ProductSalesView], int]:
        """Return one page of per-product, per-currency sales.

        Rows are ordered by ``gross_line_sales DESC`` so best sellers
        lead, with the view's ``(woo_product_id, currency)`` uniqueness
        as a deterministic tiebreaker.
        """
        resolved = filters or ProductSalesFilters()
        conditions = _product_sales_conditions(resolved)

        count_result = await self.session.execute(
            select(func.count())
            .select_from(ProductSalesView)
            .where(*conditions)
        )
        total_records = count_result.scalar_one()

        rows_result = await self.session.execute(
            select(ProductSalesView)
            .where(*conditions)
            .order_by(
                ProductSalesView.gross_line_sales.desc(),
                ProductSalesView.woo_product_id.asc(),
                ProductSalesView.currency.asc(),
            )
            .offset(page_to_offset(page, page_size))
            .limit(page_size)
        )
        return rows_result.scalars().all(), total_records

    async def list_guest_link_candidates(
        self,
        *,
        page: int,
        page_size: int,
    ) -> tuple[Sequence[GuestLinkCandidateView], int]:
        """Return one page of guest-to-registered match candidates.

        Rows are ordered by ``guest_order_count DESC`` so the most
        valuable candidates lead, with the view's
        ``(guest_customer_id, registered_customer_id)`` uniqueness as a
        deterministic tiebreaker. Candidates are suggestions for human
        review only, never proof of identity.
        """
        count_result = await self.session.execute(
            select(func.count()).select_from(GuestLinkCandidateView)
        )
        total_records = count_result.scalar_one()

        rows_result = await self.session.execute(
            select(GuestLinkCandidateView)
            .order_by(
                GuestLinkCandidateView.guest_order_count.desc(),
                GuestLinkCandidateView.guest_customer_id.asc(),
                GuestLinkCandidateView.registered_customer_id.asc(),
            )
            .offset(page_to_offset(page, page_size))
            .limit(page_size)
        )
        return rows_result.scalars().all(), total_records
