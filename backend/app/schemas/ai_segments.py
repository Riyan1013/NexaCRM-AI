"""Response schemas for the AI customer segment endpoints (Phase 1).

These models define the approved response contract (implementation plan,
Section 8.2) of the Phase 1 customer intelligence endpoints:

* ``GET /api/v1/ai/segments/customers`` - :class:`CustomerSegmentOut` items
  wrapped in the shared pagination envelope (:class:`CustomerSegmentPage`).
* ``GET /api/v1/ai/customers/{id}/profile`` - :class:`CustomerProfileOut`.

The endpoints themselves are a later task. This module contains response
models only: no database access, no ORM mappings, no business calculations
and no segmentation logic - every value is produced by the pure engine in
:mod:`app.services.ai.segmentation` through the service layer.

Conventions
-----------
* Enumerated values come verbatim from :mod:`app.services.ai.constants`
  (the single source of truth): the ``Literal`` types below unpack its
  tuples, so this module defines no second value set.
  ``customer_type`` reuses the engine's ``CustomerType`` literal, which
  mirrors the ``ck_customers_type`` database constraint.
* Money is ``Decimal``, never ``float``. Validation rejects non-finite
  values (``NaN`` / ``Infinity``) by default, and non-negativity mirrors
  the database guarantees behind the view columns
  (``ck_orders_total_non_negative``, ``ck_orders_refund_non_negative`` and
  ``ck_orders_refund_not_above_total``; the view only sums those columns).
* Decimal JSON serialization keeps the project default shared with
  :mod:`app.schemas.analytics` (amounts render as JSON strings, for
  example ``"4500.0000"``); no custom serializers are introduced.
* RFM score bounds come from the constants module; the bounds of ``total``
  are the sums of the component score bounds. ``m`` - and therefore
  ``score`` and ``total`` - is nullable when the monetary score is
  unavailable.
* Counts are non-negative, matching the engine's output guarantees.
* Responses carry no email addresses and no phone numbers.
  ``first_name``, ``last_name``, ``country`` and ``email_opt_out`` (a
  boolean consent flag, not an address) are the only profile fields in
  the approved contract.

Known contract mismatch (reported, not worked around)
-----------------------------------------------------
The approved item shape includes ``first_name``, ``last_name``,
``country`` and ``email_opt_out``, but
``AIMetricsRepository.load_customer_metric_rows`` selects only
``customers.customer_type`` besides the view columns, and the engine's
``CustomerSegment`` carries no profile columns. These fields are kept as
required, nullable contract fields: the API layer must explicitly pass
``null`` for them until the repository is extended (the delivery report
recommends the smallest follow-up change). No values are fabricated here
and the contract fields are not removed.

The segment summary model (:class:`SegmentSummaryOut`) completes the
Phase 1 contract of ``GET /api/v1/ai/segments/summary``: counts per
lifecycle status, customer flag and risk level, the thresholds from
``constants.py``, the monetary-cohort statistics, the guest-link candidate
count (a data-quality hint for human review only - candidates are never
used to merge customers), the latest customer and order sync run
regardless of status, and the calculation instant. Every count is derived
from the segmentation engine's own outputs and every threshold is read
directly from ``constants.py``; this module defines no business rule of
its own. Freshness fields are nullable so a source with no records is
represented honestly instead of being papered over with invented
timestamps, and the closed-set ``warnings`` list flags
``data_may_be_incomplete`` when either latest sync run is running,
partial, failed or abandoned (the router derives it from the statuses;
no other warning value is representable).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.schemas.pagination import Page
from app.services.ai.constants import (
    ACTIVE_MAX_DAYS_SINCE_LAST_ORDER,
    AT_RISK_MAX_DAYS_SINCE_LAST_ORDER,
    AT_RISK_REASON_CODES,
    CADENCE_OVERDUE_INTERVAL_MULTIPLIER,
    CADENCE_OVERDUE_MIN_DAYS,
    CADENCE_OVERDUE_MIN_NET_ORDERS,
    CUSTOMER_FLAGS,
    DORMANT_DAYS_SINCE_LAST_ORDER,
    FLAG_AT_RISK,
    FLAG_DORMANT,
    FLAG_HIGH_VALUE,
    FLAG_NEW_CUSTOMER,
    FLAG_RETURNING,
    FREQUENCY_MAX_SCORE,
    FREQUENCY_MIN_SCORE,
    FREQUENCY_SCORE_BANDS,
    HIGH_RISK_MIN_REASONS,
    HIGH_VALUE_MIN_NET_ORDERS,
    LAPSING_LOYAL_MIN_DAYS,
    LAPSING_LOYAL_MIN_NET_ORDERS,
    LIFECYCLE_ACTIVE,
    LIFECYCLE_INACTIVE,
    LIFECYCLE_NO_NET_VALUE,
    LIFECYCLE_NO_PURCHASE,
    LIFECYCLE_STATUSES,
    MONETARY_LOW_CONFIDENCE_SCORE,
    MONETARY_MAX_SCORE,
    MONETARY_MEDIAN_RATIO_BANDS,
    MONETARY_MIN_COHORT_SIZE,
    MONETARY_MIN_SCORE,
    MONETARY_PERCENTILE_BANDS,
    MONETARY_PERCENTILE_MIN_COHORT_SIZE,
    NEW_CUSTOMER_MAX_NET_ORDERS,
    RECENCY_MAX_SCORE,
    RECENCY_MIN_SCORE,
    RECENCY_SCORE_BANDS,
    REFUND_FRICTION_MIN_CANCELLED_ORDERS,
    REFUND_FRICTION_MIN_REFUND_RATE,
    REFUND_FRICTION_MIN_REFUNDED_ORDERS,
    RETURNING_MIN_NET_ORDERS,
    RISK_LEVELS,
)
from app.services.ai.segmentation import CustomerType, MonetaryMethod

# Enumerated response values, unpacked from the constants module: adding or
# removing a constant automatically updates this response contract, and no
# second value set is ever defined here.
SegmentLifecycleStatus = Literal[*LIFECYCLE_STATUSES]
SegmentCustomerFlag = Literal[*CUSTOMER_FLAGS]
SegmentAtRiskReason = Literal[*AT_RISK_REASON_CODES]
SegmentRiskLevel = Literal[*RISK_LEVELS]

# Bounds of ``rfm.total``: the sum of the three component score bounds.
_RFM_TOTAL_MIN = RECENCY_MIN_SCORE + FREQUENCY_MIN_SCORE + MONETARY_MIN_SCORE
_RFM_TOTAL_MAX = RECENCY_MAX_SCORE + FREQUENCY_MAX_SCORE + MONETARY_MAX_SCORE


class RfmScoreOut(BaseModel):
    """RFM scores of one customer, 1 (worst) to 5 (best)."""

    model_config = ConfigDict(from_attributes=True)

    r: int | None = Field(
        ge=RECENCY_MIN_SCORE,
        le=RECENCY_MAX_SCORE,
        description="Recency score; null when the customer is not scored.",
    )
    f: int | None = Field(
        ge=FREQUENCY_MIN_SCORE,
        le=FREQUENCY_MAX_SCORE,
        description="Frequency score; null when the customer is not scored.",
    )
    m: int | None = Field(
        ge=MONETARY_MIN_SCORE,
        le=MONETARY_MAX_SCORE,
        description=(
            "Monetary score; null when the customer has no positive net "
            "revenue in the primary currency."
        ),
    )
    score: str | None = Field(
        description='"R{r}F{f}M{m}"; null unless all three components exist.',
    )
    total: int | None = Field(
        ge=_RFM_TOTAL_MIN,
        le=_RFM_TOTAL_MAX,
        description="r + f + m; null when any component is null.",
    )
    m_low_confidence: bool = Field(
        description=(
            "True when the monetary score is the flat low-confidence score "
            "because the monetary cohort is smaller than the minimum size."
        ),
    )

    @model_validator(mode="after")
    def _check_component_consistency(self) -> "RfmScoreOut":
        """Enforce the engine's RFM composition contract.

        ``score`` and ``total`` are derived from the component scores
        (``RfmScore.score`` / ``RfmScore.total`` in the engine), so they
        exist exactly when all three components exist. A derived value
        on an unscored customer, a monetary score without its recency
        and frequency components, or a mismatch between the components
        and the derived values is a contract violation, never silently
        accepted.
        """
        if self.m is None:
            if self.score is not None:
                raise ValueError("score must be null when m is null")
            if self.total is not None:
                raise ValueError("total must be null when m is null")
            return self
        if self.r is None or self.f is None:
            raise ValueError("r and f are required when m exists")
        expected_score = f"R{self.r}F{self.f}M{self.m}"
        if self.score != expected_score:
            raise ValueError(f"score must equal {expected_score!r}")
        if self.total != self.r + self.f + self.m:
            raise ValueError("total must equal r + f + m")
        return self


class SegmentMetricsOut(BaseModel):
    """Verified figures behind one customer's segment (plan Section 8.2)."""

    model_config = ConfigDict(from_attributes=True)

    currency: str | None = Field(
        description=(
            "Currency of the monetary figures and monetary scoring; null "
            "when no primary currency was resolved."
        ),
    )
    net_orders: int = Field(
        ge=0,
        description=(
            "Sales orders minus fully refunded orders, summed across "
            "currencies."
        ),
    )
    gross_sales: Decimal | None = Field(
        ge=0,
        description=(
            "Gross sales in the primary currency; null when the customer "
            "has no metrics row in that currency."
        ),
    )
    refunded_amount: Decimal | None = Field(
        ge=0,
        description=(
            "Refunded amount in the primary currency; null when the "
            "customer has no metrics row in that currency."
        ),
    )
    net_revenue: Decimal | None = Field(
        ge=0,
        description=(
            "Net revenue in the primary currency; null when the customer "
            "has no metrics row in that currency."
        ),
    )
    days_since_last_order: int | None = Field(
        ge=0,
        description=(
            "Whole days from the last order to the calculation instant; "
            "null before any sales."
        ),
    )
    avg_days_between_orders: Decimal | None = Field(
        ge=0,
        description=(
            "Average interval between orders, two decimals; null with "
            "fewer than two orders or no positive span."
        ),
    )


class CustomerSegmentOut(BaseModel):
    """One customer segment list item (plan Section 8.2)."""

    model_config = ConfigDict(from_attributes=True)

    customer_id: UUID = Field(
        description="Internal identifier of the canonical customer.",
    )
    customer_type: CustomerType | None = Field(
        description=(
            "Registered or guest profile; null when the customer has no "
            "metrics rows."
        ),
    )
    first_name: str | None = Field(
        description=(
            "Customer first name; null until the repository supplies the "
            "profile columns (see the module docstring)."
        ),
    )
    last_name: str | None = Field(
        description=(
            "Customer last name; null until the repository supplies the "
            "profile columns (see the module docstring)."
        ),
    )
    country: str | None = Field(
        description=(
            "Customer country; null until the repository supplies the "
            "profile columns (see the module docstring)."
        ),
    )
    email_opt_out: bool | None = Field(
        description=(
            "Whether the customer opted out of email communication; null "
            "until the repository supplies the profile columns (a consent "
            "flag, never an email address)."
        ),
    )
    lifecycle_status: SegmentLifecycleStatus = Field(
        description="Mutually exclusive lifecycle status of the customer.",
    )
    flags: list[SegmentCustomerFlag] = Field(
        description=(
            "Customer flags; empty for customers without net value."
        ),
    )
    at_risk_reasons: list[SegmentAtRiskReason] = Field(
        description=(
            "Rule-based at-risk warning reasons (a warning, not a "
            "prediction); empty when the customer is not at risk."
        ),
    )
    risk_level: SegmentRiskLevel | None = Field(
        description="At-risk level; null when the customer is not at risk.",
    )
    rfm: RfmScoreOut = Field(
        description="RFM scores; components are null when unscored.",
    )
    metrics: SegmentMetricsOut = Field(
        description="Verified primary-currency figures behind the segment.",
    )


class CustomerProfileMetricsOut(SegmentMetricsOut):
    """Extended metrics of the single-customer profile response."""

    sales_order_count: int = Field(
        ge=0,
        description="Sales orders across all currencies.",
    )
    first_order_at: datetime | None = Field(
        description=(
            "Earliest order time across currencies; null before any sales."
        ),
    )
    last_order_at: datetime | None = Field(
        description=(
            "Most recent order time across currencies; null before any "
            "sales."
        ),
    )
    refund_rate: Decimal | None = Field(
        ge=0,
        description=(
            "refunded_amount / gross_sales in the primary currency, four "
            "decimals; null when gross sales are zero."
        ),
    )
    cancelled_order_count: int = Field(
        ge=0,
        description="Cancelled orders across all currencies.",
    )
    fully_refunded_order_count: int = Field(
        ge=0,
        description="Fully refunded orders across all currencies.",
    )
    partially_refunded_order_count: int = Field(
        ge=0,
        description="Partially refunded orders across all currencies.",
    )


class CustomerProfileOut(CustomerSegmentOut):
    """Deterministic profile of one customer endpoint response."""

    as_of: datetime = Field(
        description="Timezone-aware calculation instant of this profile.",
    )
    metrics: CustomerProfileMetricsOut = Field(
        description=(
            "Verified figures, including the cross-currency order counts "
            "and activity dates."
        ),
    )
    data_warnings: list[str] = Field(
        description=(
            "Data problems that changed the outcome, for example "
            '"missing_first_order_at".'
        ),
    )

    @field_validator("as_of")
    @classmethod
    def _as_of_must_be_timezone_aware(cls, value: datetime) -> datetime:
        """Reject timezone-naive instants.

        ``as_of`` is the UTC calculation instant of the profile; a naive
        datetime would serialize without an offset and make the instant
        ambiguous, so it is rejected instead of silently assumed to be
        UTC.
        """
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise ValueError("as_of must be a timezone-aware datetime")
        return value


#: Paginated segment list response: the shared ``Page`` envelope (items,
#: page, page_size, total_records, total_pages) around segment items.
CustomerSegmentPage = Page[CustomerSegmentOut]


# --------------------------------------------------------------------------- #
# Segment summary response (GET /ai/segments/summary)
# --------------------------------------------------------------------------- #


class RecencyBandOut(BaseModel):
    """One recency scoring band: scores 1-5 from whole days since the order."""

    max_days: int = Field(
        ge=0,
        description=(
            "Inclusive upper bound on days since the last order for this "
            "score; more days than the last band scores 1."
        ),
    )
    score: int = Field(
        ge=RECENCY_MIN_SCORE,
        le=RECENCY_MAX_SCORE,
        description="Recency score awarded inside this band (1 worst, 5 best).",
    )


class FrequencyBandOut(BaseModel):
    """One frequency scoring band: scores 1-5 from net orders."""

    max_net_orders: int = Field(
        ge=1,
        description=(
            "Inclusive upper bound on net orders for this score; more "
            "orders than the last band scores 5."
        ),
    )
    score: int = Field(
        ge=FREQUENCY_MIN_SCORE,
        le=FREQUENCY_MAX_SCORE,
        description="Frequency score awarded inside this band (1 worst, 5 best).",
    )


class MonetaryRatioBandOut(BaseModel):
    """One monetary band for medium cohorts: ratio to the cohort median."""

    min_ratio: Decimal = Field(
        gt=0,
        description=(
            "Minimum net-revenue ratio to the cohort median for this score; "
            "values below the last band score 1."
        ),
    )
    score: int = Field(
        ge=MONETARY_MIN_SCORE,
        le=MONETARY_MAX_SCORE,
        description="Monetary score awarded above this ratio (1 worst, 5 best).",
    )


class MonetaryPercentileBandOut(BaseModel):
    """One monetary band for large cohorts: percentile rank in the cohort."""

    min_percentile: Decimal = Field(
        ge=0,
        le=1,
        description=(
            "Minimum percentile rank for this score; ranks below the last "
            "band score 1."
        ),
    )
    score: int = Field(
        ge=MONETARY_MIN_SCORE,
        le=MONETARY_MAX_SCORE,
        description="Monetary score awarded above this percentile (1 worst, 5 best).",
    )


class SegmentThresholdsOut(BaseModel):
    """Every threshold ``constants.py`` defines for the segmentation rules.

    Field names and values map one-to-one onto the threshold constants of
    :mod:`app.services.ai.constants` (the single source of truth): the
    vocabularies (statuses, flags, risk levels, reason codes) are not
    repeated here because they already appear as the keys of the summary
    counts. Built through :meth:`from_constants`, never hand-assembled.
    """

    active_max_days_since_last_order: int = Field(
        ge=0,
        description=(
            "Days since the last order at and below which a customer with "
            "net orders is 'active' (day 30 active, day 31 inactive)."
        ),
    )
    dormant_days_since_last_order: int = Field(
        ge=0,
        description="Days since the last order after which the 'dormant' flag applies.",
    )
    new_customer_max_net_orders: int = Field(
        ge=1,
        description="Net orders at or below which an active customer can be 'new_customer'.",
    )
    returning_min_net_orders: int = Field(
        ge=1,
        description="Minimum net orders for the 'returning' flag.",
    )
    high_value_min_net_orders: int = Field(
        ge=1,
        description="Minimum net orders for the 'high_value' flag (with a high M score).",
    )
    recency_score_bands: list[RecencyBandOut] = Field(
        description="Recency scoring bands (see RecencyBandOut), ascending.",
    )
    frequency_score_bands: list[FrequencyBandOut] = Field(
        description="Frequency scoring bands (see FrequencyBandOut), ascending.",
    )
    monetary_min_cohort_size: int = Field(
        ge=0,
        description=(
            "Cohort size from which the median-ratio method is used; smaller "
            "positive cohorts score the low-confidence flat M."
        ),
    )
    monetary_percentile_min_cohort_size: int = Field(
        ge=0,
        description="Cohort size from which percentile ranking is used.",
    )
    monetary_median_ratio_bands: list[MonetaryRatioBandOut] = Field(
        description="Monetary bands for the median-ratio method, descending.",
    )
    monetary_percentile_bands: list[MonetaryPercentileBandOut] = Field(
        description="Monetary bands for the percentile method, descending.",
    )
    monetary_low_confidence_score: int = Field(
        ge=MONETARY_MIN_SCORE,
        le=MONETARY_MAX_SCORE,
        description="Flat M score for cohorts below the minimum size.",
    )
    at_risk_max_days_since_last_order: int = Field(
        ge=0,
        description="Days since the last order after which the at-risk window ends.",
    )
    lapsing_loyal_min_net_orders: int = Field(
        ge=1,
        description="Minimum net orders for the 'lapsing_loyal' reason.",
    )
    lapsing_loyal_min_days: int = Field(
        ge=0,
        description="Minimum days since the last order for the 'lapsing_loyal' reason.",
    )
    cadence_overdue_min_net_orders: int = Field(
        ge=1,
        description="Minimum net orders for the 'cadence_overdue' reason.",
    )
    cadence_overdue_interval_multiplier: Decimal = Field(
        gt=0,
        description="Days since the last order must reach this multiple of the average interval.",
    )
    cadence_overdue_min_days: int = Field(
        ge=0,
        description="Minimum days since the last order for the 'cadence_overdue' reason.",
    )
    refund_friction_min_refund_rate: Decimal = Field(
        ge=0,
        le=1,
        description="Minimum refunded share of gross sales for the 'refund_friction' reason.",
    )
    refund_friction_min_cancelled_orders: int = Field(
        ge=0,
        description="Minimum cancelled orders for the 'refund_friction' reason.",
    )
    refund_friction_min_refunded_orders: int = Field(
        ge=0,
        description=(
            "Minimum fully plus partially refunded orders for the "
            "'refund_friction' reason."
        ),
    )
    high_risk_min_reasons: int = Field(
        ge=1,
        description="At-risk reasons needed for the 'high' risk level.",
    )

    @classmethod
    def from_constants(cls) -> SegmentThresholdsOut:
        """Build the thresholds directly from ``app.services.ai.constants``.

        The constants module stays the single source of truth: no value is
        restated here, so editing ``constants.py`` changes this response.
        """
        return cls(
            active_max_days_since_last_order=ACTIVE_MAX_DAYS_SINCE_LAST_ORDER,
            dormant_days_since_last_order=DORMANT_DAYS_SINCE_LAST_ORDER,
            new_customer_max_net_orders=NEW_CUSTOMER_MAX_NET_ORDERS,
            returning_min_net_orders=RETURNING_MIN_NET_ORDERS,
            high_value_min_net_orders=HIGH_VALUE_MIN_NET_ORDERS,
            recency_score_bands=[
                RecencyBandOut(max_days=max_days, score=score)
                for max_days, score in RECENCY_SCORE_BANDS
            ],
            frequency_score_bands=[
                FrequencyBandOut(max_net_orders=max_orders, score=score)
                for max_orders, score in FREQUENCY_SCORE_BANDS
            ],
            monetary_min_cohort_size=MONETARY_MIN_COHORT_SIZE,
            monetary_percentile_min_cohort_size=MONETARY_PERCENTILE_MIN_COHORT_SIZE,
            monetary_median_ratio_bands=[
                MonetaryRatioBandOut(min_ratio=minimum_ratio, score=score)
                for minimum_ratio, score in MONETARY_MEDIAN_RATIO_BANDS
            ],
            monetary_percentile_bands=[
                MonetaryPercentileBandOut(min_percentile=minimum_percentile, score=score)
                for minimum_percentile, score in MONETARY_PERCENTILE_BANDS
            ],
            monetary_low_confidence_score=MONETARY_LOW_CONFIDENCE_SCORE,
            at_risk_max_days_since_last_order=AT_RISK_MAX_DAYS_SINCE_LAST_ORDER,
            lapsing_loyal_min_net_orders=LAPSING_LOYAL_MIN_NET_ORDERS,
            lapsing_loyal_min_days=LAPSING_LOYAL_MIN_DAYS,
            cadence_overdue_min_net_orders=CADENCE_OVERDUE_MIN_NET_ORDERS,
            cadence_overdue_interval_multiplier=CADENCE_OVERDUE_INTERVAL_MULTIPLIER,
            cadence_overdue_min_days=CADENCE_OVERDUE_MIN_DAYS,
            refund_friction_min_refund_rate=REFUND_FRICTION_MIN_REFUND_RATE,
            refund_friction_min_cancelled_orders=REFUND_FRICTION_MIN_CANCELLED_ORDERS,
            refund_friction_min_refunded_orders=REFUND_FRICTION_MIN_REFUNDED_ORDERS,
            high_risk_min_reasons=HIGH_RISK_MIN_REASONS,
        )


class MonetaryCohortOut(BaseModel):
    """Statistics of the monetary cohort behind the M scores.

    Mirrors the engine's :class:`~app.services.ai.segmentation.MonetaryCohort`
    for the customers with positive net revenue in the primary currency -
    the same cohort the segmentation engine scored against.
    """

    currency: str | None = Field(
        description=(
            "Primary currency of the cohort and of every monetary figure; "
            "null when no primary currency was resolved."
        ),
    )
    size: int = Field(
        ge=0,
        description="Customers with positive net revenue in the primary currency.",
    )
    method: MonetaryMethod = Field(
        description=(
            "How M was scored: 'percentile', 'median_ratio', or "
            "'insufficient_data' when the cohort is smaller than the "
            "minimum size."
        ),
    )
    median: Decimal | None = Field(
        ge=0,
        description=(
            "Median positive net revenue of the cohort (primary currency, "
            "JSON string); null when the cohort is empty."
        ),
    )


class SyncFreshnessOut(BaseModel):
    """Latest synchronization run for one entity, regardless of status.

    All fields are null when the entity has no recorded runs: the response
    then honestly reports 'no data' instead of inventing a timestamp. The
    status is reported as recorded; a running, partial, failed or abandoned
    latest run is never presented as a success.
    """

    status: Literal["running", "succeeded", "partial", "failed", "abandoned"] | None = Field(
        description="Status of the latest run; null when no run exists.",
    )
    started_at: datetime | None = Field(
        description="Start time of the latest run; null when no run exists.",
    )
    finished_at: datetime | None = Field(
        description="Finish time of the latest run; null while it is still running.",
    )


#: Closed set of data-freshness warnings the summary may carry: Phase 1
#: knows exactly one value, ``"data_may_be_incomplete"`` - a hint that the
#: latest customer or order synchronization run did not finish cleanly.
#: The router derives the list from the latest run statuses; this type
#: guarantees no other warning can ever appear in a response.
SegmentSummaryWarning = Literal["data_may_be_incomplete"]


class SegmentSummaryOut(BaseModel):
    """Deterministic summary of the customer segmentation (Phase 1).

    Aggregates the same cohort results the segment list and profile
    endpoints serve: counts per lifecycle status, customer flag and risk
    level; the thresholds behind them; the monetary cohort statistics; the
    guest-link candidate count (suggestions for human review only, never
    used to merge customer records); and the latest customer and order
    sync runs regardless of status. ``warnings`` flags a possibly
    incomplete dataset when either latest run did not finish cleanly
    (a closed set: only ``"data_may_be_incomplete"`` exists). Contains no
    personal data.
    """

    as_of: datetime = Field(
        description=(
            "Timezone-aware (UTC) calculation instant shared by every "
            "count in this summary."
        ),
    )
    lifecycle_counts: dict[SegmentLifecycleStatus, int] = Field(
        description=(
            "Customers per mutually exclusive lifecycle status; the values "
            f"are fixed: '{LIFECYCLE_NO_PURCHASE}', "
            f"'{LIFECYCLE_NO_NET_VALUE}', '{LIFECYCLE_ACTIVE}', "
            f"'{LIFECYCLE_INACTIVE}'. They sum to the segmented total."
        ),
    )
    flag_counts: dict[SegmentCustomerFlag, int] = Field(
        description=(
            "Customers per flag (flags are not exclusive, so counts may "
            f"overlap): '{FLAG_NEW_CUSTOMER}', '{FLAG_RETURNING}', "
            f"'{FLAG_HIGH_VALUE}', '{FLAG_DORMANT}', '{FLAG_AT_RISK}'."
        ),
    )
    risk_level_counts: dict[SegmentRiskLevel, int] = Field(
        description=(
            "Customers per at-risk level; customers without an at-risk "
            "warning carry no level and are not counted here."
        ),
    )
    thresholds: SegmentThresholdsOut = Field(
        description="Thresholds behind the rules, straight from constants.py.",
    )
    monetary_cohort: MonetaryCohortOut = Field(
        description="Monetary cohort the M scores were computed against.",
    )
    guest_link_candidate_count: int = Field(
        ge=0,
        description=(
            "Guest-to-registered match candidates from the analytics view "
            "(billing-email matches). A data-quality hint for human review "
            "only: candidates are never used to merge customer records."
        ),
    )
    customer_sync: SyncFreshnessOut = Field(
        description="Latest customer synchronization run, regardless of status.",
    )
    order_sync: SyncFreshnessOut = Field(
        description="Latest order synchronization run, regardless of status.",
    )
    warnings: list[SegmentSummaryWarning] = Field(
        default_factory=list,
        description=(
            'Data-quality warnings about this summary: '
            '"data_may_be_incomplete" when the latest customer or order '
            'synchronization run is running, partial, failed or abandoned '
            "(the warning appears once even when both runs are affected); "
            "empty when both latest runs succeeded or when no run exists."
        ),
    )
