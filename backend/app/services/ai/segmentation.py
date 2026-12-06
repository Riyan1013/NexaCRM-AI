"""Deterministic customer segmentation and RFM-style scoring (AI Phase 1).

Pure Python: no database, no HTTP, no Gemini and **no clock**. Every
time-dependent function receives ``as_of`` (a timezone-aware datetime), so the
same inputs always give the same outputs.

Contract
--------
Input  : one :class:`CustomerMetrics` per customer, holding the customer's
         ``v_customer_metrics`` rows (one :class:`CurrencyMetrics` per currency;
         no rows means "no metrics row").
Output : one :class:`CustomerSegment` per customer: lifecycle status, flags,
         at-risk reasons and level, RFM scores, and the verified figures behind them.

Rules implemented (plan, Section 4)
-----------------------------------
* ``net_orders = sales_order_count - fully_refunded_order_count`` (summed over currencies).
* ``days_since_last_order = floor((as_of - last_order_at) / 1 day)``, never negative.
* Lifecycle: ``no_purchase`` | ``no_net_value`` | ``active`` (<= 30 days) | ``inactive`` (> 30).
* Flags (active/inactive customers only): ``new_customer``, ``returning``,
  ``high_value``, ``dormant`` (> 90 days), ``at_risk``.
* RFM: fixed bands for Recency and Frequency; Monetary is relative to a cohort of
  positive net revenue **in one primary currency**.
* At-risk is a **rule-based warning, not a prediction**.

Money is always ``Decimal``. Currencies are never added together or converted.
Guest customers are never merged here; ``customer_type`` is passed through.

Threshold values are represented by :data:`DEFAULT_RULES`; this module must be
kept aligned with the project constants module. Every function takes an optional
``rules`` argument, so tests can use custom thresholds.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID

from .constants import (
    ACTIVE_MAX_DAYS_SINCE_LAST_ORDER,
    AT_RISK_MAX_DAYS_SINCE_LAST_ORDER,
    AT_RISK_REASON_CODES,
    CADENCE_OVERDUE_INTERVAL_MULTIPLIER,
    CADENCE_OVERDUE_MIN_DAYS,
    CADENCE_OVERDUE_MIN_NET_ORDERS,
    CUSTOMER_FLAGS,
    DORMANT_DAYS_SINCE_LAST_ORDER,
    FREQUENCY_SCORE_BANDS,
    HIGH_RISK_MIN_REASONS,
    HIGH_VALUE_MIN_NET_ORDERS,
    LAPSING_LOYAL_MIN_DAYS,
    LAPSING_LOYAL_MIN_NET_ORDERS,
    LIFECYCLE_STATUSES,
    MONETARY_LOW_CONFIDENCE_SCORE,
    MONETARY_MAX_SCORE,
    MONETARY_MEDIAN_RATIO_BANDS,
    MONETARY_MIN_COHORT_SIZE,
    MONETARY_MIN_SCORE,
    MONETARY_PERCENTILE_BANDS,
    MONETARY_PERCENTILE_MIN_COHORT_SIZE,
    RECENCY_SCORE_BANDS,
    REFUND_FRICTION_MIN_CANCELLED_ORDERS,
    REFUND_FRICTION_MIN_REFUND_RATE,
    REFUND_FRICTION_MIN_REFUNDED_ORDERS,
    RETURNING_MIN_NET_ORDERS,
    RISK_LEVEL_HIGH,
    RISK_LEVEL_MEDIUM,
)

LifecycleStatus = Literal["no_purchase", "no_net_value", "active", "inactive"]
Flag = Literal["new_customer", "returning", "high_value", "dormant", "at_risk"]
AtRiskReason = Literal["lapsing_loyal", "cadence_overdue", "refund_friction"]
RiskLevel = Literal["high", "medium"]
CustomerType = Literal["registered", "guest"]
MonetaryMethod = Literal["percentile", "median_ratio", "insufficient_data"]

_ONE_DAY = timedelta(days=1)
_MICROSECOND = timedelta(microseconds=1)
_DAY_MICROSECONDS = 86_400_000_000

#: Bind the ordered tuples to readable names while keeping constants.py authoritative.
LIFECYCLE_NO_PURCHASE, LIFECYCLE_NO_NET_VALUE, LIFECYCLE_ACTIVE, LIFECYCLE_INACTIVE = LIFECYCLE_STATUSES
FLAG_NEW_CUSTOMER, FLAG_RETURNING, FLAG_HIGH_VALUE, FLAG_DORMANT, FLAG_AT_RISK = CUSTOMER_FLAGS
RISK_LAPSING_LOYAL, RISK_CADENCE_OVERDUE, RISK_REFUND_FRICTION = AT_RISK_REASON_CODES

#: Lifecycle statuses that receive RFM scores and flags.
_SCORED_STATUSES: frozenset[str] = frozenset({LIFECYCLE_ACTIVE, LIFECYCLE_INACTIVE})


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class SegmentationRules:
    """Every threshold the engine uses. Defaults are the agreed business rules."""

    inactivity_days: int = ACTIVE_MAX_DAYS_SINCE_LAST_ORDER
    #: Dormant starts after this many days; the at-risk window ends here too.
    dormant_days: int = DORMANT_DAYS_SINCE_LAST_ORDER
    at_risk_max_days: int = AT_RISK_MAX_DAYS_SINCE_LAST_ORDER

    #: (max days inclusive, score), ascending; anything above the last band scores 1.
    recency_bands: tuple[tuple[int, int], ...] = RECENCY_SCORE_BANDS
    #: (max net orders inclusive, score), ascending; anything above the last band scores 5.
    frequency_bands: tuple[tuple[int, int], ...] = FREQUENCY_SCORE_BANDS

    #: Cohorts at least this large use percentile scoring ...
    monetary_percentile_min_cohort: int = MONETARY_PERCENTILE_MIN_COHORT_SIZE
    #: ... cohorts from here up to the line above use the median ratio; smaller is "insufficient".
    monetary_ratio_min_cohort: int = MONETARY_MIN_COHORT_SIZE
    #: (minimum percentile, score), descending; below the last threshold scores 1.
    monetary_percentile_thresholds: tuple[tuple[Decimal, int], ...] = MONETARY_PERCENTILE_BANDS
    #: (minimum ratio to cohort median, score), descending; below the last scores 1.
    monetary_ratio_thresholds: tuple[tuple[Decimal, int], ...] = MONETARY_MEDIAN_RATIO_BANDS
    monetary_low_confidence_score: int = MONETARY_LOW_CONFIDENCE_SCORE

    returning_min_net_orders: int = RETURNING_MIN_NET_ORDERS
    high_value_min_monetary_score: int = MONETARY_MAX_SCORE - 1
    high_value_min_net_orders: int = HIGH_VALUE_MIN_NET_ORDERS

    lapsing_min_net_orders: int = LAPSING_LOYAL_MIN_NET_ORDERS
    cadence_min_net_orders: int = CADENCE_OVERDUE_MIN_NET_ORDERS
    cadence_overdue_multiplier: Decimal = CADENCE_OVERDUE_INTERVAL_MULTIPLIER
    cadence_min_days_since_last_order: int = CADENCE_OVERDUE_MIN_DAYS
    refund_friction_rate: Decimal = REFUND_FRICTION_MIN_REFUND_RATE
    refund_friction_min_cancelled: int = REFUND_FRICTION_MIN_CANCELLED_ORDERS
    refund_friction_min_refund_events: int = REFUND_FRICTION_MIN_REFUNDED_ORDERS
    high_risk_min_reasons: int = HIGH_RISK_MIN_REASONS

    def __post_init__(self) -> None:
        for name in ("recency_bands", "frequency_bands"):
            limits = [limit for limit, _ in getattr(self, name)]
            if limits != sorted(set(limits)):
                raise ValueError(f"{name} must be strictly ascending")
        for name in ("monetary_percentile_thresholds", "monetary_ratio_thresholds"):
            limits = [limit for limit, _ in getattr(self, name)]
            if limits != sorted(set(limits), reverse=True):
                raise ValueError(f"{name} must be strictly descending")
        if self.monetary_ratio_min_cohort > self.monetary_percentile_min_cohort:
            raise ValueError("monetary_ratio_min_cohort must not exceed monetary_percentile_min_cohort")
        if not MONETARY_MIN_SCORE <= self.monetary_low_confidence_score <= MONETARY_MAX_SCORE:
            raise ValueError("monetary_low_confidence_score is outside the approved score range")


DEFAULT_RULES = SegmentationRules()


# --------------------------------------------------------------------------- #
# Input types
# --------------------------------------------------------------------------- #


def _require_aware(value: datetime | None, name: str) -> None:
    if value is not None and (value.tzinfo is None or value.utcoffset() is None):
        raise ValueError(f"{name} must be a timezone-aware datetime")


def _require_decimal(value: object, name: str) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal (money is never float)")
    if not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")


def _require_count(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class CurrencyMetrics:
    """One ``v_customer_metrics`` row: a customer's figures in a single currency."""

    currency: str
    sales_order_count: int
    gross_sales: Decimal
    refunded_amount: Decimal
    net_revenue: Decimal
    fully_refunded_order_count: int = 0
    partially_refunded_order_count: int = 0
    cancelled_order_count: int = 0
    first_order_at: datetime | None = None
    last_order_at: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.currency, str) or not self.currency:
            raise ValueError("currency must be a non-empty string")
        for name in ("gross_sales", "refunded_amount", "net_revenue"):
            _require_decimal(getattr(self, name), name)
        for name in (
            "sales_order_count",
            "fully_refunded_order_count",
            "partially_refunded_order_count",
            "cancelled_order_count",
        ):
            _require_count(getattr(self, name), name)
        _require_aware(self.first_order_at, "first_order_at")
        _require_aware(self.last_order_at, "last_order_at")


@dataclass(frozen=True, slots=True)
class CustomerMetrics:
    """All metrics rows of one customer. Empty ``rows`` means "no metrics row"."""

    customer_id: UUID
    customer_type: CustomerType | None = None
    rows: tuple[CurrencyMetrics, ...] = ()

    def __post_init__(self) -> None:
        if self.customer_type not in (None, "registered", "guest"):
            raise ValueError("customer_type must be 'registered', 'guest' or None")
        object.__setattr__(self, "rows", tuple(self.rows))


# --------------------------------------------------------------------------- #
# Output types
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class RfmScore:
    """RFM scores, 1 (worst) to 5 (best). ``None`` means "not available"."""

    recency: int | None = None
    frequency: int | None = None
    monetary: int | None = None
    #: True when ``monetary`` is the flat low-confidence score (cohort too small).
    m_low_confidence: bool = False

    @property
    def score(self) -> str | None:
        """``"R{r}F{f}M{m}"``; ``None`` unless all three components exist."""
        if self.recency is None or self.frequency is None or self.monetary is None:
            return None
        return f"R{self.recency}F{self.frequency}M{self.monetary}"

    @property
    def total(self) -> int | None:
        """``r + f + m``; ``None`` when ``M`` (or R/F) is unavailable."""
        if self.recency is None or self.frequency is None or self.monetary is None:
            return None
        return self.recency + self.frequency + self.monetary


@dataclass(frozen=True, slots=True)
class MonetaryCohort:
    """Sorted positive net revenues in the primary currency, and how to score them."""

    values: tuple[Decimal, ...]
    method: MonetaryMethod

    @property
    def size(self) -> int:
        return len(self.values)

    @property
    def median(self) -> Decimal | None:
        n = len(self.values)
        if n == 0:
            return None
        middle = n // 2
        if n % 2:
            return self.values[middle]
        return (self.values[middle - 1] + self.values[middle]) / 2


@dataclass(frozen=True, slots=True)
class CustomerSegment:
    """Deterministic segmentation of one customer. Contains no personal data."""

    customer_id: UUID
    customer_type: CustomerType | None
    as_of: datetime
    lifecycle_status: LifecycleStatus
    flags: tuple[Flag, ...]
    at_risk_reasons: tuple[AtRiskReason, ...]
    risk_level: RiskLevel | None
    rfm: RfmScore
    #: Currency used for monetary figures and scoring (``None`` if there is none).
    primary_currency: str | None
    net_orders: int
    sales_order_count: int
    days_since_last_order: int | None
    first_order_at: datetime | None
    last_order_at: datetime | None
    #: Informational (2 decimals); never used in a decision.
    avg_days_between_orders: Decimal | None
    #: Primary-currency money; ``None`` when the customer has no row in that currency.
    gross_sales: Decimal | None
    refunded_amount: Decimal | None
    net_revenue: Decimal | None
    #: ``refunded_amount / gross_sales`` (4 decimals, informational), ``None`` if gross is 0.
    refund_rate: Decimal | None
    cancelled_order_count: int
    fully_refunded_order_count: int
    partially_refunded_order_count: int
    #: Data problems that changed the outcome, e.g. ``"missing_last_order_at"``.
    data_warnings: tuple[str, ...]


# --------------------------------------------------------------------------- #
# Small independent functions
# --------------------------------------------------------------------------- #


def days_since_last_order(last_order_at: datetime | None, as_of: datetime) -> int | None:
    """Whole days from ``last_order_at`` to ``as_of`` (floor); never negative.

    ``None`` when ``last_order_at`` is missing. A timestamp after ``as_of`` gives 0.
    """
    _require_aware(as_of, "as_of")
    if last_order_at is None:
        return None
    _require_aware(last_order_at, "last_order_at")
    return max(0, (as_of - last_order_at) // _ONE_DAY)


def net_orders(sales_order_count: int, fully_refunded_order_count: int) -> int:
    """Sales orders that kept value: sales minus fully refunded orders.

    Negative results indicate inconsistent source metrics and are rejected rather
    than silently hidden.
    """
    _require_count(sales_order_count, "sales_order_count")
    _require_count(fully_refunded_order_count, "fully_refunded_order_count")
    result = sales_order_count - fully_refunded_order_count
    if result < 0:
        raise ValueError(
            "fully_refunded_order_count cannot exceed sales_order_count "
            f"({fully_refunded_order_count} > {sales_order_count})"
        )
    return result


def recency_score(days: int, rules: SegmentationRules = DEFAULT_RULES) -> int:
    """Recency score 1-5 from whole days since the last order."""
    if days < 0:
        raise ValueError("days must not be negative")
    for max_days, score in rules.recency_bands:
        if days <= max_days:
            return score
    return 1


def frequency_score(order_count: int, rules: SegmentationRules = DEFAULT_RULES) -> int:
    """Frequency score 1-5 from net orders (must be at least 1)."""
    if order_count < 1:
        raise ValueError("order_count must be at least 1")
    for max_orders, score in rules.frequency_bands:
        if order_count <= max_orders:
            return score
    return 5


def build_monetary_cohort(
    net_revenues: Iterable[Decimal | None],
    rules: SegmentationRules = DEFAULT_RULES,
) -> MonetaryCohort:
    """Build the monetary cohort. ``None`` and non-positive values are ignored."""
    values: list[Decimal] = []
    for value in net_revenues:
        if value is None:
            continue
        _require_decimal(value, "net_revenue")
        if value > 0:
            values.append(value)
    values.sort()

    size = len(values)
    method: MonetaryMethod
    if size >= rules.monetary_percentile_min_cohort:
        method = "percentile"
    elif size >= rules.monetary_ratio_min_cohort:
        method = "median_ratio"
    else:
        method = "insufficient_data"
    return MonetaryCohort(values=tuple(values), method=method)


def monetary_score(
    net_revenue: Decimal | None,
    cohort: MonetaryCohort,
    rules: SegmentationRules = DEFAULT_RULES,
) -> tuple[int | None, bool]:
    """Return ``(M score, low_confidence)`` for a customer's primary-currency net revenue.

    * Missing or non-positive revenue -> ``(None, False)``.
    * Cohort too small -> ``(3, True)`` for everyone.
    * Medium cohort -> ratio to the cohort median. Large cohort -> percentile rank
      ``(count below + 0.5 * count equal) / n``.

    All comparisons are exact (no division, no floats).
    """
    if net_revenue is None:
        return None, False
    _require_decimal(net_revenue, "net_revenue")
    if net_revenue <= 0:
        return None, False

    if cohort.method == "insufficient_data":
        return rules.monetary_low_confidence_score, True

    if cohort.method == "median_ratio":
        median = cohort.median
        if median is None:  # unreachable for this method, kept for type safety
            return rules.monetary_low_confidence_score, True
        for minimum_ratio, score in rules.monetary_ratio_thresholds:
            if net_revenue >= minimum_ratio * median:
                return score, False
        return 1, False

    below = bisect_left(cohort.values, net_revenue)
    equal = bisect_right(cohort.values, net_revenue) - below
    # percentile >= t  <=>  (2*below + equal) >= t * 2n   (exact, no division)
    scaled = Decimal(2 * below + equal)
    full_scale = 2 * cohort.size
    for minimum_percentile, score in rules.monetary_percentile_thresholds:
        if scaled >= minimum_percentile * full_scale:
            return score, False
    return 1, False


def at_risk_reasons(
    *,
    net_orders: int,
    sales_order_count: int,
    days_since_last_order: int,
    first_order_at: datetime | None,
    last_order_at: datetime | None,
    has_positive_net_revenue: bool,
    gross_sales: Decimal | None,
    refunded_amount: Decimal | None,
    cancelled_order_count: int,
    fully_refunded_order_count: int,
    partially_refunded_order_count: int,
    rules: SegmentationRules = DEFAULT_RULES,
) -> tuple[AtRiskReason, ...]:
    """Rule-based at-risk reasons (a warning, not a prediction), in fixed order.

    Eligible only with ``net_orders >= 1``, positive net revenue and
    ``days_since_last_order <= dormant_days``; otherwise returns ``()``.
    ``gross_sales``/``refunded_amount`` are primary-currency figures (or ``None``).
    """
    if net_orders < 1 or not has_positive_net_revenue:
        return ()
    if days_since_last_order > rules.at_risk_max_days:
        return ()

    reasons: list[AtRiskReason] = []

    if (
        net_orders >= rules.lapsing_min_net_orders
        and LAPSING_LOYAL_MIN_DAYS <= days_since_last_order <= rules.at_risk_max_days
    ):
        reasons.append(RISK_LAPSING_LOYAL)

    if _cadence_overdue(
        net_orders=net_orders,
        sales_order_count=sales_order_count,
        days_since_last_order=days_since_last_order,
        first_order_at=first_order_at,
        last_order_at=last_order_at,
        rules=rules,
    ):
        reasons.append(RISK_CADENCE_OVERDUE)

    high_refund_share = (
        gross_sales is not None
        and refunded_amount is not None
        and gross_sales > 0
        and refunded_amount >= rules.refund_friction_rate * gross_sales
    )
    if (
        high_refund_share
        or cancelled_order_count >= rules.refund_friction_min_cancelled
        or fully_refunded_order_count + partially_refunded_order_count
        >= rules.refund_friction_min_refund_events
    ):
        reasons.append(RISK_REFUND_FRICTION)

    return tuple(reasons)


def _cadence_overdue(
    *,
    net_orders: int,
    sales_order_count: int,
    days_since_last_order: int,
    first_order_at: datetime | None,
    last_order_at: datetime | None,
    rules: SegmentationRules,
) -> bool:
    """``days >= multiplier * average interval``, evaluated exactly (no division).

    ``average interval = span / (sales_order_count - 1)``; the inequality is
    cross-multiplied in integer microseconds so boundary cases are exact.
    """
    if net_orders < rules.cadence_min_net_orders or sales_order_count < 2:
        return False
    if first_order_at is None or last_order_at is None:
        return False
    span = last_order_at - first_order_at
    if span <= timedelta(0):
        return False
    if days_since_last_order < rules.cadence_min_days_since_last_order:
        return False
    intervals = sales_order_count - 1
    span_microseconds = span // _MICROSECOND
    return Decimal(days_since_last_order * _DAY_MICROSECONDS * intervals) >= (
        rules.cadence_overdue_multiplier * span_microseconds
    )


def risk_level(
    reasons: Sequence[AtRiskReason],
    *,
    high_value: bool,
    rules: SegmentationRules = DEFAULT_RULES,
) -> RiskLevel | None:
    """``None`` without reasons; ``high`` for 2+ reasons or high value with one; else ``medium``."""
    if not reasons:
        return None
    if len(reasons) >= rules.high_risk_min_reasons or high_value:
        return RISK_LEVEL_HIGH
    return RISK_LEVEL_MEDIUM


def pick_primary_currency(customers: Iterable[CustomerMetrics]) -> str | None:
    """Currency with the most sales orders store-wide (ties: alphabetically first).

    Use only when no primary currency is configured. ``None`` if nothing was sold.
    """
    totals: dict[str, int] = {}
    for customer in customers:
        for row in customer.rows:
            totals[row.currency] = totals.get(row.currency, 0) + row.sales_order_count
    totals = {currency: count for currency, count in totals.items() if count > 0}
    if not totals:
        return None
    return min(totals, key=lambda currency: (-totals[currency], currency))


# --------------------------------------------------------------------------- #
# Per-customer assembly
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class _Prepared:
    """Aggregates and lifecycle for one customer (before scoring)."""

    customer: CustomerMetrics
    as_of: datetime
    primary_currency: str | None
    lifecycle: LifecycleStatus
    warnings: tuple[str, ...]
    sales_order_count: int
    fully_refunded: int
    partially_refunded: int
    cancelled: int
    net_orders: int
    first_order_at: datetime | None
    last_order_at: datetime | None
    days: int | None
    has_positive_net_revenue: bool
    primary_gross: Decimal | None
    primary_refunded: Decimal | None
    primary_net: Decimal | None


def _prepare(
    customer: CustomerMetrics,
    as_of: datetime,
    primary_currency: str | None,
    rules: SegmentationRules,
) -> _Prepared:
    rows = customer.rows
    sales = sum(row.sales_order_count for row in rows)
    fully = sum(row.fully_refunded_order_count for row in rows)
    partially = sum(row.partially_refunded_order_count for row in rows)
    cancelled = sum(row.cancelled_order_count for row in rows)
    firsts = [row.first_order_at for row in rows if row.first_order_at is not None]
    lasts = [row.last_order_at for row in rows if row.last_order_at is not None]
    first_order_at = min(firsts) if firsts else None
    last_order_at = max(lasts) if lasts else None

    primary_rows = [row for row in rows if primary_currency is not None and row.currency == primary_currency]
    primary_gross = sum((row.gross_sales for row in primary_rows), Decimal(0)) if primary_rows else None
    primary_refunded = sum((row.refunded_amount for row in primary_rows), Decimal(0)) if primary_rows else None
    primary_net = sum((row.net_revenue for row in primary_rows), Decimal(0)) if primary_rows else None

    net = net_orders(sales, fully)
    days = days_since_last_order(last_order_at, as_of)
    warnings: list[str] = []

    lifecycle: LifecycleStatus
    if not rows or sales == 0:
        lifecycle = LIFECYCLE_NO_PURCHASE
    elif net == 0:
        lifecycle = LIFECYCLE_NO_NET_VALUE
    elif days is None:
        # The four-state lifecycle has no truthful value when a purchasing
        # customer has no last-order timestamp. Fail closed instead of
        # misclassifying the customer as no_purchase or inventing a date.
        raise ValueError(
            f"Customer {customer.customer_id} has sales orders but no last_order_at; "
            "cannot determine active/inactive lifecycle status"
        )
    else:
        lifecycle = LIFECYCLE_ACTIVE if days <= rules.inactivity_days else LIFECYCLE_INACTIVE

    if lifecycle in _SCORED_STATUSES and sales >= 2 and first_order_at is None:
        warnings.append("missing_first_order_at")

    return _Prepared(
        customer=customer,
        as_of=as_of,
        primary_currency=primary_currency,
        lifecycle=lifecycle,
        warnings=tuple(warnings),
        sales_order_count=sales,
        fully_refunded=fully,
        partially_refunded=partially,
        cancelled=cancelled,
        net_orders=net,
        first_order_at=first_order_at,
        last_order_at=last_order_at,
        days=days,
        has_positive_net_revenue=(primary_net is not None and primary_net > 0),
        primary_gross=primary_gross,
        primary_refunded=primary_refunded,
        primary_net=primary_net,
    )


def _in_monetary_cohort(prepared: _Prepared) -> bool:
    return (
        prepared.lifecycle in _SCORED_STATUSES
        and prepared.primary_net is not None
        and prepared.primary_net > 0
    )


def _average_interval_days(prepared: _Prepared) -> Decimal | None:
    first, last = prepared.first_order_at, prepared.last_order_at
    if first is None or last is None or prepared.sales_order_count < 2:
        return None
    span = last - first
    if span <= timedelta(0):
        return None
    days = Decimal(span // _MICROSECOND) / Decimal(_DAY_MICROSECONDS)
    return (days / (prepared.sales_order_count - 1)).quantize(Decimal("0.01"))


def _refund_rate(prepared: _Prepared) -> Decimal | None:
    gross, refunded = prepared.primary_gross, prepared.primary_refunded
    if gross is None or refunded is None or gross <= 0:
        return None
    return (refunded / gross).quantize(Decimal("0.0001"))


def _build_segment(
    prepared: _Prepared,
    cohort: MonetaryCohort,
    rules: SegmentationRules,
) -> CustomerSegment:
    rfm = RfmScore()
    flags: list[Flag] = []
    reasons: tuple[AtRiskReason, ...] = ()
    level: RiskLevel | None = None

    if prepared.lifecycle in _SCORED_STATUSES and prepared.days is not None:
        days = prepared.days
        monetary, low_confidence = monetary_score(prepared.primary_net, cohort, rules)
        rfm = RfmScore(
            recency=recency_score(days, rules),
            frequency=frequency_score(prepared.net_orders, rules),
            monetary=monetary,
            m_low_confidence=low_confidence,
        )

        high_value = (
            monetary is not None
            and monetary >= rules.high_value_min_monetary_score
            and prepared.net_orders >= rules.high_value_min_net_orders
        )
        reasons = at_risk_reasons(
            net_orders=prepared.net_orders,
            sales_order_count=prepared.sales_order_count,
            days_since_last_order=days,
            first_order_at=prepared.first_order_at,
            last_order_at=prepared.last_order_at,
            has_positive_net_revenue=prepared.has_positive_net_revenue,
            gross_sales=prepared.primary_gross,
            refunded_amount=prepared.primary_refunded,
            cancelled_order_count=prepared.cancelled,
            fully_refunded_order_count=prepared.fully_refunded,
            partially_refunded_order_count=prepared.partially_refunded,
            rules=rules,
        )
        level = risk_level(reasons, high_value=high_value, rules=rules)

        if prepared.net_orders == 1 and days <= rules.inactivity_days:
            flags.append(FLAG_NEW_CUSTOMER)
        if prepared.net_orders >= rules.returning_min_net_orders:
            flags.append(FLAG_RETURNING)
        if high_value:
            flags.append(FLAG_HIGH_VALUE)
        if days > rules.dormant_days:
            flags.append(FLAG_DORMANT)
        if reasons:
            flags.append(FLAG_AT_RISK)

    return CustomerSegment(
        customer_id=prepared.customer.customer_id,
        customer_type=prepared.customer.customer_type,
        as_of=prepared.as_of,
        lifecycle_status=prepared.lifecycle,
        flags=tuple(flags),
        at_risk_reasons=reasons,
        risk_level=level,
        rfm=rfm,
        primary_currency=prepared.primary_currency,
        net_orders=prepared.net_orders,
        sales_order_count=prepared.sales_order_count,
        days_since_last_order=prepared.days,
        first_order_at=prepared.first_order_at,
        last_order_at=prepared.last_order_at,
        avg_days_between_orders=_average_interval_days(prepared),
        gross_sales=prepared.primary_gross,
        refunded_amount=prepared.primary_refunded,
        net_revenue=prepared.primary_net,
        refund_rate=_refund_rate(prepared),
        cancelled_order_count=prepared.cancelled,
        fully_refunded_order_count=prepared.fully_refunded,
        partially_refunded_order_count=prepared.partially_refunded,
        data_warnings=prepared.warnings,
    )


# --------------------------------------------------------------------------- #
# Public entry points
# --------------------------------------------------------------------------- #


def segment_customer(
    customer: CustomerMetrics,
    *,
    as_of: datetime,
    primary_currency: str | None,
    cohort: MonetaryCohort,
    rules: SegmentationRules = DEFAULT_RULES,
) -> CustomerSegment:
    """Segment one customer against an already-built monetary cohort."""
    _require_aware(as_of, "as_of")
    return _build_segment(_prepare(customer, as_of, primary_currency, rules), cohort, rules)


def segment_customers(
    customers: Sequence[CustomerMetrics],
    *,
    as_of: datetime,
    primary_currency: str | None = None,
    rules: SegmentationRules = DEFAULT_RULES,
) -> list[CustomerSegment]:
    """Segment every customer; the result keeps the input order.

    ``primary_currency`` is the configured one; when ``None`` it is chosen with
    :func:`pick_primary_currency`. The monetary cohort is built from all active or
    inactive customers with positive net revenue in that currency.
    """
    _require_aware(as_of, "as_of")
    primary = primary_currency if primary_currency is not None else pick_primary_currency(customers)
    prepared = [_prepare(customer, as_of, primary, rules) for customer in customers]
    cohort = build_monetary_cohort(
        (item.primary_net for item in prepared if _in_monetary_cohort(item)),
        rules,
    )
    return [_build_segment(item, cohort, rules) for item in prepared]
