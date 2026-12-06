"""Customer-intelligence metrics service tests (AI Phase 1).

The service under test is pure orchestration between
``AIMetricsRepository`` and the segmentation engine, so every test injects
a ``FakeAIMetricsRepository``: no database, no API, no Gemini, no network
and no system clock. Async service methods run through the ``run_async``
helper used by the project's existing async tests.

Expectations come from the implementation plan: the worked vectors of
Section 4.7 (``as_of`` = 2026-11-30T00:00:00Z, primary currency INR), the
cross-currency rules of Section 4.1/4.2, and the project's shared
pagination conventions.

Test groups
-----------
* ``TestCohortLoading``          - pivot, currency separation, resolution
  delegation, empty cohort, guests, wiring counts.
* ``TestPlanSection4Point7``     - the eight worked vectors, boundary B1 and
  the 10-customer monetary cohort, all through the service.
* ``TestCustomerProfile``        - single-customer lookup, customers with no
  metrics rows, privacy of the profile shape.
* ``TestSegmentListFiltering``   - Section 8.1 filters, fail-closed values.
* ``TestSegmentListSorting``     - deterministic sorts + UUID tiebreak.
* ``TestSegmentListPagination``  - pages, boundaries, totals.
* ``TestAsOfValidation``         - naive/invalid/aware-non-UTC handling.
"""

from __future__ import annotations

import asyncio
import dataclasses
import selectors
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from app.repositories.ai_metrics import CustomerMetricRow
from app.services.ai.constants import (
    FLAG_AT_RISK,
    FLAG_DORMANT,
    FLAG_HIGH_VALUE,
    FLAG_NEW_CUSTOMER,
    FLAG_RETURNING,
    LIFECYCLE_ACTIVE,
    LIFECYCLE_INACTIVE,
    LIFECYCLE_NO_NET_VALUE,
    LIFECYCLE_NO_PURCHASE,
    RISK_CADENCE_OVERDUE,
    RISK_LAPSING_LOYAL,
    RISK_LEVEL_MEDIUM,
    RISK_REFUND_FRICTION,
)
from app.services.ai.metrics import (
    DEFAULT_SEGMENT_SORT,
    AIMetricsService,
    SegmentFilters,
)
from app.services.ai.segmentation import CustomerSegment

AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)

CUSTOMER_A = UUID("00000000-0000-4000-8000-000000000001")
CUSTOMER_B = UUID("00000000-0000-4000-8000-000000000002")
CUSTOMER_C = UUID("00000000-0000-4000-8000-000000000003")
CUSTOMER_D = UUID("00000000-0000-4000-8000-000000000004")
CUSTOMER_E = UUID("00000000-0000-4000-8000-000000000005")

# Sorting cohort ids: the tie pair is (B < A) by UUID.
SORT_B = UUID("00000000-0000-4000-8000-000000000010")
SORT_A = UUID("00000000-0000-4000-8000-000000000011")
SORT_C = UUID("00000000-0000-4000-8000-000000000013")
SORT_D = UUID("00000000-0000-4000-8000-000000000014")


def run_async(coro):
    """Run one coroutine to completion (project async-test convention)."""
    return asyncio.run(
        coro,
        loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
    )


def at(year: int, month: int, day: int) -> datetime:
    """Midnight UTC on the given date."""
    return datetime(year, month, day, tzinfo=timezone.utc)


def make_row(
    customer_id: UUID,
    *,
    currency: str = "INR",
    customer_type: str = "registered",
    sales_order_count: int = 1,
    gross_sales: Decimal = Decimal("1000.0000"),
    refunded_amount: Decimal = Decimal("0"),
    net_revenue: Decimal = Decimal("1000.0000"),
    fully_refunded_order_count: int = 0,
    partially_refunded_order_count: int = 0,
    avg_net_order_value: Decimal | None = None,
    first_order_at: datetime | None = None,
    last_order_at: datetime | None = None,
    cancelled_order_count: int = 0,
) -> CustomerMetricRow:
    """One ``CustomerMetricRow`` as ``AIMetricsRepository`` would return it."""
    return CustomerMetricRow(
        customer_id=customer_id,
        customer_type=customer_type,
        currency=currency,
        sales_order_count=sales_order_count,
        gross_sales=gross_sales,
        refunded_amount=refunded_amount,
        net_revenue=net_revenue,
        fully_refunded_order_count=fully_refunded_order_count,
        partially_refunded_order_count=partially_refunded_order_count,
        avg_net_order_value=avg_net_order_value,
        first_order_at=first_order_at,
        last_order_at=last_order_at,
        cancelled_order_count=cancelled_order_count,
    )


class FakeAIMetricsRepository:
    """In-memory ``AIMetricsRepository`` double that records every call.

    Mirrors the repository contract: the explicit configured currency wins
    (blank counts as unset), otherwise the canned ``resolved_currency`` is
    returned.
    """

    def __init__(self, rows=(), resolved_currency: str | None = None) -> None:
        self._rows = list(rows)
        self.resolved_currency = resolved_currency
        self.load_calls = 0
        self.resolve_calls: list[str | None] = []

    async def load_customer_metric_rows(self):
        self.load_calls += 1
        return list(self._rows)

    async def resolve_primary_currency(self, *, configured_currency=None):
        self.resolve_calls.append(configured_currency)
        if configured_currency is not None and configured_currency.strip():
            return configured_currency.strip()
        return self.resolved_currency


def make_service(
    rows=(), resolved_currency: str | None = None
) -> tuple[AIMetricsService, FakeAIMetricsRepository]:
    fake = FakeAIMetricsRepository(rows, resolved_currency)
    return AIMetricsService(fake), fake


def cohort(
    service: AIMetricsService, primary_currency: str | None = "INR"
) -> list[CustomerSegment]:
    """Segment the fake cohort with the plan's ``as_of``."""
    return run_async(
        service.segment_cohort(as_of=AS_OF, primary_currency=primary_currency)
    )


class TestCohortLoading(unittest.TestCase):
    """Pivot, currency isolation, resolution and wiring."""

    def test_multiple_currencies_become_one_customer_profile(self) -> None:
        service, _fake = make_service(
            [
                make_row(
                    CUSTOMER_A,
                    currency="INR",
                    sales_order_count=3,
                    gross_sales=Decimal("4500.0000"),
                    net_revenue=Decimal("4500.0000"),
                    first_order_at=at(2026, 5, 1),
                    last_order_at=at(2026, 11, 25),
                ),
                make_row(
                    CUSTOMER_A,
                    currency="USD",
                    sales_order_count=2,
                    gross_sales=Decimal("120.0000"),
                    refunded_amount=Decimal("20.0000"),
                    net_revenue=Decimal("100.0000"),
                    first_order_at=at(2026, 9, 1),
                    last_order_at=at(2026, 10, 2),
                ),
            ]
        )

        segments = cohort(service)

        # One profile (rows pivoted per customer), both rows used for counts.
        self.assertEqual([segment.customer_id for segment in segments], [CUSTOMER_A])
        self.assertEqual(segments[0].sales_order_count, 5)

    def test_order_counts_and_dates_combined_across_currencies(self) -> None:
        service, _fake = make_service(
            [
                make_row(
                    CUSTOMER_A,
                    currency="INR",
                    sales_order_count=3,
                    partially_refunded_order_count=1,
                    first_order_at=at(2026, 5, 1),
                    last_order_at=at(2026, 11, 25),
                ),
                make_row(
                    CUSTOMER_A,
                    currency="USD",
                    sales_order_count=2,
                    fully_refunded_order_count=1,
                    cancelled_order_count=2,
                    first_order_at=at(2026, 3, 1),
                    last_order_at=at(2026, 10, 2),
                ),
            ]
        )

        (segment,) = cohort(service)

        # Section 4.1: counts sum across currencies, dates min/max across
        # currencies, days derived from the combined last order.
        self.assertEqual(segment.sales_order_count, 5)
        self.assertEqual(segment.net_orders, 4)
        self.assertEqual(segment.fully_refunded_order_count, 1)
        self.assertEqual(segment.partially_refunded_order_count, 1)
        self.assertEqual(segment.cancelled_order_count, 2)
        self.assertEqual(segment.first_order_at, at(2026, 3, 1))
        self.assertEqual(segment.last_order_at, at(2026, 11, 25))
        self.assertEqual(segment.days_since_last_order, 5)

    def test_money_taken_only_from_primary_currency(self) -> None:
        service, _fake = make_service(
            [
                make_row(
                    CUSTOMER_A,
                    currency="INR",
                    sales_order_count=3,
                    gross_sales=Decimal("4500.0000"),
                    net_revenue=Decimal("4500.0000"),
                    first_order_at=at(2026, 5, 1),
                    last_order_at=at(2026, 11, 25),
                ),
                make_row(
                    CUSTOMER_A,
                    currency="USD",
                    sales_order_count=2,
                    gross_sales=Decimal("120.0000"),
                    refunded_amount=Decimal("20.0000"),
                    net_revenue=Decimal("100.0000"),
                    first_order_at=at(2026, 9, 1),
                    last_order_at=at(2026, 10, 2),
                ),
                make_row(
                    CUSTOMER_B,
                    currency="USD",
                    sales_order_count=1,
                    gross_sales=Decimal("90.0000"),
                    net_revenue=Decimal("90.0000"),
                    first_order_at=at(2026, 11, 28),
                    last_order_at=at(2026, 11, 28),
                ),
            ],
            resolved_currency="INR",
        )

        segments = {segment.customer_id: segment for segment in cohort(service, primary_currency=None)}
        alice, bob = segments[CUSTOMER_A], segments[CUSTOMER_B]

        # Alice: only the INR row feeds money; the USD figures never leak in
        # (no addition, no conversion, no blended refund rate).
        self.assertEqual(alice.primary_currency, "INR")
        self.assertEqual(alice.gross_sales, Decimal("4500.0000"))
        self.assertEqual(alice.refunded_amount, Decimal("0.0000"))
        self.assertEqual(alice.net_revenue, Decimal("4500.0000"))
        self.assertEqual(alice.refund_rate, Decimal("0.0000"))
        for forbidden in (Decimal("4620.0000"), Decimal("4600.0000"), Decimal("20.0000")):
            self.assertNotEqual(alice.gross_sales, forbidden)
            self.assertNotEqual(alice.net_revenue, forbidden)
            self.assertNotEqual(alice.refunded_amount, forbidden)

        # Bob has no INR row: no primary-currency money and no M score.
        self.assertEqual(bob.primary_currency, "INR")
        self.assertIsNone(bob.net_revenue)
        self.assertIsNone(bob.gross_sales)
        self.assertIsNone(bob.rfm.monetary)
        self.assertNotIn(FLAG_HIGH_VALUE, bob.flags)

    def test_primary_currency_explicitly_configured(self) -> None:
        service, fake = make_service(
            [
                make_row(
                    CUSTOMER_A,
                    currency="INR",
                    sales_order_count=3,
                    net_revenue=Decimal("4500.0000"),
                    first_order_at=at(2026, 5, 1),
                    last_order_at=at(2026, 11, 25),
                ),
                make_row(
                    CUSTOMER_A,
                    currency="EUR",
                    sales_order_count=2,
                    gross_sales=Decimal("700.0000"),
                    net_revenue=Decimal("700.0000"),
                    first_order_at=at(2026, 6, 1),
                    last_order_at=at(2026, 11, 20),
                ),
            ]
        )

        segments = cohort(service, primary_currency="EUR")

        # The service passes the configured value to the repository and uses
        # the returned currency; money follows EUR only.
        self.assertEqual(fake.resolve_calls, ["EUR"])
        (segment,) = segments
        self.assertEqual(segment.primary_currency, "EUR")
        self.assertEqual(segment.net_revenue, Decimal("700.0000"))
        self.assertNotEqual(segment.net_revenue, Decimal("4500.0000"))
        # Counts still combine every currency row.
        self.assertEqual(segment.sales_order_count, 5)

    def test_primary_currency_fallback_when_not_configured(self) -> None:
        service, fake = make_service(
            [
                make_row(
                    CUSTOMER_A,
                    currency="USD",
                    sales_order_count=5,
                    net_revenue=Decimal("500.0000"),
                    first_order_at=at(2026, 5, 1),
                    last_order_at=at(2026, 11, 25),
                ),
                make_row(
                    CUSTOMER_B,
                    currency="INR",
                    sales_order_count=2,
                    net_revenue=Decimal("300.0000"),
                    first_order_at=at(2026, 8, 1),
                    last_order_at=at(2026, 11, 20),
                ),
            ],
            resolved_currency="USD",
        )

        segments = {segment.customer_id: segment for segment in cohort(service, primary_currency=None)}

        # No configured value: the repository's fallback answer is used.
        self.assertEqual(fake.resolve_calls, [None])
        self.assertEqual(segments[CUSTOMER_A].primary_currency, "USD")
        self.assertEqual(segments[CUSTOMER_A].net_revenue, Decimal("500.0000"))
        self.assertEqual(segments[CUSTOMER_B].primary_currency, "USD")
        self.assertIsNone(segments[CUSTOMER_B].net_revenue)

    def test_empty_cohort(self) -> None:
        service, fake = make_service([], resolved_currency=None)

        self.assertEqual(cohort(service, primary_currency=None), [])
        items, total = run_async(
            service.list_segments(as_of=AS_OF, primary_currency=None)
        )
        self.assertEqual((items, total), ([], 0))
        profile = run_async(
            service.get_customer_profile(CUSTOMER_A, as_of=AS_OF, primary_currency=None)
        )
        self.assertEqual(profile.lifecycle_status, LIFECYCLE_NO_PURCHASE)
        self.assertEqual(fake.load_calls, 3)

    def test_customer_without_primary_currency_revenue(self) -> None:
        service, _fake = make_service(
            [
                make_row(
                    CUSTOMER_A,
                    sales_order_count=2,
                    gross_sales=Decimal("300.0000"),
                    net_revenue=Decimal("300.0000"),
                    first_order_at=at(2026, 11, 1),
                    last_order_at=at(2026, 11, 28),
                ),
                make_row(
                    CUSTOMER_B,
                    currency="EUR",
                    sales_order_count=1,
                    gross_sales=Decimal("90.0000"),
                    net_revenue=Decimal("90.0000"),
                    first_order_at=at(2026, 11, 28),
                    last_order_at=at(2026, 11, 28),
                ),
                make_row(
                    CUSTOMER_C,
                    sales_order_count=2,
                    fully_refunded_order_count=2,
                    gross_sales=Decimal("200.0000"),
                    refunded_amount=Decimal("200.0000"),
                    net_revenue=Decimal("0"),
                    first_order_at=at(2026, 10, 1),
                    last_order_at=at(2026, 11, 20),
                ),
            ]
        )

        segments = {segment.customer_id: segment for segment in cohort(service)}

        # Bob (EUR only) and Carol (net zero) contribute no monetary value;
        # Alice alone forms the cohort, so her M is the low-confidence 3.
        self.assertIsNone(segments[CUSTOMER_B].rfm.monetary)
        self.assertIsNone(segments[CUSTOMER_B].net_revenue)
        self.assertEqual(segments[CUSTOMER_C].lifecycle_status, LIFECYCLE_NO_NET_VALUE)
        self.assertIsNone(segments[CUSTOMER_C].rfm.monetary)
        self.assertEqual(segments[CUSTOMER_A].rfm.monetary, 3)
        self.assertTrue(segments[CUSTOMER_A].rfm.m_low_confidence)

    def test_guest_customer_remains_separate(self) -> None:
        service, _fake = make_service(
            [
                make_row(
                    CUSTOMER_A,
                    customer_type="guest",
                    sales_order_count=1,
                    gross_sales=Decimal("200.0000"),
                    net_revenue=Decimal("200.0000"),
                    first_order_at=at(2026, 11, 28),
                    last_order_at=at(2026, 11, 28),
                ),
                make_row(
                    CUSTOMER_B,
                    sales_order_count=1,
                    gross_sales=Decimal("200.0000"),
                    net_revenue=Decimal("200.0000"),
                    first_order_at=at(2026, 11, 28),
                    last_order_at=at(2026, 11, 28),
                ),
            ]
        )

        segments = cohort(service)

        # Two distinct profiles: nothing is merged by email or name, and the
        # guest profile keeps its type.
        self.assertEqual(len(segments), 2)
        guest = next(s for s in segments if s.customer_id == CUSTOMER_A)
        registered = next(s for s in segments if s.customer_id == CUSTOMER_B)
        self.assertEqual(guest.customer_type, "guest")
        self.assertEqual(registered.customer_type, "registered")

    def test_cohort_is_loaded_once_per_service_call(self) -> None:
        service, fake = make_service(
            [make_row(CUSTOMER_A, first_order_at=at(2026, 11, 1), last_order_at=at(2026, 11, 25))]
        )

        run_async(service.segment_cohort(as_of=AS_OF, primary_currency="INR"))
        self.assertEqual(fake.load_calls, 1)
        self.assertEqual(len(fake.resolve_calls), 1)

        run_async(
            service.list_segments(as_of=AS_OF, primary_currency="INR", page_size=1)
        )
        self.assertEqual(fake.load_calls, 2)

        run_async(
            service.get_customer_profile(CUSTOMER_A, as_of=AS_OF, primary_currency="INR")
        )
        self.assertEqual(fake.load_calls, 3)

    def test_cohort_order_follows_repository_row_order(self) -> None:
        # The repository orders rows by (customer_id, currency); the engine
        # preserves input order, so the cohort list is deterministic.
        service, _fake = make_service(
            [
                make_row(CUSTOMER_B, first_order_at=at(2026, 11, 1), last_order_at=at(2026, 11, 25)),
                make_row(CUSTOMER_A, currency="EUR", first_order_at=at(2026, 11, 1), last_order_at=at(2026, 11, 25)),
                make_row(CUSTOMER_A, first_order_at=at(2026, 11, 1), last_order_at=at(2026, 11, 25)),
                make_row(CUSTOMER_C, first_order_at=at(2026, 11, 1), last_order_at=at(2026, 11, 25)),
            ]
        )

        segments = cohort(service)

        self.assertEqual(
            [segment.customer_id for segment in segments],
            [CUSTOMER_B, CUSTOMER_A, CUSTOMER_C],
        )


class TestPlanSection4Point7(unittest.TestCase):
    """The plan's worked vectors, end to end through the service."""

    def segment_one(self, row: CustomerMetricRow) -> CustomerSegment:
        service, _fake = make_service([row])
        (segment,) = cohort(service)
        return segment

    def test_vector_1_loyal_active(self) -> None:
        segment = self.segment_one(
            make_row(
                CUSTOMER_A,
                sales_order_count=6,
                gross_sales=Decimal("6000.0000"),
                net_revenue=Decimal("6000.0000"),
                first_order_at=at(2026, 5, 1),
                last_order_at=at(2026, 11, 25),
            )
        )

        self.assertEqual(segment.lifecycle_status, LIFECYCLE_ACTIVE)
        self.assertEqual(segment.flags, (FLAG_RETURNING,))
        self.assertEqual(segment.rfm.recency, 5)
        self.assertEqual(segment.rfm.frequency, 5)
        self.assertEqual(segment.at_risk_reasons, ())
        self.assertIsNone(segment.risk_level)

    def test_vector_2_lapsing_loyal(self) -> None:
        segment = self.segment_one(
            make_row(
                CUSTOMER_A,
                sales_order_count=3,
                gross_sales=Decimal("3000.0000"),
                net_revenue=Decimal("3000.0000"),
                first_order_at=at(2026, 7, 1),
                last_order_at=at(2026, 10, 10),
            )
        )

        self.assertEqual(segment.lifecycle_status, LIFECYCLE_INACTIVE)
        self.assertEqual(segment.flags, (FLAG_RETURNING, FLAG_AT_RISK))
        self.assertEqual(segment.rfm.recency, 3)
        self.assertEqual(segment.rfm.frequency, 3)
        self.assertEqual(segment.at_risk_reasons, (RISK_LAPSING_LOYAL,))
        self.assertEqual(segment.risk_level, RISK_LEVEL_MEDIUM)

    def test_vector_3_active_but_cadence_overdue(self) -> None:
        segment = self.segment_one(
            make_row(
                CUSTOMER_A,
                sales_order_count=4,
                gross_sales=Decimal("4000.0000"),
                net_revenue=Decimal("4000.0000"),
                first_order_at=at(2026, 10, 25),
                last_order_at=at(2026, 11, 10),
            )
        )

        self.assertEqual(segment.lifecycle_status, LIFECYCLE_ACTIVE)
        self.assertEqual(segment.flags, (FLAG_RETURNING, FLAG_AT_RISK))
        self.assertEqual(segment.at_risk_reasons, (RISK_CADENCE_OVERDUE,))
        self.assertEqual(segment.risk_level, RISK_LEVEL_MEDIUM)

    def test_vector_4_inactive_one_timer(self) -> None:
        segment = self.segment_one(
            make_row(
                CUSTOMER_A,
                sales_order_count=1,
                gross_sales=Decimal("500.0000"),
                net_revenue=Decimal("500.0000"),
                first_order_at=at(2026, 9, 15),
                last_order_at=at(2026, 9, 15),
            )
        )

        self.assertEqual(segment.lifecycle_status, LIFECYCLE_INACTIVE)
        self.assertEqual(segment.flags, ())
        self.assertEqual(segment.at_risk_reasons, ())
        self.assertIsNone(segment.risk_level)
        self.assertEqual(segment.rfm.recency, 2)
        self.assertEqual(segment.rfm.frequency, 1)

    def test_vector_5_all_orders_fully_refunded(self) -> None:
        segment = self.segment_one(
            make_row(
                CUSTOMER_A,
                sales_order_count=2,
                fully_refunded_order_count=2,
                gross_sales=Decimal("1000.0000"),
                refunded_amount=Decimal("1000.0000"),
                net_revenue=Decimal("0"),
                first_order_at=at(2026, 10, 1),
                last_order_at=at(2026, 11, 20),
            )
        )

        self.assertEqual(segment.lifecycle_status, LIFECYCLE_NO_NET_VALUE)
        self.assertEqual(segment.flags, ())
        self.assertIsNone(segment.rfm.score)

    def test_vector_6_only_cancelled_orders(self) -> None:
        segment = self.segment_one(
            make_row(
                CUSTOMER_A,
                sales_order_count=0,
                cancelled_order_count=2,
                gross_sales=Decimal("0"),
                net_revenue=Decimal("0"),
            )
        )

        self.assertEqual(segment.lifecycle_status, LIFECYCLE_NO_PURCHASE)
        self.assertEqual(segment.flags, ())
        self.assertIsNone(segment.rfm.score)
        self.assertEqual(segment.cancelled_order_count, 2)

    def test_vector_7_refund_friction(self) -> None:
        segment = self.segment_one(
            make_row(
                CUSTOMER_A,
                sales_order_count=2,
                partially_refunded_order_count=1,
                gross_sales=Decimal("10000.0000"),
                refunded_amount=Decimal("3500.0000"),
                net_revenue=Decimal("6500.0000"),
                first_order_at=at(2026, 10, 21),
                last_order_at=at(2026, 11, 20),
            )
        )

        self.assertEqual(segment.lifecycle_status, LIFECYCLE_ACTIVE)
        self.assertEqual(segment.at_risk_reasons, (RISK_REFUND_FRICTION,))
        self.assertEqual(segment.risk_level, RISK_LEVEL_MEDIUM)
        self.assertEqual(segment.refund_rate, Decimal("0.3500"))
        self.assertEqual(segment.net_revenue, Decimal("6500.0000"))

    def test_vector_8_dormant(self) -> None:
        segment = self.segment_one(
            make_row(
                CUSTOMER_A,
                sales_order_count=3,
                gross_sales=Decimal("3000.0000"),
                net_revenue=Decimal("3000.0000"),
                first_order_at=at(2026, 1, 5),
                last_order_at=at(2026, 4, 1),
            )
        )

        self.assertEqual(segment.lifecycle_status, LIFECYCLE_INACTIVE)
        self.assertEqual(segment.flags, (FLAG_RETURNING, FLAG_DORMANT))
        self.assertEqual(segment.at_risk_reasons, ())
        self.assertIsNone(segment.risk_level)

    def test_vector_b1_day_30_active_day_31_inactive(self) -> None:
        service, _fake = make_service(
            [
                make_row(
                    CUSTOMER_A,
                    sales_order_count=1,
                    gross_sales=Decimal("500.0000"),
                    net_revenue=Decimal("500.0000"),
                    first_order_at=at(2026, 10, 31),
                    last_order_at=at(2026, 10, 31),
                ),
                make_row(
                    CUSTOMER_B,
                    sales_order_count=1,
                    gross_sales=Decimal("500.0000"),
                    net_revenue=Decimal("500.0000"),
                    first_order_at=at(2026, 10, 30),
                    last_order_at=at(2026, 10, 30),
                ),
            ]
        )

        segments = {segment.customer_id: segment for segment in cohort(service)}

        self.assertEqual(segments[CUSTOMER_A].lifecycle_status, LIFECYCLE_ACTIVE)
        self.assertEqual(segments[CUSTOMER_A].days_since_last_order, 30)
        self.assertEqual(segments[CUSTOMER_B].lifecycle_status, LIFECYCLE_INACTIVE)
        self.assertEqual(segments[CUSTOMER_B].days_since_last_order, 31)

    def test_monetary_cohort_of_ten_customers(self) -> None:
        # Cohort net revenues [100 .. 1000 step 100]: plan Section 4.7 gives
        # M = [1, 2, 2, 2, 3, 3, 3, 3, 4, 4] (n = 10, median 550).
        rows = []
        expected_m = [1, 2, 2, 2, 3, 3, 3, 3, 4, 4]
        ids = []
        for index in range(10):
            customer_id = UUID(f"00000000-0000-4000-8000-{index:012d}")
            ids.append(customer_id)
            net = Decimal(100 * (index + 1))
            rows.append(
                make_row(
                    customer_id,
                    sales_order_count=2,
                    gross_sales=net,
                    net_revenue=net,
                    first_order_at=at(2026, 11, 1),
                    last_order_at=at(2026, 11, 29),
                )
            )
        service, _fake = make_service(rows)

        segments = {segment.customer_id: segment for segment in cohort(service)}

        for customer_id, m in zip(ids, expected_m):
            segment = segments[customer_id]
            self.assertEqual(segment.rfm.monetary, m, customer_id)
            self.assertFalse(segment.rfm.m_low_confidence)
        # Only the two M=4 customers are high value (net orders >= 2).
        high_value = [
            customer_id
            for customer_id in ids
            if FLAG_HIGH_VALUE in segments[customer_id].flags
        ]
        self.assertEqual(high_value, [ids[8], ids[9]])


class TestCustomerProfile(unittest.TestCase):
    """Single-customer lookup and the no-metrics-rows contract."""

    ROWS = [
        make_row(
            CUSTOMER_A,
            customer_type="guest",
            sales_order_count=2,
            gross_sales=Decimal("4500.0000"),
            net_revenue=Decimal("4500.0000"),
            first_order_at=at(2026, 5, 1),
            last_order_at=at(2026, 11, 25),
        ),
        make_row(
            CUSTOMER_B,
            sales_order_count=1,
            gross_sales=Decimal("90.0000"),
            net_revenue=Decimal("90.0000"),
            first_order_at=at(2026, 11, 28),
            last_order_at=at(2026, 11, 28),
        ),
    ]

    def test_profile_matches_the_cohort_segment(self) -> None:
        service, _fake = make_service(self.ROWS)

        profile = run_async(
            service.get_customer_profile(CUSTOMER_A, as_of=AS_OF, primary_currency="INR")
        )
        (expected,) = [s for s in cohort(service) if s.customer_id == CUSTOMER_A]

        self.assertIsInstance(profile, CustomerSegment)
        self.assertEqual(profile, expected)
        self.assertEqual(profile.customer_type, "guest")

    def test_customer_without_metrics_rows_is_no_purchase(self) -> None:
        service, _fake = make_service(self.ROWS)

        profile = run_async(
            service.get_customer_profile(CUSTOMER_E, as_of=AS_OF, primary_currency="INR")
        )

        # Segmentation contract: empty rows means "no metrics row".
        self.assertEqual(profile.customer_id, CUSTOMER_E)
        self.assertIsNone(profile.customer_type)
        self.assertEqual(profile.lifecycle_status, LIFECYCLE_NO_PURCHASE)
        self.assertEqual(profile.flags, ())
        self.assertIsNone(profile.rfm.score)
        self.assertEqual(profile.sales_order_count, 0)

    def test_profiles_have_no_email_or_phone_fields(self) -> None:
        service, _fake = make_service(self.ROWS)

        profiles = cohort(service)
        profiles.append(
            run_async(
                service.get_customer_profile(CUSTOMER_E, as_of=AS_OF, primary_currency="INR")
            )
        )

        field_names = {field.name for field in dataclasses.fields(CustomerSegment)}
        self.assertNotIn("email", field_names)
        self.assertNotIn("phone", field_names)
        for profile in profiles:
            # The service returns engine segments only - no wrapper carrying
            # personal data is ever attached.
            self.assertIsInstance(profile, CustomerSegment)
            self.assertEqual(
                {field.name for field in dataclasses.fields(profile)}, field_names
            )


class TestSegmentListFiltering(unittest.TestCase):
    """Section 8.1 filters over an in-memory segment list."""

    def setUp(self) -> None:
        self.service, self.fake = make_service(
            [
                make_row(  # F1: active registered returning
                    CUSTOMER_A,
                    sales_order_count=2,
                    gross_sales=Decimal("500.0000"),
                    net_revenue=Decimal("500.0000"),
                    first_order_at=at(2026, 11, 10),
                    last_order_at=at(2026, 11, 25),
                ),
                make_row(  # F2: inactive, at risk (lapsing), medium
                    CUSTOMER_B,
                    sales_order_count=3,
                    gross_sales=Decimal("400.0000"),
                    net_revenue=Decimal("400.0000"),
                    first_order_at=at(2026, 7, 1),
                    last_order_at=at(2026, 10, 10),
                ),
                make_row(  # F3: active guest one-timer
                    CUSTOMER_C,
                    customer_type="guest",
                    sales_order_count=1,
                    gross_sales=Decimal("300.0000"),
                    net_revenue=Decimal("300.0000"),
                    first_order_at=at(2026, 11, 20),
                    last_order_at=at(2026, 11, 20),
                ),
                make_row(  # F4: no net value
                    CUSTOMER_D,
                    sales_order_count=2,
                    fully_refunded_order_count=2,
                    gross_sales=Decimal("200.0000"),
                    refunded_amount=Decimal("200.0000"),
                    net_revenue=Decimal("0"),
                    first_order_at=at(2026, 10, 1),
                    last_order_at=at(2026, 11, 20),
                ),
                make_row(  # F5: dormant
                    CUSTOMER_E,
                    sales_order_count=3,
                    gross_sales=Decimal("700.0000"),
                    net_revenue=Decimal("700.0000"),
                    first_order_at=at(2026, 1, 5),
                    last_order_at=at(2026, 4, 1),
                ),
            ]
        )

    def ids(self, **filter_kwargs) -> list[UUID]:
        items, total = run_async(
            self.service.list_segments(
                as_of=AS_OF,
                primary_currency="INR",
                page_size=100,
                filters=SegmentFilters(**filter_kwargs),
            )
        )
        self.assertEqual(total, len(items))
        return [segment.customer_id for segment in items]

    def test_filter_by_lifecycle_status(self) -> None:
        # list_segments applies the default net_revenue sort after filtering.
        self.assertEqual(
            self.ids(lifecycle_status=LIFECYCLE_ACTIVE), [CUSTOMER_A, CUSTOMER_C]
        )
        self.assertEqual(
            self.ids(lifecycle_status=LIFECYCLE_INACTIVE), [CUSTOMER_E, CUSTOMER_B]
        )

    def test_filter_by_flag(self) -> None:
        self.assertEqual(self.ids(flag=FLAG_AT_RISK), [CUSTOMER_B])
        self.assertEqual(
            self.ids(flag=FLAG_RETURNING), [CUSTOMER_E, CUSTOMER_A, CUSTOMER_B]
        )
        self.assertEqual(
            self.ids(flag=FLAG_DORMANT), [CUSTOMER_E]
        )

    def test_filter_by_risk_level(self) -> None:
        self.assertEqual(self.ids(risk_level=RISK_LEVEL_MEDIUM), [CUSTOMER_B])

    def test_filter_by_customer_type(self) -> None:
        self.assertEqual(self.ids(customer_type="guest"), [CUSTOMER_C])
        self.assertEqual(
            self.ids(customer_type="registered"),
            [CUSTOMER_E, CUSTOMER_A, CUSTOMER_B, CUSTOMER_D],
        )

    def test_filters_combine_with_and(self) -> None:
        self.assertEqual(
            self.ids(lifecycle_status=LIFECYCLE_ACTIVE, customer_type="guest"),
            [CUSTOMER_C],
        )

    def test_no_filters_returns_everything(self) -> None:
        # Default sort: net revenue descending (D has net revenue zero).
        self.assertEqual(
            self.ids(),
            [CUSTOMER_E, CUSTOMER_A, CUSTOMER_B, CUSTOMER_C, CUSTOMER_D],
        )

    def test_invalid_filter_values_fail_closed_before_loading(self) -> None:
        for bad in (
            {"lifecycle_status": "bogus"},
            {"flag": "whale"},
            {"risk_level": "low"},
            {"customer_type": "alien"},
        ):
            with self.subTest(filters=bad):
                with self.assertRaises(ValueError):
                    run_async(
                        self.service.list_segments(
                            as_of=AS_OF,
                            primary_currency="INR",
                            filters=SegmentFilters(**bad),
                        )
                    )
                self.assertEqual(self.fake.load_calls, 0)


class TestSegmentListSorting(unittest.TestCase):
    """Deterministic ordering with a UUID tiebreak (Section 8.1 sorts)."""

    def setUp(self) -> None:
        # Revenues: C 9000 > B = A 4500 (UUID tie: B < A), D has no INR row.
        # RFM totals: A 12 > B = C 9 (UUID tie: B < C), D unscored.
        # Recency (days): D 5 < A 10 < B 20 < C 29.
        self.service, self.fake = make_service(
            [
                make_row(  # A: 6 orders, d=10 -> R4 F5 M3 = 12
                    SORT_A,
                    sales_order_count=6,
                    gross_sales=Decimal("4500.0000"),
                    net_revenue=Decimal("4500.0000"),
                    first_order_at=at(2026, 11, 1),
                    last_order_at=at(2026, 11, 20),
                ),
                make_row(  # B: 2 orders, d=20 -> R4 F2 M3 = 9
                    SORT_B,
                    sales_order_count=2,
                    gross_sales=Decimal("4500.0000"),
                    net_revenue=Decimal("4500.0000"),
                    first_order_at=at(2026, 10, 21),
                    last_order_at=at(2026, 11, 10),
                ),
                make_row(  # C: 2 orders, d=29 -> R4 F2 M3 = 9
                    SORT_C,
                    sales_order_count=2,
                    gross_sales=Decimal("9000.0000"),
                    net_revenue=Decimal("9000.0000"),
                    first_order_at=at(2026, 10, 3),
                    last_order_at=at(2026, 11, 1),
                ),
                make_row(  # D: EUR only -> no primary money
                    SORT_D,
                    currency="EUR",
                    sales_order_count=2,
                    gross_sales=Decimal("80.0000"),
                    net_revenue=Decimal("80.0000"),
                    first_order_at=at(2026, 11, 1),
                    last_order_at=at(2026, 11, 25),
                ),
            ]
        )

    def ids(self, sort: str) -> list[UUID]:
        items, _total = run_async(
            self.service.list_segments(
                as_of=AS_OF, primary_currency="INR", page_size=100, sort=sort
            )
        )
        return [segment.customer_id for segment in items]

    def test_default_sort_is_net_revenue_descending_with_uuid_tiebreak(self) -> None:
        self.assertEqual(DEFAULT_SEGMENT_SORT, "net_revenue")
        self.assertEqual(self.ids("net_revenue"), [SORT_C, SORT_B, SORT_A, SORT_D])

    def test_sort_by_rfm_total_descending(self) -> None:
        self.assertEqual(self.ids("rfm_total"), [SORT_A, SORT_B, SORT_C, SORT_D])

    def test_sort_by_recency_most_recent_first(self) -> None:
        self.assertEqual(self.ids("recency"), [SORT_D, SORT_A, SORT_B, SORT_C])

    def test_missing_primary_currency_money_sorts_last(self) -> None:
        items, _total = run_async(
            self.service.list_segments(as_of=AS_OF, primary_currency="INR")
        )
        self.assertEqual(items[-1].customer_id, SORT_D)
        self.assertIsNone(items[-1].net_revenue)

    def test_invalid_sort_fails_closed_before_loading(self) -> None:
        with self.assertRaises(ValueError):
            run_async(
                self.service.list_segments(
                    as_of=AS_OF, primary_currency="INR", sort="revenue"
                )
            )
        self.assertEqual(self.fake.load_calls, 0)


class TestSegmentListPagination(unittest.TestCase):
    """1-based in-memory pagination following the shared conventions."""

    def setUp(self) -> None:
        rows = [
            make_row(
                UUID(f"00000000-0000-4000-8000-0000000001{index:02d}"),
                sales_order_count=1,
                gross_sales=Decimal(f"{100 * (index + 1)}.0000"),
                net_revenue=Decimal(f"{100 * (index + 1)}.0000"),
                first_order_at=at(2026, 11, 1),
                last_order_at=at(2026, 11, 25),
            )
            for index in range(5)
        ]
        self.service, self.fake = make_service(rows)

    def page(self, **overrides):
        kwargs = dict(as_of=AS_OF, primary_currency="INR")
        kwargs.update(overrides)
        return run_async(self.service.list_segments(**kwargs))

    def test_first_and_middle_pages(self) -> None:
        items, total = self.page(page=1, page_size=2)
        self.assertEqual(len(items), 2)
        self.assertEqual(total, 5)

        items, total = self.page(page=2, page_size=2)
        self.assertEqual(len(items), 2)
        self.assertEqual(total, 5)

    def test_last_page_is_partial(self) -> None:
        items, total = self.page(page=3, page_size=2)
        self.assertEqual(len(items), 1)
        self.assertEqual(total, 5)

    def test_page_beyond_range_is_empty_with_full_total(self) -> None:
        items, total = self.page(page=4, page_size=2)
        self.assertEqual(items, [])
        self.assertEqual(total, 5)

    def test_total_counts_filtered_result_before_pagination(self) -> None:
        items, total = self.page(
            page=1,
            page_size=2,
            filters=SegmentFilters(lifecycle_status=LIFECYCLE_ACTIVE),
        )
        self.assertEqual(len(items), 2)
        self.assertEqual(total, 5)

    def test_invalid_pages_fail_closed_before_loading(self) -> None:
        for bad in (
            {"page": 0},
            {"page": -1},
            {"page_size": 0},
            {"page_size": 101},
        ):
            with self.subTest(params=bad):
                with self.assertRaises(ValueError):
                    self.page(**bad)
                self.assertEqual(self.fake.load_calls, 0)

    def test_page_size_100_is_allowed(self) -> None:
        items, total = self.page(page=1, page_size=100)
        self.assertEqual(len(items), 5)
        self.assertEqual(total, 5)


class TestAsOfValidation(unittest.TestCase):
    """``as_of`` is injected and must be timezone-aware."""

    def setUp(self) -> None:
        self.service, self.fake = make_service(
            [make_row(CUSTOMER_A, first_order_at=at(2026, 11, 1), last_order_at=at(2026, 11, 25))]
        )

    def test_naive_as_of_is_rejected_before_repository_call(self) -> None:
        for method in (
            lambda: self.service.segment_cohort(as_of=datetime(2026, 11, 30)),
            lambda: self.service.list_segments(as_of=datetime(2026, 11, 30)),
            lambda: self.service.get_customer_profile(
                CUSTOMER_A, as_of=datetime(2026, 11, 30)
            ),
        ):
            with self.subTest(method=method):
                with self.assertRaises(ValueError):
                    run_async(method())
                self.assertEqual(self.fake.load_calls, 0)

    def test_non_datetime_as_of_is_a_type_error(self) -> None:
        with self.assertRaises(TypeError):
            run_async(self.service.segment_cohort(as_of="2026-11-30T00:00:00Z"))

    def test_aware_non_utc_as_of_matches_the_same_instant(self) -> None:
        ist = timezone(timedelta(hours=5, minutes=30))
        as_of_ist = datetime(2026, 11, 30, 5, 30, tzinfo=ist)

        utc_segments = cohort(self.service)
        ist_segments = run_async(
            self.service.segment_cohort(as_of=as_of_ist, primary_currency="INR")
        )

        self.assertEqual(utc_segments, ist_segments)


if __name__ == "__main__":
    unittest.main()
