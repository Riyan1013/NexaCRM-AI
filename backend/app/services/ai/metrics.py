"""Customer-intelligence metrics service (AI Phase 1).

Connects the read-only :class:`~app.repositories.ai_metrics.AIMetricsRepository`
to the pure segmentation engine in :mod:`app.services.ai.segmentation`:

1. ``load_customer_metric_rows`` retrieves the whole cohort in one query.
2. Rows are pivoted by canonical ``customer_id`` into ``CustomerMetrics``
   holding one ``CurrencyMetrics`` per currency - money is never combined
   across currencies here.
3. The primary currency is resolved through the repository: the explicit
   ``AI_PRIMARY_CURRENCY`` value when one is passed in, otherwise the
   deterministic store-wide fallback (highest sales-order count, ties
   alphabetical, zero-order currencies ignored).
4. :func:`~app.services.ai.segmentation.segment_customers` performs every
   business calculation: order counts and activity dates combined across
   currencies (Section 4.1), lifecycle status, flags, RFM scoring, the
   monetary cohort of customers with **positive net revenue in the primary
   currency**, and the rule-based at-risk warning.

This module adds no thresholds and no segmentation rules of its own: every
number comes from the engine and every threshold from ``constants.py``.
``as_of`` is always injected (a timezone-aware datetime; UTC recommended) -
the calculation path never reads the system clock. Money stays ``Decimal``
and is never converted between currencies. Guests stay separate customers
(confirmed guest links are already rolled up inside the view).

List support follows the project's shared pagination conventions
(:mod:`app.schemas.pagination`): 1-based pages, page size 1-100 (default
20), deterministic ordering with a ``customer_id`` UUID tiebreak, and a
``(items, total_records)`` result for the API layer's ``Page`` envelope.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, get_args
from uuid import UUID

from app.repositories.ai_metrics import AIMetricsRepository, CustomerMetricRow
from app.schemas.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.services.ai.constants import CUSTOMER_FLAGS, LIFECYCLE_STATUSES, RISK_LEVELS
from app.services.ai.segmentation import (
    CustomerMetrics,
    CustomerSegment,
    CustomerType,
    CurrencyMetrics,
    Flag,
    LifecycleStatus,
    RiskLevel,
    segment_customers,
)

__all__ = [
    "AIMetricsService",
    "DEFAULT_SEGMENT_SORT",
    "SEGMENT_SORTS",
    "SegmentFilters",
    "SegmentSort",
    "filter_customer_segments",
    "paginate_customer_segments",
    "sort_customer_segments",
]

# --------------------------------------------------------------------------- #
# List options
# --------------------------------------------------------------------------- #

#: Sort keys for the segment list (plan Section 8.1: net revenue / RFM /
#: recency). The runtime tuple is derived from the Literal so the type and
#: the validation can never drift apart.
SegmentSort = Literal["net_revenue", "rfm_total", "recency"]
SEGMENT_SORTS: tuple[str, ...] = get_args(SegmentSort)
DEFAULT_SEGMENT_SORT: SegmentSort = "net_revenue"

#: Allowed ``customer_type`` filter values, taken from the engine's own
#: Literal type so no second set of values is defined here.
_CUSTOMER_TYPES: tuple[str, ...] = get_args(CustomerType)


@dataclass(frozen=True, slots=True)
class SegmentFilters:
    """In-memory filters for the segment list (plan Section 8.1).

    All filters are optional; ``None`` means "not filtered". Values are
    validated against the tuples in ``app.services.ai.constants`` (and the
    engine's ``CustomerType``) - this module defines no second value set.
    """

    lifecycle_status: LifecycleStatus | None = None
    flag: Flag | None = None
    risk_level: RiskLevel | None = None
    customer_type: CustomerType | None = None


# --------------------------------------------------------------------------- #
# Argument validation (fail closed before any repository call)
# --------------------------------------------------------------------------- #


def _require_aware_as_of(as_of: object) -> None:
    """Reject naive or missing ``as_of`` before touching the repository.

    Any timezone-aware datetime is accepted (absolute-time arithmetic stays
    exact); callers should pass UTC.
    """
    if not isinstance(as_of, datetime):
        raise TypeError("as_of must be a datetime")
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be a timezone-aware datetime (UTC recommended)")


def _require_valid_segment_filters(filters: SegmentFilters) -> None:
    """Validate filter values against the constants module (fail closed)."""
    if (
        filters.lifecycle_status is not None
        and filters.lifecycle_status not in LIFECYCLE_STATUSES
    ):
        raise ValueError(f"lifecycle_status must be one of {LIFECYCLE_STATUSES}")
    if filters.flag is not None and filters.flag not in CUSTOMER_FLAGS:
        raise ValueError(f"flag must be one of {CUSTOMER_FLAGS}")
    if filters.risk_level is not None and filters.risk_level not in RISK_LEVELS:
        raise ValueError(f"risk_level must be one of {RISK_LEVELS}")
    if (
        filters.customer_type is not None
        and filters.customer_type not in _CUSTOMER_TYPES
    ):
        raise ValueError(f"customer_type must be one of {_CUSTOMER_TYPES}")


def _require_valid_sort(sort: str) -> None:
    if sort not in SEGMENT_SORTS:
        raise ValueError(f"sort must be one of {SEGMENT_SORTS}")


def _require_valid_pagination(*, page: int, page_size: int) -> None:
    """Enforce the shared pagination limits (1-based, size 1-100)."""
    if page < DEFAULT_PAGE:
        raise ValueError(f"page must be >= {DEFAULT_PAGE}")
    if page_size < 1 or page_size > MAX_PAGE_SIZE:
        raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")


# --------------------------------------------------------------------------- #
# Pivot: repository rows -> segmentation inputs
# --------------------------------------------------------------------------- #


def _build_customer_metrics(
    rows: Sequence[CustomerMetricRow],
) -> list[CustomerMetrics]:
    """Group repository rows by canonical customer into engine inputs.

    One ``CustomerMetrics`` per ``customer_id`` (the view/repository already
    roll confirmed guest links up to the canonical id, so no guest-link
    logic exists here and guests are never merged). The repository's
    ``(customer_id, currency)`` row order is preserved, keeping each
    customer's currency rows deterministic.

    No aggregation happens in this pivot: summing order counts, taking the
    earliest ``first_order_at`` / latest ``last_order_at`` across currencies
    and selecting the primary-currency money is ``segmentation._prepare``'s
    job (Section 4.1) - monetary values are never combined across
    currencies. ``avg_net_order_value`` stays on the repository row; the
    segment profile carries the engine's figures.
    """
    grouped: dict[UUID, list[CustomerMetricRow]] = {}
    for row in rows:
        grouped.setdefault(row.customer_id, []).append(row)
    return [
        CustomerMetrics(
            customer_id=customer_id,
            customer_type=customer_rows[0].customer_type,
            rows=tuple(
                CurrencyMetrics(
                    currency=row.currency,
                    sales_order_count=row.sales_order_count,
                    gross_sales=row.gross_sales,
                    refunded_amount=row.refunded_amount,
                    net_revenue=row.net_revenue,
                    fully_refunded_order_count=row.fully_refunded_order_count,
                    partially_refunded_order_count=(
                        row.partially_refunded_order_count
                    ),
                    cancelled_order_count=row.cancelled_order_count,
                    first_order_at=row.first_order_at,
                    last_order_at=row.last_order_at,
                )
                for row in customer_rows
            ),
        )
        for customer_id, customer_rows in grouped.items()
    ]


# --------------------------------------------------------------------------- #
# In-memory list operations (pure)
# --------------------------------------------------------------------------- #


def filter_customer_segments(
    segments: Iterable[CustomerSegment],
    filters: SegmentFilters | None = None,
) -> list[CustomerSegment]:
    """Return the segments matching every set filter, keeping input order.

    ``flag`` matches when the flag appears in ``segment.flags``; the other
    filters compare for equality. Invalid values raise ``ValueError`` after
    being checked against ``constants.py``.
    """
    resolved = filters or SegmentFilters()
    _require_valid_segment_filters(resolved)
    return [
        segment
        for segment in segments
        if (
            resolved.lifecycle_status is None
            or segment.lifecycle_status == resolved.lifecycle_status
        )
        and (resolved.flag is None or resolved.flag in segment.flags)
        and (resolved.risk_level is None or segment.risk_level == resolved.risk_level)
        and (
            resolved.customer_type is None
            or segment.customer_type == resolved.customer_type
        )
    ]


def sort_customer_segments(
    segments: Iterable[CustomerSegment],
    sort: SegmentSort = DEFAULT_SEGMENT_SORT,
) -> list[CustomerSegment]:
    """Deterministic ordering; ties always break by ``customer_id``.

    * ``"net_revenue"`` - highest primary-currency net revenue first;
      segments without primary-currency money sort last.
    * ``"rfm_total"`` - highest ``R+F+M`` total first; unscored segments last.
    * ``"recency"`` - fewest days since the last order first; customers
      without a last order sort last.
    """
    _require_valid_sort(sort)
    items = list(segments)
    if sort == "net_revenue":
        return sorted(
            items,
            key=lambda segment: (
                segment.net_revenue is None,
                -(
                    segment.net_revenue
                    if segment.net_revenue is not None
                    else Decimal(0)
                ),
                segment.customer_id,
            ),
        )
    if sort == "rfm_total":
        return sorted(
            items,
            key=lambda segment: (
                segment.rfm.total is None,
                -(segment.rfm.total if segment.rfm.total is not None else 0),
                segment.customer_id,
            ),
        )
    return sorted(
        items,
        key=lambda segment: (
            segment.days_since_last_order is None,
            (
                segment.days_since_last_order
                if segment.days_since_last_order is not None
                else 0
            ),
            segment.customer_id,
        ),
    )


def paginate_customer_segments(
    segments: Sequence[CustomerSegment],
    *,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> tuple[list[CustomerSegment], int]:
    """Slice one 1-based page in memory.

    Returns ``(items, total_records)`` exactly like the repository list
    methods, so the API layer can build the shared ``Page`` envelope (its
    ``total_pages`` is derived there). Out-of-range pages return an empty
    item list with the full total, matching the SQL-paginated endpoints.
    """
    _require_valid_pagination(page=page, page_size=page_size)
    start = (page - 1) * page_size  # 1-based page -> zero-based offset
    return list(segments[start : start + page_size]), len(segments)


# --------------------------------------------------------------------------- #
# Service
# --------------------------------------------------------------------------- #


class AIMetricsService:
    """Phase 1 customer-intelligence service.

    Pure orchestration between the repository and the segmentation engine.
    It holds no session of its own (the router constructs it per request
    with the ``AIMetricsRepository`` bound to the request session), never
    calls Gemini, and never reads the system clock - ``as_of`` is injected
    on every call.
    """

    def __init__(self, repository: AIMetricsRepository) -> None:
        self._repository = repository

    async def segment_cohort(
        self,
        *,
        as_of: datetime,
        primary_currency: str | None = None,
    ) -> list[CustomerSegment]:
        """Load and segment the complete customer metrics cohort.

        ``primary_currency`` is the *configured* value (the API layer passes
        the ``AI_PRIMARY_CURRENCY`` setting); when ``None`` or blank the
        repository resolves the store-wide fallback. The result keeps the
        repository's ``(customer_id, currency)`` row order, which is
        deterministic; use :meth:`list_segments` for sorted, filtered,
        paginated output.
        """
        _require_aware_as_of(as_of)
        segments, _resolved = await self._load_segments(
            as_of=as_of, primary_currency=primary_currency
        )
        return segments

    async def list_segments(
        self,
        *,
        as_of: datetime,
        primary_currency: str | None = None,
        page: int = DEFAULT_PAGE,
        page_size: int = DEFAULT_PAGE_SIZE,
        filters: SegmentFilters | None = None,
        sort: SegmentSort = DEFAULT_SEGMENT_SORT,
    ) -> tuple[list[CustomerSegment], int]:
        """Filtered, sorted, in-memory paginated segment list.

        Filtering and pagination happen in Python (plan Phase 1), so
        ``total_records`` counts the *filtered* result before pagination.
        Invalid arguments fail closed before any repository call. Returns
        ``(items, total_records)`` for the API layer's ``Page`` envelope.
        """
        _require_aware_as_of(as_of)
        _require_valid_segment_filters(filters or SegmentFilters())
        _require_valid_sort(sort)
        _require_valid_pagination(page=page, page_size=page_size)

        segments = await self.segment_cohort(
            as_of=as_of, primary_currency=primary_currency
        )
        filtered = filter_customer_segments(segments, filters)
        ordered = sort_customer_segments(filtered, sort)
        return paginate_customer_segments(ordered, page=page, page_size=page_size)

    async def get_customer_profile(
        self,
        customer_id: UUID,
        *,
        as_of: datetime,
        primary_currency: str | None = None,
    ) -> CustomerSegment:
        """Deterministic profile for one customer.

        The whole cohort is loaded and segmented because scoring this
        customer's monetary value requires the cohort of every customer
        with positive primary-currency net revenue. A customer with no
        metrics rows gets the engine's empty-rows profile:
        ``lifecycle_status='no_purchase'``, no flags, no RFM scores and
        ``customer_type=None``. The repository cannot distinguish unknown
        ids from existing customers with zero orders, so the API layer
        owns existence checks (404); this method never fabricates data.
        """
        _require_aware_as_of(as_of)
        segments, resolved = await self._load_segments(
            as_of=as_of, primary_currency=primary_currency
        )
        for segment in segments:
            if segment.customer_id == customer_id:
                return segment
        # No metrics rows: honour the segmentation contract for empty rows
        # instead of hand-building a segment.
        (profile,) = segment_customers(
            [CustomerMetrics(customer_id=customer_id)],
            as_of=as_of,
            primary_currency=resolved,
        )
        return profile

    async def _load_segments(
        self,
        *,
        as_of: datetime,
        primary_currency: str | None,
    ) -> tuple[list[CustomerSegment], str | None]:
        """One repository load, one resolution, one engine call."""
        rows = await self._repository.load_customer_metric_rows()
        customers = _build_customer_metrics(rows)
        resolved = await self._repository.resolve_primary_currency(
            configured_currency=primary_currency,
        )
        segments = segment_customers(
            customers, as_of=as_of, primary_currency=resolved
        )
        return segments, resolved
