"""Deterministic customer segmentation tests (AI Phase 1).

Every expectation comes from the implementation plan: the worked vectors of
Section 4.7 (``as_of`` = 2026-11-30T00:00:00Z, primary currency INR) and the
rule definitions of Sections 4.1-4.6 and 4.8. The engine under test is pure
Python, so these tests use no database, no API, no network, no Gemini and no
system clock; every timestamp is timezone-aware and every monetary value is a
``Decimal``.

Module-level helpers build *inputs only*; all expected values are written out
literally in the tests.

Test groups
-----------
* ``TestDaysSinceLastOrder``        - Section 4.1 day arithmetic.
* ``TestRecencyAndFrequencyBands``  - Section 4.5 fixed R/F bands.
* ``TestPlanSection4Point7Vectors`` - the eight worked vectors plus boundary B1.
* ``TestCustomerMetadataPassthrough`` - Section 4.8 guest/registered passthrough.
* ``TestAtRiskRules``               - Section 4.6 reasons, boundaries, risk level.
* ``TestMonetaryScoring``           - the three cohort-size scoring vectors.
* ``TestMultipleCurrencies``        - Section 4.2: currencies are never combined.
* ``TestAtRiskEligibility``         - the positive primary-currency net revenue gate.
* ``TestInputValidation``           - fail-closed behaviour for invalid inputs.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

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
    RISK_REFUND_FRICTION,
    RISK_LEVEL_HIGH,
    RISK_LEVEL_MEDIUM,
)
from app.services.ai.segmentation import (
    CurrencyMetrics,
    CustomerMetrics,
    CustomerSegment,
    build_monetary_cohort,
    days_since_last_order,
    frequency_score,
    monetary_score,
    net_orders,
    pick_primary_currency,
    recency_score,
    risk_level,
    segment_customer,
    segment_customers,
)

# ---------------------------------------------------------------------------
# Fixed timeline and currencies (plan Section 4.7)
# ---------------------------------------------------------------------------

AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)
PRIMARY_CURRENCY = "INR"

#: Section 4.7 monetary vector: n = 10, median 550, median-ratio scoring.
TEN_CUSTOMER_REVENUES: tuple[Decimal, ...] = tuple(
    Decimal(value) for value in range(100, 1001, 100)
)
TEN_CUSTOMER_EXPECTED_SCORES: tuple[int, ...] = (1, 2, 2, 2, 3, 3, 3, 3, 4, 4)

#: Section 4.7 monetary vector: n = 20, percentile scoring, values 1..20.
TWENTY_CUSTOMER_REVENUES: tuple[Decimal, ...] = tuple(
    Decimal(value) for value in range(1, 21)
)
TWENTY_CUSTOMER_EXPECTED_SCORES: tuple[int, ...] = (
    1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5,
)


# ---------------------------------------------------------------------------
# Input builders (inputs only - no expected-value logic)
# ---------------------------------------------------------------------------


def make_row(
    *,
    currency: str = PRIMARY_CURRENCY,
    sales_order_count: int,
    gross_sales: Decimal,
    refunded_amount: Decimal,
    net_revenue: Decimal,
    fully_refunded_order_count: int = 0,
    partially_refunded_order_count: int = 0,
    cancelled_order_count: int = 0,
    first_order_at: datetime | None = None,
    last_order_at: datetime | None = None,
) -> CurrencyMetrics:
    """Build one ``v_customer_metrics``-style row for a single currency."""
    return CurrencyMetrics(
        currency=currency,
        sales_order_count=sales_order_count,
        gross_sales=gross_sales,
        refunded_amount=refunded_amount,
        net_revenue=net_revenue,
        fully_refunded_order_count=fully_refunded_order_count,
        partially_refunded_order_count=partially_refunded_order_count,
        cancelled_order_count=cancelled_order_count,
        first_order_at=first_order_at,
        last_order_at=last_order_at,
    )


def make_customer(
    rows: Iterable[CurrencyMetrics],
    *,
    customer_id: UUID | None = None,
    customer_type: str | None = "registered",
) -> CustomerMetrics:
    """Build one customer from its metrics rows (empty rows = no metrics row)."""
    return CustomerMetrics(
        customer_id=customer_id if customer_id is not None else uuid4(),
        customer_type=customer_type,
        rows=tuple(rows),
    )


def segment_one(
    rows: Iterable[CurrencyMetrics],
    *,
    customer_type: str | None = "registered",
    as_of: datetime = AS_OF,
    primary_currency: str | None = PRIMARY_CURRENCY,
) -> CustomerSegment:
    """Segment a single customer.

    The monetary cohort therefore has at most one member, so Section 4.5
    applies: n < 5 means M = 3 with ``m_low_confidence`` whenever the customer
    has positive net revenue in the primary currency.
    """
    customer = make_customer(rows, customer_type=customer_type)
    return segment_customers(
        [customer], as_of=as_of, primary_currency=primary_currency
    )[0]


def customer_with_net_revenue(
    net_revenue: Decimal,
    *,
    currency: str = PRIMARY_CURRENCY,
    order_count: int = 1,
    days_ago: int = 5,
    customer_type: str | None = "registered",
) -> CustomerMetrics:
    """Build an active, never-refunded customer whose net revenue is given."""
    last_order_at = AS_OF - timedelta(days=days_ago)
    return make_customer(
        [
            make_row(
                currency=currency,
                sales_order_count=order_count,
                gross_sales=net_revenue,
                refunded_amount=Decimal("0"),
                net_revenue=net_revenue,
                first_order_at=last_order_at - timedelta(days=7 * (order_count - 1)),
                last_order_at=last_order_at,
            )
        ],
        customer_type=customer_type,
    )


def lapsing_shape_row(
    *,
    currency: str = PRIMARY_CURRENCY,
    gross_sales: Decimal,
    refunded_amount: Decimal,
    net_revenue: Decimal,
) -> CurrencyMetrics:
    """Build the Section 4.7 vector-2 shape: 3 orders, 51 days since the last.

    First order 2026-07-01, last order 2026-10-10: average interval 50.5 days,
    so 1.5 x 50.5 = 75.75 > 51 keeps the cadence rule quiet and isolates the
    lapsing-loyal rule.
    """
    return make_row(
        currency=currency,
        sales_order_count=3,
        gross_sales=gross_sales,
        refunded_amount=refunded_amount,
        net_revenue=net_revenue,
        first_order_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
        last_order_at=datetime(2026, 10, 10, tzinfo=timezone.utc),
    )


# ---------------------------------------------------------------------------
# Section 4.1: days since last order
# ---------------------------------------------------------------------------


class TestDaysSinceLastOrder:
    """Whole days from the last order to ``as_of``: floored, never negative."""

    def test_partial_days_are_floored(self) -> None:
        last_order_at = AS_OF - timedelta(days=5, hours=12)
        assert days_since_last_order(last_order_at, AS_OF) == 5

    def test_exact_day_boundaries(self) -> None:
        assert days_since_last_order(AS_OF - timedelta(days=30), AS_OF) == 30
        assert days_since_last_order(AS_OF - timedelta(days=31), AS_OF) == 31

    def test_future_order_date_is_never_negative(self) -> None:
        assert days_since_last_order(AS_OF + timedelta(days=3), AS_OF) == 0

    def test_missing_order_date_returns_none(self) -> None:
        assert days_since_last_order(None, AS_OF) is None


# ---------------------------------------------------------------------------
# Section 4.5: fixed recency and frequency bands
# ---------------------------------------------------------------------------


class TestRecencyAndFrequencyBands:
    """The fixed R/F bands, including every band boundary."""

    @pytest.mark.parametrize(
        ("days", "expected"),
        [
            (0, 5),
            (14, 5),
            (15, 4),
            (30, 4),
            (31, 3),
            (60, 3),
            (61, 2),
            (120, 2),
            (121, 1),
            (400, 1),
        ],
    )
    def test_recency_score_bands(self, days: int, expected: int) -> None:
        assert recency_score(days) == expected

    @pytest.mark.parametrize(
        ("orders", "expected"),
        [(1, 1), (2, 2), (3, 3), (4, 4), (5, 4), (6, 5), (12, 5)],
    )
    def test_frequency_score_bands(self, orders: int, expected: int) -> None:
        assert frequency_score(orders) == expected


# ---------------------------------------------------------------------------
# Section 4.7: the eight worked vectors and boundary B1
# ---------------------------------------------------------------------------


class TestPlanSection4Point7Vectors:
    """The worked vectors from the plan, Section 4.7.

    Each customer is segmented alone, so the monetary cohort has one member:
    M = 3 with ``m_low_confidence`` whenever net revenue is positive (Section
    4.5, cohort size n < 5). The plan vectors specify R and F but not M.
    """

    def test_vector_1_loyal_active_customer(self) -> None:
        # 6 orders, last 2026-11-25 (d = 5). Average interval 41.6 days, so
        # 1.5 x 41.6 = 62.4 > 5: not cadence-overdue, not at-risk.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=6,
                    gross_sales=Decimal("12000"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("12000"),
                    first_order_at=datetime(2026, 5, 1, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
                )
            ]
        )
        assert segment.lifecycle_status == LIFECYCLE_ACTIVE
        assert segment.flags == (FLAG_RETURNING,)
        assert segment.at_risk_reasons == ()
        assert segment.risk_level is None
        assert segment.primary_currency == PRIMARY_CURRENCY
        assert segment.as_of == AS_OF
        assert segment.net_orders == 6
        assert segment.days_since_last_order == 5
        assert segment.rfm.recency == 5
        assert segment.rfm.frequency == 5
        assert segment.rfm.monetary == 3
        assert segment.rfm.m_low_confidence is True
        assert segment.rfm.score == "R5F5M3"
        assert segment.rfm.total == 13
        assert segment.avg_days_between_orders == Decimal("41.60")

    def test_vector_2_lapsing_loyal_customer(self) -> None:
        # 3 orders, last 2026-10-10 (d = 51). Average interval 50.5, so
        # 1.5 x 50.5 = 75.75 > 51: no cadence flag, only lapsing_loyal.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=3,
                    gross_sales=Decimal("4500"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("4500"),
                    first_order_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 10, 10, tzinfo=timezone.utc),
                )
            ]
        )
        assert segment.lifecycle_status == LIFECYCLE_INACTIVE
        assert segment.flags == (FLAG_RETURNING, FLAG_AT_RISK)
        assert segment.at_risk_reasons == (RISK_LAPSING_LOYAL,)
        assert segment.risk_level == RISK_LEVEL_MEDIUM
        assert segment.net_orders == 3
        assert segment.days_since_last_order == 51
        assert segment.rfm.recency == 3
        assert segment.rfm.frequency == 3
        assert segment.avg_days_between_orders == Decimal("50.50")

    def test_vector_3_active_but_cadence_overdue(self) -> None:
        # 4 orders, last 2026-11-10 (d = 20). Average interval 5.33, so
        # 1.5 x 5.33 = 8 <= 20 and 20 >= 14: cadence overdue while active.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=4,
                    gross_sales=Decimal("4000"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("4000"),
                    first_order_at=datetime(2026, 10, 25, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 11, 10, tzinfo=timezone.utc),
                )
            ]
        )
        assert segment.lifecycle_status == LIFECYCLE_ACTIVE
        assert segment.flags == (FLAG_RETURNING, FLAG_AT_RISK)
        assert segment.at_risk_reasons == (RISK_CADENCE_OVERDUE,)
        assert segment.risk_level == RISK_LEVEL_MEDIUM
        assert segment.days_since_last_order == 20
        assert segment.rfm.recency == 4
        assert segment.rfm.frequency == 4
        assert segment.avg_days_between_orders == Decimal("5.33")

    def test_vector_4_inactive_one_time_customer(self) -> None:
        # 1 order, last 2026-09-15 (d = 76). Inactive but not returning, not
        # dormant (76 <= 90) and not at-risk (no reason can apply to 1 order).
        segment = segment_one(
            [
                make_row(
                    sales_order_count=1,
                    gross_sales=Decimal("1500"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("1500"),
                    first_order_at=datetime(2026, 9, 15, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 9, 15, tzinfo=timezone.utc),
                )
            ]
        )
        assert segment.lifecycle_status == LIFECYCLE_INACTIVE
        assert segment.flags == ()
        assert segment.at_risk_reasons == ()
        assert segment.risk_level is None
        assert segment.net_orders == 1
        assert segment.days_since_last_order == 76
        assert segment.rfm.recency == 2
        assert segment.rfm.frequency == 1
        assert segment.avg_days_between_orders is None

    def test_vector_5_all_orders_fully_refunded(self) -> None:
        # 2 orders, both fully refunded: net value zero, so no flags, no
        # scores and no at-risk warning.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=2,
                    fully_refunded_order_count=2,
                    gross_sales=Decimal("5000"),
                    refunded_amount=Decimal("5000"),
                    net_revenue=Decimal("0"),
                    first_order_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
                )
            ]
        )
        assert segment.lifecycle_status == LIFECYCLE_NO_NET_VALUE
        assert segment.flags == ()
        assert segment.at_risk_reasons == ()
        assert segment.risk_level is None
        assert segment.sales_order_count == 2
        assert segment.net_orders == 0
        assert segment.fully_refunded_order_count == 2
        assert segment.rfm.recency is None
        assert segment.rfm.frequency is None
        assert segment.rfm.monetary is None
        assert segment.rfm.m_low_confidence is False
        assert segment.rfm.score is None
        assert segment.rfm.total is None

    def test_vector_6_only_cancelled_orders(self) -> None:
        # sales_order_count = 0 with 2 cancelled orders: no_purchase.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=0,
                    cancelled_order_count=2,
                    gross_sales=Decimal("0"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("0"),
                )
            ]
        )
        assert segment.lifecycle_status == LIFECYCLE_NO_PURCHASE
        assert segment.flags == ()
        assert segment.at_risk_reasons == ()
        assert segment.risk_level is None
        assert segment.sales_order_count == 0
        assert segment.net_orders == 0
        assert segment.cancelled_order_count == 2
        assert segment.days_since_last_order is None
        assert segment.rfm.recency is None
        assert segment.rfm.frequency is None
        assert segment.rfm.monetary is None

    def test_customer_without_metrics_rows_is_no_purchase(self) -> None:
        # Section 4.3: "no metrics row" is no_purchase, like a zero sales count.
        segment = segment_one([])
        assert segment.lifecycle_status == LIFECYCLE_NO_PURCHASE
        assert segment.flags == ()
        assert segment.net_orders == 0
        assert segment.days_since_last_order is None
        assert segment.gross_sales is None
        assert segment.rfm.score is None

    def test_vector_7_refund_friction(self) -> None:
        # 2 orders, gross 10000, refunded 3500 (35% >= 30%), last 2026-11-20.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=2,
                    partially_refunded_order_count=1,
                    gross_sales=Decimal("10000"),
                    refunded_amount=Decimal("3500"),
                    net_revenue=Decimal("6500"),
                    first_order_at=datetime(2026, 11, 5, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
                )
            ]
        )
        assert segment.lifecycle_status == LIFECYCLE_ACTIVE
        assert segment.flags == (FLAG_RETURNING, FLAG_AT_RISK)
        assert segment.at_risk_reasons == (RISK_REFUND_FRICTION,)
        assert segment.risk_level == RISK_LEVEL_MEDIUM
        assert segment.refund_rate == Decimal("0.3500")
        assert segment.days_since_last_order == 10
        assert segment.rfm.recency == 5
        assert segment.rfm.frequency == 2

    def test_vector_8_dormant_customer(self) -> None:
        # 3 orders, last 2026-04-01 (d = 243): dormant and far outside the
        # 90-day at-risk window.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=3,
                    gross_sales=Decimal("6000"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("6000"),
                    first_order_at=datetime(2026, 1, 15, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
                )
            ]
        )
        assert segment.lifecycle_status == LIFECYCLE_INACTIVE
        assert segment.flags == (FLAG_RETURNING, FLAG_DORMANT)
        assert segment.at_risk_reasons == ()
        assert segment.risk_level is None
        assert segment.days_since_last_order == 243
        assert segment.rfm.recency == 1
        assert segment.rfm.frequency == 3

    def test_boundary_b1_thirty_days_active_thirty_one_inactive(self) -> None:
        def one_timer_last_ordering_days_ago(days: int) -> CurrencyMetrics:
            last_order_at = AS_OF - timedelta(days=days)
            return make_row(
                sales_order_count=1,
                gross_sales=Decimal("1000"),
                refunded_amount=Decimal("0"),
                net_revenue=Decimal("1000"),
                first_order_at=last_order_at,
                last_order_at=last_order_at,
            )

        at_thirty_days = segment_one([one_timer_last_ordering_days_ago(30)])
        assert at_thirty_days.lifecycle_status == LIFECYCLE_ACTIVE
        assert at_thirty_days.days_since_last_order == 30
        assert at_thirty_days.rfm.recency == 4
        # new_customer needs net_orders = 1 and days <= 30 (Section 4.4):
        assert at_thirty_days.flags == (FLAG_NEW_CUSTOMER,)

        at_thirty_one_days = segment_one([one_timer_last_ordering_days_ago(31)])
        assert at_thirty_one_days.lifecycle_status == LIFECYCLE_INACTIVE
        assert at_thirty_one_days.days_since_last_order == 31
        assert at_thirty_one_days.rfm.recency == 3
        # Not new_customer (31 > 30), not returning (1 order), not at-risk:
        assert at_thirty_one_days.flags == ()


# ---------------------------------------------------------------------------
# Section 4.8: customer type passthrough
# ---------------------------------------------------------------------------


class TestCustomerMetadataPassthrough:
    """Guests are their own customers; ``customer_type`` is carried through."""

    @pytest.mark.parametrize("customer_type", [None, "registered", "guest"])
    def test_customer_metadata_is_passed_through(
        self, customer_type: str | None
    ) -> None:
        customer = customer_with_net_revenue(
            Decimal("500"), customer_type=customer_type
        )
        segment = segment_customers(
            [customer], as_of=AS_OF, primary_currency=PRIMARY_CURRENCY
        )[0]
        assert segment.customer_id == customer.customer_id
        assert segment.customer_type == customer_type
        assert segment.as_of == AS_OF


# ---------------------------------------------------------------------------
# Section 4.6: at-risk reasons, boundaries and risk level
# ---------------------------------------------------------------------------


class TestAtRiskRules:
    """At-risk is a rule-based warning; the level escalates per Section 4.6."""

    def test_risk_level_matrix(self) -> None:
        assert risk_level((), high_value=False) is None
        assert risk_level((RISK_LAPSING_LOYAL,), high_value=False) == RISK_LEVEL_MEDIUM
        assert (
            risk_level((RISK_LAPSING_LOYAL, RISK_REFUND_FRICTION), high_value=False)
            == RISK_LEVEL_HIGH
        )
        assert risk_level((RISK_REFUND_FRICTION,), high_value=True) == RISK_LEVEL_HIGH

    def test_two_reasons_escalate_to_high_risk(self) -> None:
        # 3 orders, 51 days since the last order, 35% refunded:
        # lapsing_loyal + refund_friction.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=3,
                    partially_refunded_order_count=1,
                    gross_sales=Decimal("10000"),
                    refunded_amount=Decimal("3500"),
                    net_revenue=Decimal("6500"),
                    first_order_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 10, 10, tzinfo=timezone.utc),
                )
            ]
        )
        assert segment.at_risk_reasons == (RISK_LAPSING_LOYAL, RISK_REFUND_FRICTION)
        assert segment.risk_level == RISK_LEVEL_HIGH
        assert FLAG_AT_RISK in segment.flags

    def test_high_value_customer_with_single_reason_is_high_risk(self) -> None:
        # Five customers, cohort [100, 200, 300, 400, 1000], median 300:
        # only net 1000 scores M = 5 (>= 3 x median), so only that customer
        # is high_value, and high_value + one reason escalates to high.
        customers = [
            customer_with_net_revenue(net_revenue, order_count=2, days_ago=51)
            for net_revenue in (
                Decimal("100"),
                Decimal("200"),
                Decimal("300"),
                Decimal("400"),
                Decimal("1000"),
            )
        ]
        segments = segment_customers(
            customers, as_of=AS_OF, primary_currency=PRIMARY_CURRENCY
        )
        high_value_customer = segments[-1]
        assert high_value_customer.rfm.monetary == 5
        assert FLAG_HIGH_VALUE in high_value_customer.flags
        assert high_value_customer.at_risk_reasons == (RISK_LAPSING_LOYAL,)
        assert high_value_customer.risk_level == RISK_LEVEL_HIGH
        # Everyone has exactly one lapsing_loyal reason; without high_value
        # the level stays medium:
        assert all(
            segment.risk_level == RISK_LEVEL_MEDIUM for segment in segments[:-1]
        )

    def test_cadence_overdue_fires_at_exactly_one_point_five_times_average(self) -> None:
        # 3 orders over a 20-day span: average interval 10, 1.5 x 10 = 15,
        # and 15 days have passed: the >= boundary is inclusive.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=3,
                    gross_sales=Decimal("3000"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("3000"),
                    first_order_at=AS_OF - timedelta(days=35),
                    last_order_at=AS_OF - timedelta(days=15),
                )
            ]
        )
        assert segment.avg_days_between_orders == Decimal("10.00")
        assert segment.at_risk_reasons == (RISK_CADENCE_OVERDUE,)

    def test_cadence_overdue_does_not_fire_below_one_point_five_times_average(self) -> None:
        # Same 20-day span, 14 days since the last order: 14 < 15.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=3,
                    gross_sales=Decimal("3000"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("3000"),
                    first_order_at=AS_OF - timedelta(days=34),
                    last_order_at=AS_OF - timedelta(days=14),
                )
            ]
        )
        assert segment.at_risk_reasons == ()

    def test_cadence_overdue_requires_at_least_fourteen_days_since_last_order(self) -> None:
        # 3 orders over a 16-day span: average interval 8, 1.5 x 8 = 12 <= 13,
        # but 13 < 14 days since the last order.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=3,
                    gross_sales=Decimal("3000"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("3000"),
                    first_order_at=AS_OF - timedelta(days=29),
                    last_order_at=AS_OF - timedelta(days=13),
                )
            ]
        )
        assert RISK_CADENCE_OVERDUE not in segment.at_risk_reasons

    def test_cadence_overdue_ignores_orders_placed_on_one_day(self) -> None:
        # A zero-day span means there is no average interval, so the cadence
        # rule cannot fire; the lapsing reason still applies at 60 days.
        same_day = AS_OF - timedelta(days=60)
        segment = segment_one(
            [
                make_row(
                    sales_order_count=3,
                    gross_sales=Decimal("3000"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("3000"),
                    first_order_at=same_day,
                    last_order_at=same_day,
                )
            ]
        )
        assert segment.avg_days_between_orders is None
        assert segment.at_risk_reasons == (RISK_LAPSING_LOYAL,)

    def test_refund_friction_from_cancelled_orders_alone(self) -> None:
        # 2 cancelled orders is enough on its own: no refund rate, no events.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=3,
                    cancelled_order_count=2,
                    gross_sales=Decimal("3000"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("3000"),
                    first_order_at=AS_OF - timedelta(days=20),
                    last_order_at=AS_OF - timedelta(days=10),
                )
            ]
        )
        assert segment.at_risk_reasons == (RISK_REFUND_FRICTION,)
        assert segment.risk_level == RISK_LEVEL_MEDIUM
        assert segment.cancelled_order_count == 2

    def test_refund_friction_from_refund_event_counts_alone(self) -> None:
        # 1 fully + 1 partially refunded order = 2 refund events, while the
        # refund rate (20%) stays below 30% and nothing was cancelled.
        segment = segment_one(
            [
                make_row(
                    sales_order_count=3,
                    fully_refunded_order_count=1,
                    partially_refunded_order_count=1,
                    gross_sales=Decimal("3000"),
                    refunded_amount=Decimal("600"),
                    net_revenue=Decimal("2400"),
                    first_order_at=AS_OF - timedelta(days=30),
                    last_order_at=AS_OF - timedelta(days=10),
                )
            ]
        )
        assert segment.at_risk_reasons == (RISK_REFUND_FRICTION,)
        assert segment.risk_level == RISK_LEVEL_MEDIUM
        assert segment.fully_refunded_order_count == 1
        assert segment.partially_refunded_order_count == 1

    def test_refund_friction_rate_boundary_at_thirty_percent(self) -> None:
        def segment_refunding(refunded: Decimal) -> CustomerSegment:
            return segment_one(
                [
                    make_row(
                        sales_order_count=2,
                        partially_refunded_order_count=1,
                        gross_sales=Decimal("10000"),
                        refunded_amount=refunded,
                        net_revenue=Decimal("10000") - refunded,
                        first_order_at=AS_OF - timedelta(days=15),
                        last_order_at=AS_OF - timedelta(days=10),
                    )
                ]
            )

        below_threshold = segment_refunding(Decimal("2900"))  # 29% < 30%
        assert below_threshold.at_risk_reasons == ()
        assert below_threshold.risk_level is None

        at_threshold = segment_refunding(Decimal("3000"))  # exactly 30% >= 30%
        assert at_threshold.at_risk_reasons == (RISK_REFUND_FRICTION,)
        assert at_threshold.risk_level == RISK_LEVEL_MEDIUM

    def test_at_risk_window_and_dormant_flag_boundary_at_ninety_days(self) -> None:
        def two_timer_last_ordering_days_ago(days: int) -> CurrencyMetrics:
            last_order_at = AS_OF - timedelta(days=days)
            return make_row(
                sales_order_count=2,
                gross_sales=Decimal("2000"),
                refunded_amount=Decimal("0"),
                net_revenue=Decimal("2000"),
                first_order_at=last_order_at - timedelta(days=7),
                last_order_at=last_order_at,
            )

        at_ninety = segment_one([two_timer_last_ordering_days_ago(90)])
        assert at_ninety.lifecycle_status == LIFECYCLE_INACTIVE
        assert at_ninety.flags == (FLAG_RETURNING, FLAG_AT_RISK)  # dormant needs > 90
        assert at_ninety.at_risk_reasons == (RISK_LAPSING_LOYAL,)  # 90 <= 90
        assert at_ninety.risk_level == RISK_LEVEL_MEDIUM

        at_ninety_one = segment_one([two_timer_last_ordering_days_ago(91)])
        assert at_ninety_one.lifecycle_status == LIFECYCLE_INACTIVE
        assert at_ninety_one.flags == (FLAG_RETURNING, FLAG_DORMANT)
        assert at_ninety_one.at_risk_reasons == ()  # 91 > 90: outside the window
        assert at_ninety_one.risk_level is None


# ---------------------------------------------------------------------------
# Sections 4.5 / 4.7: monetary scoring
# ---------------------------------------------------------------------------


class TestMonetaryScoring:
    """Monetary scoring relative to the positive-net-revenue primary cohort."""

    def test_cohort_method_depends_on_cohort_size(self) -> None:
        small = build_monetary_cohort([Decimal("10"), Decimal("20"), Decimal("30")])
        assert small.method == "insufficient_data"  # n = 3 < 5

        medium = build_monetary_cohort(
            [Decimal(value) for value in range(1, 6)]
        )
        assert medium.method == "median_ratio"  # 5 <= n = 5 < 20

        large = build_monetary_cohort(TWENTY_CUSTOMER_REVENUES)
        assert large.method == "percentile"  # n = 20 >= 20

    def test_cohort_ignores_missing_and_non_positive_revenue(self) -> None:
        cohort = build_monetary_cohort(
            [None, Decimal("0"), Decimal("-50"), Decimal("300"), Decimal("100"), Decimal("200")]
        )
        assert cohort.values == (Decimal("100"), Decimal("200"), Decimal("300"))
        assert cohort.median == Decimal("200")

    def test_ten_customer_cohort_uses_median_ratio(self) -> None:
        cohort = build_monetary_cohort(TEN_CUSTOMER_REVENUES)
        assert cohort.method == "median_ratio"
        assert cohort.size == 10
        assert cohort.median == Decimal("550")

    def test_ten_customer_cohort_scores(self) -> None:
        # Section 4.7 vector: [100 ... 1000 step 100] -> M [1,2,2,2,3,3,3,3,4,4].
        cohort = build_monetary_cohort(TEN_CUSTOMER_REVENUES)
        for net_revenue, expected in zip(
            TEN_CUSTOMER_REVENUES, TEN_CUSTOMER_EXPECTED_SCORES, strict=True
        ):
            assert monetary_score(net_revenue, cohort) == (expected, False)

    def test_twenty_customer_cohort_uses_percentile(self) -> None:
        cohort = build_monetary_cohort(TWENTY_CUSTOMER_REVENUES)
        assert cohort.method == "percentile"
        assert cohort.size == 20

    def test_twenty_customer_cohort_scores(self) -> None:
        # Section 4.7 vector: values 1-2 -> 1, 3-6 -> 2, 7-14 -> 3,
        # 15-18 -> 4, 19-20 -> 5.
        cohort = build_monetary_cohort(TWENTY_CUSTOMER_REVENUES)
        for net_revenue, expected in zip(
            TWENTY_CUSTOMER_REVENUES, TWENTY_CUSTOMER_EXPECTED_SCORES, strict=True
        ):
            assert monetary_score(net_revenue, cohort) == (expected, False)

    def test_three_customer_cohort_scores_low_confidence(self) -> None:
        cohort = build_monetary_cohort(
            [Decimal("100"), Decimal("200"), Decimal("300")]
        )
        assert cohort.method == "insufficient_data"
        for net_revenue in (Decimal("100"), Decimal("200"), Decimal("300")):
            assert monetary_score(net_revenue, cohort) == (3, True)

    def test_missing_or_non_positive_net_revenue_has_no_monetary_score(self) -> None:
        cohort = build_monetary_cohort(TEN_CUSTOMER_REVENUES)
        assert monetary_score(None, cohort) == (None, False)
        assert monetary_score(Decimal("0"), cohort) == (None, False)
        assert monetary_score(Decimal("-100"), cohort) == (None, False)

    def test_segment_customers_scores_ten_customer_cohort(self) -> None:
        customers = [
            customer_with_net_revenue(net_revenue, order_count=2)
            for net_revenue in TEN_CUSTOMER_REVENUES
        ]
        segments = segment_customers(
            customers, as_of=AS_OF, primary_currency=PRIMARY_CURRENCY
        )
        assert [segment.rfm.monetary for segment in segments] == list(
            TEN_CUSTOMER_EXPECTED_SCORES
        )
        assert all(not segment.rfm.m_low_confidence for segment in segments)
        # high_value needs M >= 4 and net_orders >= 2 (Section 4.4), so only
        # the two customers scoring M = 4 (net 900 and 1000) carry the flag:
        assert [FLAG_HIGH_VALUE in segment.flags for segment in segments] == [
            False
        ] * 8 + [True, True]

    def test_segment_customers_scores_twenty_customer_cohort(self) -> None:
        customers = [
            customer_with_net_revenue(net_revenue)
            for net_revenue in TWENTY_CUSTOMER_REVENUES
        ]
        segments = segment_customers(
            customers, as_of=AS_OF, primary_currency=PRIMARY_CURRENCY
        )
        assert [segment.rfm.monetary for segment in segments] == list(
            TWENTY_CUSTOMER_EXPECTED_SCORES
        )
        assert all(not segment.rfm.m_low_confidence for segment in segments)

    def test_segment_customers_small_cohort_is_low_confidence_and_never_high_value(self) -> None:
        # Section 4.5: n < 5 -> M = 3 for everyone with m_low_confidence,
        # and high_value is therefore false.
        customers = [
            customer_with_net_revenue(net_revenue, order_count=2)
            for net_revenue in (Decimal("100"), Decimal("200"), Decimal("300"))
        ]
        segments = segment_customers(
            customers, as_of=AS_OF, primary_currency=PRIMARY_CURRENCY
        )
        for segment in segments:
            assert segment.rfm.monetary == 3
            assert segment.rfm.m_low_confidence is True
            assert FLAG_HIGH_VALUE not in segment.flags


# ---------------------------------------------------------------------------
# Section 4.2: currencies are never combined
# ---------------------------------------------------------------------------


class TestMultipleCurrencies:
    """Counts and dates combine across currencies; money never does."""

    def test_primary_currency_money_is_never_combined_across_currencies(self) -> None:
        inr_row = make_row(
            currency="INR",
            sales_order_count=2,
            gross_sales=Decimal("1000"),
            refunded_amount=Decimal("250"),
            net_revenue=Decimal("750"),
            first_order_at=AS_OF - timedelta(days=60),
            last_order_at=AS_OF - timedelta(days=5),
        )
        usd_row = make_row(
            currency="USD",
            sales_order_count=3,
            gross_sales=Decimal("5000"),
            refunded_amount=Decimal("1000"),
            net_revenue=Decimal("4000"),
            first_order_at=AS_OF - timedelta(days=100),
            last_order_at=AS_OF - timedelta(days=10),
        )
        segment = segment_one([inr_row, usd_row])
        assert segment.primary_currency == "INR"
        # Money is reported for the INR row only, never 6000 / 1250 / 5250:
        assert segment.gross_sales == Decimal("1000")
        assert segment.refunded_amount == Decimal("250")
        assert segment.net_revenue == Decimal("750")
        assert segment.refund_rate == Decimal("0.2500")
        # Order counts, first and last order dates DO combine (Section 4.1):
        assert segment.sales_order_count == 5
        assert segment.net_orders == 5
        assert segment.first_order_at == AS_OF - timedelta(days=100)
        assert segment.last_order_at == AS_OF - timedelta(days=5)
        assert segment.days_since_last_order == 5
        assert segment.rfm.recency == 5
        assert segment.rfm.frequency == 4

    def test_customer_without_primary_currency_row_has_no_money_or_monetary_score(self) -> None:
        usd_only = make_row(
            currency="USD",
            sales_order_count=2,
            gross_sales=Decimal("5000"),
            refunded_amount=Decimal("500"),
            net_revenue=Decimal("4500"),
            first_order_at=AS_OF - timedelta(days=10),
            last_order_at=AS_OF - timedelta(days=5),
        )
        segment = segment_one([usd_only])
        assert segment.primary_currency == "INR"
        assert segment.gross_sales is None
        assert segment.refunded_amount is None
        assert segment.net_revenue is None
        assert segment.refund_rate is None
        assert segment.rfm.monetary is None
        assert segment.rfm.m_low_confidence is False
        assert segment.rfm.score is None
        assert segment.rfm.total is None
        assert FLAG_HIGH_VALUE not in segment.flags
        # Lifecycle still comes from the combined counts:
        assert segment.lifecycle_status == LIFECYCLE_ACTIVE
        assert segment.net_orders == 2
        assert segment.rfm.recency == 5
        assert segment.rfm.frequency == 2

    def test_other_currency_revenue_never_enters_the_primary_monetary_cohort(self) -> None:
        inr_customers = [
            customer_with_net_revenue(net_revenue)
            for net_revenue in (Decimal("100"), Decimal("200"), Decimal("300"), Decimal("400"), Decimal("500"))
        ]
        usd_customer = customer_with_net_revenue(Decimal("99999"), currency="USD")
        segments = segment_customers(
            inr_customers + [usd_customer], as_of=AS_OF, primary_currency="INR"
        )
        # The cohort is the five INR values (n = 5, median 300), so M is
        # [1, 2, 3, 3, 4]. Were the USD 99999 wrongly included, the cohort
        # would be n = 6 with median 350 and the 500 customer would score 3.
        assert [segment.rfm.monetary for segment in segments[:5]] == [1, 2, 3, 3, 4]
        assert segments[5].rfm.monetary is None
        assert segments[5].rfm.m_low_confidence is False

    def test_pick_primary_currency_prefers_most_sales_orders(self) -> None:
        customers = [
            customer_with_net_revenue(Decimal("100"), currency="INR", order_count=3),
            customer_with_net_revenue(Decimal("100"), currency="USD", order_count=2),
            customer_with_net_revenue(Decimal("100"), currency="EUR", order_count=2),
        ]
        assert pick_primary_currency(customers) == "INR"

    def test_pick_primary_currency_breaks_ties_alphabetically(self) -> None:
        customers = [
            customer_with_net_revenue(Decimal("100"), currency="USD", order_count=5),
            customer_with_net_revenue(Decimal("100"), currency="INR", order_count=5),
        ]
        assert pick_primary_currency(customers) == "INR"

    def test_pick_primary_currency_ignores_currencies_without_sales_orders(self) -> None:
        cancelled_only = make_customer(
            [
                make_row(
                    currency="EUR",
                    sales_order_count=0,
                    cancelled_order_count=2,
                    gross_sales=Decimal("0"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("0"),
                )
            ]
        )
        inr_buyer = customer_with_net_revenue(Decimal("100"), order_count=2)
        assert pick_primary_currency([cancelled_only, inr_buyer]) == "INR"
        assert pick_primary_currency([cancelled_only]) is None
        assert pick_primary_currency([]) is None

    def test_segment_customers_auto_selects_primary_currency_from_order_volume(self) -> None:
        inr_buyer = customer_with_net_revenue(Decimal("300"), order_count=3)
        inr_buyer_two = customer_with_net_revenue(Decimal("200"), order_count=2)
        usd_buyer = customer_with_net_revenue(Decimal("900"), currency="USD", order_count=6)
        segments = segment_customers(
            [inr_buyer, inr_buyer_two, usd_buyer], as_of=AS_OF, primary_currency=None
        )
        # USD has 6 sales orders store-wide versus 5 in INR, so USD wins:
        assert [segment.primary_currency for segment in segments] == ["USD"] * 3
        assert segments[0].net_revenue is None  # INR-only customer, USD primary
        assert segments[2].net_revenue == Decimal("900")


# ---------------------------------------------------------------------------
# Section 4.6 gate: at-risk eligibility needs positive primary-currency revenue
# ---------------------------------------------------------------------------


class TestAtRiskEligibility:
    """At-risk eligibility uses positive net revenue in the primary currency only."""

    def test_at_risk_requires_positive_net_revenue_in_the_primary_currency(self) -> None:
        # Two identical lapsing-loyal shapes (3 orders, 51 days); only the
        # first has positive net revenue in the primary currency (INR).
        inr_buyer = make_customer(
            [
                lapsing_shape_row(
                    gross_sales=Decimal("4500"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("4500"),
                )
            ]
        )
        usd_buyer = make_customer(
            [
                lapsing_shape_row(
                    currency="USD",
                    gross_sales=Decimal("4500"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("4500"),
                )
            ]
        )
        inr_segment, usd_segment = segment_customers(
            [inr_buyer, usd_buyer], as_of=AS_OF, primary_currency="INR"
        )
        assert inr_segment.at_risk_reasons == (RISK_LAPSING_LOYAL,)
        assert inr_segment.risk_level == RISK_LEVEL_MEDIUM
        assert FLAG_AT_RISK in inr_segment.flags

        assert usd_segment.at_risk_reasons == ()
        assert usd_segment.risk_level is None
        assert FLAG_AT_RISK not in usd_segment.flags
        assert usd_segment.rfm.monetary is None

    def test_at_risk_ignores_negative_primary_currency_net_revenue(self) -> None:
        # Refunds exceed gross sales in the primary currency: the customer is
        # scored, but the positive-net-revenue gate blocks every reason.
        segment = segment_one(
            [
                lapsing_shape_row(
                    gross_sales=Decimal("900"),
                    refunded_amount=Decimal("1000"),
                    net_revenue=Decimal("-100"),
                )
            ]
        )
        assert segment.at_risk_reasons == ()
        assert segment.risk_level is None
        assert FLAG_AT_RISK not in segment.flags
        assert segment.rfm.monetary is None


# ---------------------------------------------------------------------------
# Fail-closed input validation
# ---------------------------------------------------------------------------


class TestInputValidation:
    """Invalid or inconsistent inputs are rejected, never silently coerced."""

    def test_sales_without_last_order_date_fail_closed(self) -> None:
        # A purchasing customer without last_order_at cannot be given a
        # truthful active/inactive status, so the engine raises.
        customer = make_customer(
            [
                make_row(
                    sales_order_count=3,
                    gross_sales=Decimal("3000"),
                    refunded_amount=Decimal("0"),
                    net_revenue=Decimal("3000"),
                    first_order_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
                    last_order_at=None,
                )
            ]
        )
        with pytest.raises(ValueError, match="no last_order_at"):
            segment_customers(
                [customer], as_of=AS_OF, primary_currency=PRIMARY_CURRENCY
            )

    def test_net_orders_rejects_fully_refunded_exceeding_sales(self) -> None:
        with pytest.raises(ValueError, match="cannot exceed"):
            net_orders(2, 3)

    def test_segmentation_rejects_fully_refunded_exceeding_sales(self) -> None:
        customer = make_customer(
            [
                make_row(
                    sales_order_count=2,
                    fully_refunded_order_count=3,
                    gross_sales=Decimal("3000"),
                    refunded_amount=Decimal("3000"),
                    net_revenue=Decimal("0"),
                    first_order_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
                )
            ]
        )
        with pytest.raises(ValueError, match="cannot exceed"):
            segment_customers(
                [customer], as_of=AS_OF, primary_currency=PRIMARY_CURRENCY
            )

    def test_net_orders_rejects_negative_counts(self) -> None:
        with pytest.raises(ValueError, match="non-negative"):
            net_orders(-1, 0)
        with pytest.raises(ValueError, match="non-negative"):
            net_orders(0, -1)

    def test_net_orders_valid_combinations(self) -> None:
        assert net_orders(0, 0) == 0
        assert net_orders(5, 0) == 5
        assert net_orders(5, 2) == 3
        assert net_orders(5, 5) == 0

    def test_frequency_score_requires_at_least_one_order(self) -> None:
        with pytest.raises(ValueError, match="at least 1"):
            frequency_score(0)

    def test_recency_score_rejects_negative_days(self) -> None:
        with pytest.raises(ValueError, match="not be negative"):
            recency_score(-1)

    def test_naive_as_of_is_rejected(self) -> None:
        customer = customer_with_net_revenue(Decimal("500"))
        with pytest.raises(ValueError, match="timezone-aware"):
            segment_customer(
                customer,
                as_of=datetime(2026, 11, 30),  # naive: no tzinfo
                primary_currency=PRIMARY_CURRENCY,
                cohort=build_monetary_cohort([Decimal("500")]),
            )

    def test_currency_metrics_rejects_naive_order_dates(self) -> None:
        with pytest.raises(ValueError, match="timezone-aware"):
            make_row(
                sales_order_count=1,
                gross_sales=Decimal("100"),
                refunded_amount=Decimal("0"),
                net_revenue=Decimal("100"),
                last_order_at=datetime(2026, 11, 25),  # naive: no tzinfo
            )

    def test_currency_metrics_rejects_non_decimal_money(self) -> None:
        with pytest.raises(TypeError, match="Decimal"):
            CurrencyMetrics(
                currency="INR",
                sales_order_count=1,
                gross_sales=1500.0,  # float money is forbidden
                refunded_amount=Decimal("0"),
                net_revenue=Decimal("1500"),
            )

    def test_customer_metrics_rejects_unknown_customer_type(self) -> None:
        with pytest.raises(ValueError, match="customer_type"):
            CustomerMetrics(customer_id=uuid4(), customer_type="robot")
