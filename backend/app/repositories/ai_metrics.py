"""Read-only AI metrics repository (AI Phase 1).

Retrieves the deterministic customer-intelligence inputs from the existing
PostgreSQL analytics views:

* :meth:`AIMetricsRepository.load_customer_metric_rows` - every
  ``v_customer_metrics`` row in one query (one row per canonical customer and
  currency), tagged with the customer type of the canonical customer.
* :meth:`AIMetricsRepository.get_store_wide_sales_order_counts` -
  sales-order totals per currency, store-wide, for primary-currency
  resolution.
* :meth:`AIMetricsRepository.resolve_primary_currency` - an explicitly
  configured primary currency wins; otherwise the fallback currency is
  selected from the store-wide counts (highest sales-order count, ties
  broken alphabetically, zero-order currencies ignored).

This module only retrieves data. It contains no segmentation, RFM scoring,
guest-linking or currency conversion: pivoting the returned rows by customer
and building the ``CustomerMetrics``/``CurrencyMetrics`` structures expected
by ``app.services.ai.segmentation`` is the job of the service layer
(the upcoming ``app.services.ai.metrics``).

Business invariants honoured here:

* Money stays ``Decimal`` and rows are never combined across currencies;
  order counts and activity dates may be combined later by the service.
* Confirmed guest links are already rolled up inside ``v_customer_metrics``
  (the view groups by ``COALESCE(linked_customer_id, id)``); this repository
  never re-creates link logic and never merges guests.
* The only ``customers`` column ever selected is ``customer_type``. No
  email, phone, or other personal data is returned.
* Revenue-status logic lives inside the views (``is_revenue_status``);
  cancelled, failed, pending, on-hold and draft orders never appear as
  revenue because this repository reads only the views.

Every statement is a SELECT over the existing read-only view mapping
(``info={"is_view": True, "readonly": True}``); the repository never adds,
mutates, commits, or flushes anything.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select

from app.database.analytics_views import CustomerMetricsView
from app.database.models import Customer
from app.repositories.base import BaseRepository

__all__ = [
    "AIMetricsRepository",
    "CustomerMetricRow",
    "select_fallback_primary_currency",
]


@dataclass(frozen=True, slots=True)
class CustomerMetricRow:
    """One ``v_customer_metrics`` row plus its customer type.

    Uniqueness is ``(customer_id, currency)`` - exactly the view's grouping.
    ``customer_id`` is the *canonical* customer (confirmed guest links are
    already rolled up by the view). ``customer_type`` is the type of that
    canonical customer (``'registered'`` or ``'guest'``) and comes from the
    only ``customers`` column this repository selects.

    Money fields are ``Decimal`` exactly as delivered by the ``Numeric``
    view columns; counts are ``int``; order timestamps are timezone-aware.
    Amounts of different currencies are never summed into one row.

    The service layer converts these rows into
    ``app.services.ai.segmentation.CurrencyMetrics`` /
    ``CustomerMetrics``; ``avg_net_order_value`` is carried for the
    per-customer profile.
    """

    customer_id: UUID
    customer_type: str
    currency: str
    sales_order_count: int
    gross_sales: Decimal
    refunded_amount: Decimal
    net_revenue: Decimal
    fully_refunded_order_count: int
    partially_refunded_order_count: int
    avg_net_order_value: Decimal | None
    first_order_at: datetime | None
    last_order_at: datetime | None
    cancelled_order_count: int


def select_fallback_primary_currency(
    store_wide_sales_order_counts: Mapping[str, int],
) -> str | None:
    """Deterministic fallback primary currency from store-wide order counts.

    The currency with the highest number of sales orders store-wide wins.
    Ties are broken alphabetically (smallest currency code first) so the
    result never depends on row order. Currencies with zero sales orders
    are ignored, and ``None`` is returned when no currency has at least one
    sales order.

    The selection semantics intentionally match
    :func:`app.services.ai.segmentation.pick_primary_currency`, which
    derives the same totals from the loaded cohort rows; when the cohort
    covers the whole store both paths agree. The threshold values this
    function needs are none - it is pure data selection, not a business
    rule from ``constants.py``.
    """
    candidates = {
        currency: count
        for currency, count in store_wide_sales_order_counts.items()
        if count > 0
    }
    if not candidates:
        return None
    return min(candidates, key=lambda currency: (-candidates[currency], currency))


class AIMetricsRepository(BaseRepository):
    """Read-only access to the customer-intelligence inputs.

    Constructed per request with the request-scoped ``AsyncSession`` (see
    ``BaseRepository``); it never creates engines or sessions of its own
    and never mutates session state.
    """

    async def load_customer_metric_rows(self) -> Sequence[CustomerMetricRow]:
        """Return every ``v_customer_metrics`` row in a single query.

        One row per canonical customer and currency - the Phase 1 cohort
        loader. The service layer pivots/groups these rows by customer in
        Python; this method performs no per-customer or per-currency
        aggregation, so monetary values of different currencies are never
        combined.

        ``customer_type`` is joined from ``customers`` for the canonical
        customer id and is the only ``customers`` column selected.
        Rows are ordered by ``(customer_id, currency)`` so the pivot input
        is deterministic.
        """
        statement = (
            select(
                CustomerMetricsView.customer_id,
                Customer.customer_type,
                CustomerMetricsView.currency,
                CustomerMetricsView.sales_order_count,
                CustomerMetricsView.gross_sales,
                CustomerMetricsView.refunded_amount,
                CustomerMetricsView.net_revenue,
                CustomerMetricsView.fully_refunded_order_count,
                CustomerMetricsView.partially_refunded_order_count,
                CustomerMetricsView.avg_net_order_value,
                CustomerMetricsView.first_order_at,
                CustomerMetricsView.last_order_at,
                CustomerMetricsView.cancelled_order_count,
            )
            .join(Customer, Customer.id == CustomerMetricsView.customer_id)
            .order_by(
                CustomerMetricsView.customer_id.asc(),
                CustomerMetricsView.currency.asc(),
            )
        )
        result = await self.session.execute(statement)
        return [CustomerMetricRow(**mapping) for mapping in result.mappings()]

    async def get_store_wide_sales_order_counts(self) -> dict[str, int]:
        """Return sales-order counts per currency, summed store-wide.

        Totals are summed from ``v_customer_metrics.sales_order_count``
        (revenue-status orders only, per the view), one total per currency.
        Currencies with a total of zero (for example only cancelled orders)
        are returned as-is; excluding them is part of fallback *selection*,
        not data retrieval. Sums of integer counts are coerced to ``int``
        because PostgreSQL's ``sum(bigint)`` is typed ``numeric``.
        """
        statement = (
            select(
                CustomerMetricsView.currency,
                func.sum(CustomerMetricsView.sales_order_count),
            )
            .select_from(CustomerMetricsView)
            .group_by(CustomerMetricsView.currency)
        )
        result = await self.session.execute(statement)
        counts: dict[str, int] = {}
        for currency, total in result.all():
            counts[str(currency)] = int(total)
        return counts

    async def resolve_primary_currency(
        self,
        *,
        configured_currency: str | None = None,
    ) -> str | None:
        """Resolve the store's primary reporting currency, or ``None``.

        An explicitly configured currency (the ``AI_PRIMARY_CURRENCY``
        setting, passed in by the service layer) always wins and no query
        is issued. A blank/whitespace value is treated as "not configured",
        matching the settings convention that blank means unset.

        When nothing is configured, the fallback is selected from the
        store-wide sales-order counts: highest count wins, ties break
        alphabetically, zero-order currencies are ignored, and ``None`` is
        returned when no currency has at least one sales order.
        """
        if configured_currency is not None:
            explicit = configured_currency.strip()
            if explicit:
                return explicit
        store_wide_counts = await self.get_store_wide_sales_order_counts()
        return select_fallback_primary_currency(store_wide_counts)
