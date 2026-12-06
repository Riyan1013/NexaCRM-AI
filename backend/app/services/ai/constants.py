from decimal import Decimal

# ---------------------------------------------------------------------------
# Lifecycle statuses
# ---------------------------------------------------------------------------

LIFECYCLE_NO_PURCHASE = "no_purchase"
LIFECYCLE_NO_NET_VALUE = "no_net_value"
LIFECYCLE_ACTIVE = "active"
LIFECYCLE_INACTIVE = "inactive"

LIFECYCLE_STATUSES = (
    LIFECYCLE_NO_PURCHASE,
    LIFECYCLE_NO_NET_VALUE,
    LIFECYCLE_ACTIVE,
    LIFECYCLE_INACTIVE,
)

# ---------------------------------------------------------------------------
# Customer flags
# ---------------------------------------------------------------------------

FLAG_NEW_CUSTOMER = "new_customer"
FLAG_RETURNING = "returning"
FLAG_HIGH_VALUE = "high_value"
FLAG_DORMANT = "dormant"
FLAG_AT_RISK = "at_risk"

CUSTOMER_FLAGS = (
    FLAG_NEW_CUSTOMER,
    FLAG_RETURNING,
    FLAG_HIGH_VALUE,
    FLAG_DORMANT,
    FLAG_AT_RISK,
)

# ---------------------------------------------------------------------------
# Risk levels and reasons
# ---------------------------------------------------------------------------

RISK_LEVEL_HIGH = "high"
RISK_LEVEL_MEDIUM = "medium"

RISK_LEVELS = (
    RISK_LEVEL_HIGH,
    RISK_LEVEL_MEDIUM,
)

RISK_LAPSING_LOYAL = "lapsing_loyal"
RISK_CADENCE_OVERDUE = "cadence_overdue"
RISK_REFUND_FRICTION = "refund_friction"

AT_RISK_REASON_CODES = (
    RISK_LAPSING_LOYAL,
    RISK_CADENCE_OVERDUE,
    RISK_REFUND_FRICTION,
)

# ---------------------------------------------------------------------------
# Lifecycle and customer flag thresholds
# ---------------------------------------------------------------------------

ACTIVE_MAX_DAYS_SINCE_LAST_ORDER = 30
DORMANT_DAYS_SINCE_LAST_ORDER = 90

NEW_CUSTOMER_MAX_NET_ORDERS = 1
RETURNING_MIN_NET_ORDERS = 2
HIGH_VALUE_MIN_NET_ORDERS = 2

# ---------------------------------------------------------------------------
# RFM recency scoring (1 = worst, 5 = best)
# ---------------------------------------------------------------------------

RECENCY_SCORE_BANDS = (
    (14, 5),
    (30, 4),
    (60, 3),
    (120, 2),
)

RECENCY_MIN_SCORE = 1
RECENCY_MAX_SCORE = 5

# ---------------------------------------------------------------------------
# RFM frequency scoring
# ---------------------------------------------------------------------------

FREQUENCY_SCORE_BANDS = (
    (1, 1),
    (2, 2),
    (3, 3),
    (5, 4),
)

FREQUENCY_MIN_SCORE = 1
FREQUENCY_MAX_SCORE = 5

# ---------------------------------------------------------------------------
# RFM monetary scoring
# ---------------------------------------------------------------------------

MONETARY_MIN_COHORT_SIZE = 5
MONETARY_PERCENTILE_MIN_COHORT_SIZE = 20

MONETARY_MEDIAN_RATIO_BANDS = (
    (Decimal("3.0"), 5),
    (Decimal("1.5"), 4),
    (Decimal("0.75"), 3),
    (Decimal("0.35"), 2),
)

MONETARY_PERCENTILE_BANDS = (
    (Decimal("0.90"), 5),
    (Decimal("0.70"), 4),
    (Decimal("0.30"), 3),
    (Decimal("0.10"), 2),
)

MONETARY_LOW_CONFIDENCE_SCORE = 3
MONETARY_MIN_SCORE = 1
MONETARY_MAX_SCORE = 5

# ---------------------------------------------------------------------------
# At-risk rules
# ---------------------------------------------------------------------------

AT_RISK_MAX_DAYS_SINCE_LAST_ORDER = 90

LAPSING_LOYAL_MIN_NET_ORDERS = 2
LAPSING_LOYAL_MIN_DAYS = 31

CADENCE_OVERDUE_MIN_NET_ORDERS = 3
CADENCE_OVERDUE_INTERVAL_MULTIPLIER = Decimal("1.5")
CADENCE_OVERDUE_MIN_DAYS = 14

REFUND_FRICTION_MIN_REFUND_RATE = Decimal("0.30")
REFUND_FRICTION_MIN_CANCELLED_ORDERS = 2
REFUND_FRICTION_MIN_REFUNDED_ORDERS = 2

HIGH_RISK_MIN_REASONS = 2

# ---------------------------------------------------------------------------
# Revenue statuses
# Must match the existing database function is_revenue_status()
# ---------------------------------------------------------------------------

REVENUE_STATUSES = (
    "processing",
    "completed",
    "refunded",
)