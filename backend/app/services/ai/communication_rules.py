"""Phase 3 communication vocabularies and approved rules (M1).

This module is the single source of truth for the Phase 3 email-draft
vocabularies, the approved business rules (D14 global email opt-out, D15
seven-day win-back cooldown, D16 generic store identity), content limits and
validation constants.

It is deliberately declarative: there is no eligibility evaluator, no database
access, no Gemini call and no HTTP code here. M2 and later milestones import
these tables instead of re-declaring the vocabulary.

Phase 1 names (lifecycle statuses and the at-risk flag) are imported from
:mod:`app.services.ai.constants` rather than duplicated.

Dormant customers: Phase 1 defines ``dormant`` as a flag above 90 days while
every customer above 30 days since the last order is lifecycle ``inactive``. A
dormant customer is therefore always ``inactive`` and qualifies for win-back
through :data:`WIN_BACK_ALLOWED_LIFECYCLES`; the dormant flag is not a separate
permit.
"""

from __future__ import annotations

from app.services.ai.constants import (
    FLAG_AT_RISK,
    LIFECYCLE_ACTIVE,
    LIFECYCLE_INACTIVE,
    LIFECYCLE_NO_NET_VALUE,
    LIFECYCLE_NO_PURCHASE,
)

# ---------------------------------------------------------------------------
# Purposes and categories
# ---------------------------------------------------------------------------

PURPOSE_ORDER_FOLLOW_UP = "order_follow_up"
PURPOSE_ORDER_ISSUE_SUPPORT = "order_issue_support"
PURPOSE_WIN_BACK = "win_back"

PURPOSES = (
    PURPOSE_ORDER_FOLLOW_UP,
    PURPOSE_ORDER_ISSUE_SUPPORT,
    PURPOSE_WIN_BACK,
)

CATEGORY_ORDER_RELATED = "order_related"
CATEGORY_RETENTION = "retention"

PURPOSE_CATEGORIES = {
    PURPOSE_ORDER_FOLLOW_UP: CATEGORY_ORDER_RELATED,
    PURPOSE_ORDER_ISSUE_SUPPORT: CATEGORY_ORDER_RELATED,
    PURPOSE_WIN_BACK: CATEGORY_RETENTION,
}

ORDER_RELATED_PURPOSES = frozenset(
    {PURPOSE_ORDER_FOLLOW_UP, PURPOSE_ORDER_ISSUE_SUPPORT}
)
RETENTION_PURPOSES = frozenset({PURPOSE_WIN_BACK})

# ---------------------------------------------------------------------------
# Stable reason codes (D.1 / D.3)
# ---------------------------------------------------------------------------

REASON_CUSTOMER_OPTED_OUT = "customer_opted_out"
REASON_GUEST_PURPOSE_NOT_ALLOWED = "guest_purpose_not_allowed"
REASON_NOT_INACTIVE_OR_AT_RISK = "not_inactive_or_at_risk"
REASON_NO_PURCHASE_HISTORY = "no_purchase_history"
REASON_ORDER_REQUIRED = "order_required"
REASON_ORDER_NOT_FOUND = "order_not_found"
REASON_ORDER_NOT_DRAFTABLE = "order_not_draftable"
REASON_COOLDOWN_ACTIVE = "cooldown_active"
REASON_OPEN_DRAFT_EXISTS = "open_draft_exists"

REASON_CODES = (
    REASON_CUSTOMER_OPTED_OUT,
    REASON_GUEST_PURPOSE_NOT_ALLOWED,
    REASON_NOT_INACTIVE_OR_AT_RISK,
    REASON_NO_PURCHASE_HISTORY,
    REASON_ORDER_REQUIRED,
    REASON_ORDER_NOT_FOUND,
    REASON_ORDER_NOT_DRAFTABLE,
    REASON_COOLDOWN_ACTIVE,
    REASON_OPEN_DRAFT_EXISTS,
)

# ---------------------------------------------------------------------------
# Channel, order-status, issue-type and tone vocabularies
# ---------------------------------------------------------------------------

CHANNEL_EMAIL = "email"
SUPPORTED_CHANNELS = (CHANNEL_EMAIL,)
DEFAULT_CHANNEL = CHANNEL_EMAIL

#: Only these WooCommerce order statuses may receive an order-related draft.
#: ``trash``, ``draft``, ``pending``, ``cancelled``, ``failed`` and ``refunded``
#: are deliberately excluded.
ORDER_STATUS_PROCESSING = "processing"
ORDER_STATUS_COMPLETED = "completed"
ORDER_STATUS_ON_HOLD = "on-hold"

DRAFTABLE_ORDER_STATUSES = frozenset(
    {
        ORDER_STATUS_PROCESSING,
        ORDER_STATUS_COMPLETED,
        ORDER_STATUS_ON_HOLD,
    }
)

ISSUE_TYPE_DELIVERY_DELAY = "delivery_delay"
ISSUE_TYPE_ITEM_ISSUE = "item_issue"
ISSUE_TYPE_REFUND_STATUS = "refund_status"
ISSUE_TYPE_GENERAL_UPDATE = "general_update"

ISSUE_TYPES = (
    ISSUE_TYPE_DELIVERY_DELAY,
    ISSUE_TYPE_ITEM_ISSUE,
    ISSUE_TYPE_REFUND_STATUS,
    ISSUE_TYPE_GENERAL_UPDATE,
)

TONE_FRIENDLY = "friendly"
TONE_PROFESSIONAL = "professional"

TONES = (TONE_FRIENDLY, TONE_PROFESSIONAL)
DEFAULT_TONE = TONE_FRIENDLY

#: Mirrors the database CHECK constraints on ``communications``.
COMMUNICATION_STATUS_DRAFT = "draft"
COMMUNICATION_STATUS_APPROVED = "approved"
COMMUNICATION_STATUS_SENT = "sent"
COMMUNICATION_STATUS_FAILED = "failed"
COMMUNICATION_STATUS_DISCARDED = "discarded"

COMMUNICATION_STATUSES = (
    COMMUNICATION_STATUS_DRAFT,
    COMMUNICATION_STATUS_APPROVED,
    COMMUNICATION_STATUS_SENT,
    COMMUNICATION_STATUS_FAILED,
    COMMUNICATION_STATUS_DISCARDED,
)

GENERATED_BY_AI = "ai"
GENERATED_BY_HUMAN = "human"
GENERATED_BY_VALUES = (GENERATED_BY_AI, GENERATED_BY_HUMAN)

# ---------------------------------------------------------------------------
# Approved eligibility rules (evaluated by M2, not here)
# ---------------------------------------------------------------------------

#: Guests may receive order-related drafts only; retention purposes are for
#: registered profiles.
GUEST_ALLOWED_PURPOSES = ORDER_RELATED_PURPOSES

#: D14: email opt-out blocks every purpose, including order-related drafts.
EMAIL_OPT_OUT_BLOCKED_PURPOSES = frozenset(PURPOSES)

#: Win-back requires lifecycle ``inactive`` or the Phase 1 ``at_risk`` flag.
WIN_BACK_ALLOWED_LIFECYCLES = frozenset({LIFECYCLE_INACTIVE})
WIN_BACK_ALLOWED_FLAGS = frozenset({FLAG_AT_RISK})

#: Why a customer fails the win-back lifecycle gate. ``None`` means the
#: lifecycle itself is eligible. ``no_purchase`` has its own reason code;
#: every other ineligible lifecycle maps to the generic reason.
WIN_BACK_REASON_BY_LIFECYCLE = {
    LIFECYCLE_NO_PURCHASE: REASON_NO_PURCHASE_HISTORY,
    LIFECYCLE_NO_NET_VALUE: REASON_NOT_INACTIVE_OR_AT_RISK,
    LIFECYCLE_ACTIVE: REASON_NOT_INACTIVE_OR_AT_RISK,
    LIFECYCLE_INACTIVE: None,
}

#: Order-related purposes require an order; issue support also requires an
#: issue type; win-back must not carry order context.
ORDER_REQUIRED_PURPOSES = ORDER_RELATED_PURPOSES
ISSUE_TYPE_REQUIRED_PURPOSES = frozenset({PURPOSE_ORDER_ISSUE_SUPPORT})
PURPOSES_FORBIDDING_ORDER_CONTEXT = frozenset({PURPOSE_WIN_BACK})

#: D15: win-back cooldown, counted in UTC days.
WIN_BACK_COOLDOWN_DAYS = 7

#: An existing draft or approved communication for the same request is
#: returned idempotently instead of generating a duplicate.
OPEN_DRAFT_STATUSES = frozenset(
    {COMMUNICATION_STATUS_DRAFT, COMMUNICATION_STATUS_APPROVED}
)

# ---------------------------------------------------------------------------
# M7 draft-management state machine
# ---------------------------------------------------------------------------

#: Human edits are allowed only while a communication is still reviewable.
EDITABLE_COMMUNICATION_STATUSES = frozenset(
    {COMMUNICATION_STATUS_DRAFT, COMMUNICATION_STATUS_APPROVED}
)

TRANSITION_ACTION_APPROVE = "approve"
TRANSITION_ACTION_DISCARD = "discard"
TRANSITION_ACTION_MARK_SENT = "mark_sent"

TRANSITION_ACTIONS = (
    TRANSITION_ACTION_APPROVE,
    TRANSITION_ACTION_DISCARD,
    TRANSITION_ACTION_MARK_SENT,
)

#: Statuses from which each transition action is allowed.
TRANSITION_FROM_STATUSES = {
    TRANSITION_ACTION_APPROVE: frozenset({COMMUNICATION_STATUS_DRAFT}),
    TRANSITION_ACTION_DISCARD: frozenset(
        {COMMUNICATION_STATUS_DRAFT, COMMUNICATION_STATUS_APPROVED}
    ),
    TRANSITION_ACTION_MARK_SENT: frozenset(
        {COMMUNICATION_STATUS_APPROVED}
    ),
}

#: Status each transition action moves the row to.
TRANSITION_TARGET_STATUSES = {
    TRANSITION_ACTION_APPROVE: COMMUNICATION_STATUS_APPROVED,
    TRANSITION_ACTION_DISCARD: COMMUNICATION_STATUS_DISCARDED,
    TRANSITION_ACTION_MARK_SENT: COMMUNICATION_STATUS_SENT,
}

#: Stable M7 error codes (D.6/D.7). The reviewer code reuses the Phase 2
#: ``AIReviewerNotConfigured`` class and is therefore not redefined here.
ERROR_COMMUNICATION_NOT_FOUND = "communication_not_found"
ERROR_COMMUNICATION_NOT_EDITABLE = "communication_not_editable"
ERROR_INVALID_TRANSITION = "invalid_transition"
ERROR_DRAFT_FAILED_VALIDATION = "draft_failed_validation"

#: Cooldown counts draft/approved/sent; discarded never counts.
COOLDOWN_COUNTED_STATUSES = frozenset(
    {
        COMMUNICATION_STATUS_DRAFT,
        COMMUNICATION_STATUS_APPROVED,
        COMMUNICATION_STATUS_SENT,
    }
)
COOLDOWN_EXCLUDED_STATUSES = frozenset({COMMUNICATION_STATUS_DISCARDED})

# ---------------------------------------------------------------------------
# Placeholders and generic store identity (D16)
# ---------------------------------------------------------------------------

PLACEHOLDER_FIRST_NAME = "{{first_name}}"
PLACEHOLDER_ORDER_NUMBER = "{{order_number}}"

PLACEHOLDERS_BY_PURPOSE = {
    PURPOSE_ORDER_FOLLOW_UP: frozenset(
        {PLACEHOLDER_FIRST_NAME, PLACEHOLDER_ORDER_NUMBER}
    ),
    PURPOSE_ORDER_ISSUE_SUPPORT: frozenset(
        {PLACEHOLDER_FIRST_NAME, PLACEHOLDER_ORDER_NUMBER}
    ),
    PURPOSE_WIN_BACK: frozenset({PLACEHOLDER_FIRST_NAME}),
}

ALLOWED_PLACEHOLDERS = frozenset(
    {PLACEHOLDER_FIRST_NAME, PLACEHOLDER_ORDER_NUMBER}
)

#: Generic sign-off identity. No store name is configured or sent to Gemini.
STORE_IDENTITY = "The team"
FORBIDDEN_STORE_PLACEHOLDER = "{{store_name}}"

# ---------------------------------------------------------------------------
# Content limits (F.4)
# ---------------------------------------------------------------------------

SUBJECT_MIN_LENGTH = 1
SUBJECT_MAX_LENGTH = 100
BODY_MIN_LENGTH = 40
BODY_MAX_LENGTH = 1200
DRAFT_RATIONALE_MAX_LENGTH = 300

INSIGHT_HEADLINE_MAX_LENGTH = 100
INSIGHT_SUMMARY_MAX_LENGTH = 500
INSIGHT_OBSERVATION_MAX_ITEMS = 4
INSIGHT_OBSERVATION_TEXT_MAX_LENGTH = 200
INSIGHT_OBSERVATION_FACTS_MAX_KEYS = 4
INSIGHT_RECOMMENDED_ACTION_MAX_ITEMS = 3
INSIGHT_ACTION_RATIONALE_MAX_LENGTH = 200

PRODUCT_NAME_MAX_LENGTH = 60
FIRST_NAME_MAX_LENGTH = 50
NAME_FALLBACK = "there"

# ---------------------------------------------------------------------------
# Validation constants (G.4)
# ---------------------------------------------------------------------------

#: Numbers in generated text must match a fact at one of these precisions.
ALLOWED_DECIMAL_PLACES = (0, 1, 2)

#: Currency markers stripped before decimal comparison; most specific first.
CURRENCY_TOKENS = ("$", "USD", "₹", "INR", "Rs.", "Rs")

FORBIDDEN_COMMERCIAL_TERMS = (
    "discount",
    "coupon",
    "voucher",
    "promo",
    "% off",
    "free shipping",
)

FORBIDDEN_META_PHRASES = (
    "as an ai",
    "as an artificial intelligence",
    "i cannot",
    "i am unable",
    "i'm unable",
)

URL_PATTERN = r"(?i)\b(?:https?://|www\.)\S+"
EMAIL_PATTERN = r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"
PHONE_PATTERN = r"(?<!\d)\+?\d[\d\s().-]{7,}\d(?!\d)"
STRAY_BRACE_PATTERN = r"\{\{|\}\}"

# ---------------------------------------------------------------------------
# Prompt, insight and generation vocabularies
# ---------------------------------------------------------------------------

DRAFT_LANGUAGE = "en"

PROMPT_VERSION_DRAFT = "draft_v1"
PROMPT_VERSION_INSIGHT = "insight_v1"

PROMPT_VERSIONS = {
    "draft": PROMPT_VERSION_DRAFT,
    "insight": PROMPT_VERSION_INSIGHT,
}

INSIGHT_ACTION_DRAFT_WIN_BACK = "draft_win_back"
INSIGHT_ACTION_MONITOR = "monitor"
INSIGHT_ACTION_NO_ACTION = "no_action"

INSIGHT_ACTIONS = (
    INSIGHT_ACTION_DRAFT_WIN_BACK,
    INSIGHT_ACTION_MONITOR,
    INSIGHT_ACTION_NO_ACTION,
)

SOURCE_GEMINI = "gemini"
SOURCE_DETERMINISTIC_FALLBACK = "deterministic_fallback"
GENERATION_SOURCES = (SOURCE_GEMINI, SOURCE_DETERMINISTIC_FALLBACK)

#: Value stored in ``ai_insights.model_name`` when no model was used.
MODEL_NAME_DETERMINISTIC = "deterministic"
