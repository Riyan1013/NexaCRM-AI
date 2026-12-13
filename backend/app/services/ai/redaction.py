"""Redaction and typed Gemini facts (AI Phase 3, M4).

This module is the single boundary that turns trusted Phase 1/M2 data into
the deterministic, PII-free facts object a later milestone may send to
Gemini. It never calls Gemini, never touches the database and never reads the
system clock or an HTTP request.

Design
------
* Every facts object is a strict Pydantic model: ``extra="forbid"`` and an
  explicit field allow-list. Adding a field is therefore a deliberate change
  that the snapshot tests catch.
* Builders adapt the persisted customer row, the Phase 1 ``CustomerSegment``
  and the existing order/order-item rows. They do not recompute lifecycle,
  RFM, risk or eligibility rules.
* The only free text in facts is a product/item name. It is length-limited,
  stripped, and rejected when it contains PII patterns, URLs, control
  characters, placeholders or prompt-injection-like content.
* Facts contain only relative, backend-computed numbers (days, counts, RFM
  scores). They never contain names, email, phone, addresses, UUIDs, Woo IDs,
  order numbers, absolute timestamps, notes, tags, raw payloads, billing or
  shipping data, or a store name.
* The approved placeholders are exposed but never resolved here:
  ``{{first_name}}`` for every purpose and ``{{order_number}}`` only for the
  order-related purposes. Substitution belongs to a later milestone.
* ``assert_facts_safe``/``serialize_facts`` are defence in depth: they scan
  the dumped payload for forbidden keys, PII patterns and known personal
  values before returning JSON.

Approved facts (plan F.3)
-------------------------
* Common: ``purpose``, ``tone``, ``customer_type``, ``language``.
* ``order_follow_up``: order status, days since the order, total item units,
  up to three safe item names; ``issue_type`` is null.
* ``order_issue_support``: the same order facts plus a required
  ``issue_type``; only ``refund_status`` carries refund amount, refund state
  and currency.
* ``win_back``: lifecycle status, flags, at-risk reason codes, ``net_orders``,
  ``days_since_last_order``, RFM scores and up to three purchased product
  names with units. No money amounts.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, Self, cast
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.services.ai.communication_eligibility import win_back_rejection_reason
from app.services.ai.communication_rules import (
    DEFAULT_TONE,
    DRAFT_LANGUAGE,
    DRAFTABLE_ORDER_STATUSES,
    EMAIL_PATTERN,
    ISSUE_TYPE_REFUND_STATUS,
    ISSUE_TYPES,
    PHONE_PATTERN,
    PLACEHOLDERS_BY_PURPOSE,
    PRODUCT_NAME_MAX_LENGTH,
    PURPOSE_ORDER_FOLLOW_UP,
    PURPOSE_ORDER_ISSUE_SUPPORT,
    PURPOSE_WIN_BACK,
    PURPOSES,
    TONES,
    URL_PATTERN,
)
from app.services.ai.segmentation import (
    AtRiskReason,
    CustomerType,
    Flag,
    LifecycleStatus,
    RiskLevel,
    days_since_last_order,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.database.models import Customer, Order, OrderItem
    from app.services.ai.segmentation import CustomerSegment

__all__ = [
    "FactsError",
    "FactsPayload",
    "FactsValidationError",
    "ForbiddenFactKeyError",
    "InsightFacts",
    "ItemFacts",
    "OrderFollowUpFacts",
    "OrderIssueSupportFacts",
    "PIILeakError",
    "PurchasedProductFacts",
    "RfmFacts",
    "UnsafeFactsError",
    "WinBackFacts",
    "assert_facts_safe",
    "assert_no_forbidden_keys",
    "assert_no_known_values",
    "build_facts",
    "build_insight_facts",
    "build_order_follow_up_facts",
    "build_order_issue_support_facts",
    "build_win_back_facts",
    "clean_product_name",
    "collect_sensitive_values",
    "is_safe_product_name",
    "looks_like_prompt_injection",
    "placeholders_for_purpose",
    "scan_text_for_pii",
    "serialize_facts",
]

# --------------------------------------------------------------------------- #
# Closed vocabularies
# --------------------------------------------------------------------------- #

Tone = Literal["friendly", "professional"]
Language = Literal["en"]
OrderStatus = Literal["processing", "completed", "on-hold"]
IssueType = Literal[
    "delivery_delay",
    "item_issue",
    "refund_status",
    "general_update",
]
RefundState = Literal["none", "partial", "full"]

MAX_FACT_ITEMS = 3
MAX_FACT_PRODUCTS = 3

#: Short names are checked too (``Al``), but a one-character value is ignored.
MIN_NAME_VALUE_LENGTH = 2
MIN_TEXT_VALUE_LENGTH = 3

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b",
)
_EMAIL_RE = re.compile(EMAIL_PATTERN)
_PHONE_RE = re.compile(PHONE_PATTERN)
_URL_RE = re.compile(URL_PATTERN)

#: Recognizable order-number-like strings. Each alternative requires a digit
#: so ordinary product words are not rejected.
_ORDER_IDENTIFIER_RES = (
    re.compile(r"(?i)#\s*[a-z0-9-]*\d[a-z0-9-]{2,}\b"),
    re.compile(
        r"(?i)\b(?:order|invoice|receipt|ord|inv)\b\s*"
        r"(?:no\.?|number|#|:|-)?\s*[a-z0-9-]*\d[a-z0-9-]*\b",
    ),
    re.compile(r"(?i)\b[a-z]{2,5}[-_]\d{4,}\b"),
    re.compile(r"\b\d{6,}\b"),
)

#: Prompt-injection-like fragments. Deliberately narrow: ordinary product
#: names ("Ignore the Rain Jacket", "Act as a Stain Remover") stay usable.
_INJECTION_RES = (
    re.compile(
        r"(?i)\bignore\b.{0,40}\b(?:previous|prior|above|earlier)\b"
        r".{0,40}\b(?:instruction|prompt|message|rule)s?\b",
    ),
    re.compile(
        r"(?i)\bdisregard\b.{0,40}\b(?:instruction|prompt|message|system|rule)s?\b",
    ),
    re.compile(
        r"(?i)\b(?:system|developer|assistant|user)\s*"
        r"(?:prompt|message|instruction|role)\b",
    ),
    re.compile(
        r"(?i)^\s*(?:system|developer|assistant|user)\s*:",
    ),
    re.compile(
        r"(?i)\byou are (?:now )?(?:an?|the) "
        r"(?:ai|assistant|model|chatbot|system|developer)\b",
    ),
    re.compile(
        r"(?i)\bact as (?:an?|the) "
        r"(?:ai|assistant|model|system|developer|admin)\b",
    ),
    re.compile(r"(?i)\b(?:jailbreak|prompt injection|prompt-injection)\b"),
    re.compile(
        r"(?i)\b(?:reveal|print|show|output)\b.{0,40}"
        r"\b(?:prompt|instruction|system message)\b",
    ),
    re.compile(r"(?i)\bnew instructions?\b"),
    re.compile(r"(?i)\bfrom now on\b"),
    re.compile(r"(?i)\bdo not (?:follow|obey)\b"),
    re.compile(
        r"(?i)\boverride\b.{0,40}\b(?:instruction|prompt|system|rule)s?\b",
    ),
)

_NAME_LIKE_RE = re.compile(r"[^\W\d_][\w' .-]*", re.UNICODE)
_NUMERIC_RE = re.compile(r"\d+")

#: Exact keys that must never appear in a Gemini facts payload.
FORBIDDEN_FACT_KEYS = frozenset(
    {
        "id",
        "uuid",
        "customer_id",
        "order_id",
        "product_id",
        "item_id",
        "communication_id",
        "insight_id",
        "first_name",
        "last_name",
        "customer_name",
        "full_name",
        "client_name",
        "email",
        "email_address",
        "phone",
        "phone_number",
        "mobile",
        "address",
        "address_1",
        "address_2",
        "street",
        "street_address",
        "city",
        "state",
        "country",
        "postcode",
        "postal_code",
        "zip",
        "company",
        "order_number",
        "notes",
        "note",
        "tags",
        "raw",
        "raw_data",
        "payload",
        "store_name",
        "created_at",
        "updated_at",
        "woo_created_at",
        "woo_modified_at",
        "paid_at",
        "completed_at",
        "synced_at",
        "as_of",
        "timestamp",
        "date",
        "time",
    },
)

_CUSTOMER_SENSITIVE_FIELDS = (
    "id",
    "woo_customer_id",
    "first_name",
    "last_name",
    "email",
    "phone",
    "company",
    "postcode",
)

_ORDER_SENSITIVE_FIELDS = (
    "id",
    "woo_order_id",
    "order_number",
    "billing_first_name",
    "billing_last_name",
    "billing_company",
    "billing_email",
    "billing_phone",
    "billing_address_1",
    "billing_address_2",
    "billing_postcode",
)

_IDENTIFYING_ADDRESS_KEYS = frozenset(
    {
        "first_name",
        "last_name",
        "name",
        "email",
        "phone",
        "company",
        "address",
        "address_1",
        "address_2",
        "postcode",
        "postal_code",
        "zip",
    },
)


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class FactsError(ValueError):
    """Base class for a rejected facts payload."""


class FactsValidationError(FactsError):
    """The input cannot produce approved facts (purpose, type, order, ...)."""


class UnsafeFactsError(FactsError):
    """The facts would carry unsafe content."""


class ForbiddenFactKeyError(UnsafeFactsError):
    """A forbidden key would be sent to Gemini."""


class PIILeakError(UnsafeFactsError):
    """A recognizable personal value or identifier would be sent."""


# --------------------------------------------------------------------------- #
# Sensitive-value helpers
# --------------------------------------------------------------------------- #


def _normalize_sensitive_value(value: object) -> str | None:
    """Return a trimmed text value, or ``None`` for unusable input."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (str, int, UUID)):
        text = str(value).strip()
        return text or None
    return None


def _add_sensitive_value(values: set[str], value: object) -> None:
    normalized = _normalize_sensitive_value(value)
    if normalized is not None:
        values.add(normalized)


def _collect_mapping_values(
    values: set[str],
    mapping: object,
) -> None:
    """Collect identifying address values from a nested billing/shipping map."""
    if not isinstance(mapping, Mapping):
        return
    for raw_key, raw_value in mapping.items():
        key = str(raw_key).casefold()
        if isinstance(raw_value, Mapping):
            _collect_mapping_values(values, raw_value)
        elif key in _IDENTIFYING_ADDRESS_KEYS:
            _add_sensitive_value(values, raw_value)


def collect_sensitive_values(
    customer: "Customer | None" = None,
    order: "Order | None" = None,
) -> tuple[str, ...]:
    """Collect every known personal/identifier value for exclusion scanning.

    Only values that are available on the supplied rows are returned; they
    are never written into facts. The sort is deterministic so tests and
    serialized output do not depend on attribute order.
    """
    values: set[str] = set()

    if customer is not None:
        for field in _CUSTOMER_SENSITIVE_FIELDS:
            _add_sensitive_value(values, getattr(customer, field, None))
        for field in ("billing_address", "shipping_address"):
            _collect_mapping_values(values, getattr(customer, field, None))

    if order is not None:
        for field in _ORDER_SENSITIVE_FIELDS:
            _add_sensitive_value(values, getattr(order, field, None))
        _collect_mapping_values(values, getattr(order, "shipping_address", None))

    return tuple(sorted(values, key=lambda value: (value.casefold(), value)))


def _is_name_like(value: str) -> bool:
    return bool(_NAME_LIKE_RE.fullmatch(value))


def _is_identifier_like(value: str) -> bool:
    """True for values that would false-positive inside numeric facts."""
    return bool(_NUMERIC_RE.fullmatch(value)) or bool(_UUID_RE.fullmatch(value))


def _value_eligible_for_scan(value: str) -> bool:
    if _is_name_like(value):
        return len(value) >= MIN_NAME_VALUE_LENGTH
    return len(value) >= MIN_TEXT_VALUE_LENGTH


def _value_appears(text: str, value: str) -> bool:
    """Case-insensitive match; names use word boundaries to avoid noise."""
    if _is_name_like(value):
        pattern = r"(?<!\w)" + re.escape(value) + r"(?!\w)"
        return re.search(pattern, text, re.IGNORECASE) is not None
    return value.casefold() in text.casefold()


def assert_no_known_values(text: str, values: Iterable[str]) -> None:
    """Raise when a known personal value appears in ``text``.

    Numeric identifiers and UUIDs are skipped here because they are covered
    by :func:`scan_text_for_pii`; scanning them against numeric facts would
    create false positives.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    for raw in values:
        value = _normalize_sensitive_value(raw)
        if value is None or _is_identifier_like(value):
            continue
        if not _value_eligible_for_scan(value):
            continue
        if _value_appears(text, value):
            raise PIILeakError("text contains a known personal value")


# --------------------------------------------------------------------------- #
# Pattern and product-name helpers
# --------------------------------------------------------------------------- #


def scan_text_for_pii(text: str) -> tuple[str, ...]:
    """Return the closed set of PII/identifier classes found in ``text``."""
    if not isinstance(text, str) or not text:
        return ()

    labels: list[str] = []
    if _EMAIL_RE.search(text):
        labels.append("email")
    if _PHONE_RE.search(text):
        labels.append("phone")
    if _UUID_RE.search(text):
        labels.append("uuid")
    if any(pattern.search(text) for pattern in _ORDER_IDENTIFIER_RES):
        labels.append("order_identifier")
    return tuple(labels)


def looks_like_prompt_injection(text: str) -> bool:
    """True when free text looks like an instruction aimed at the model."""
    if not isinstance(text, str) or not text:
        return False
    return any(pattern.search(text) for pattern in _INJECTION_RES)


def clean_product_name(
    name: object,
    *,
    sensitive_values: Iterable[str] = (),
) -> str | None:
    """Return a safe product/item name, or ``None`` when it must be omitted.

    Optional free text fails safe: the caller simply drops the name instead of
    aborting the whole draft. Required facts never pass through this helper.
    """
    if not isinstance(name, str):
        return None

    cleaned = name.strip()
    if not cleaned or len(cleaned) > PRODUCT_NAME_MAX_LENGTH:
        return None
    if _CONTROL_CHARS_RE.search(cleaned):
        return None
    if "{{" in cleaned or "}}" in cleaned:
        return None
    if _URL_RE.search(cleaned):
        return None
    if scan_text_for_pii(cleaned):
        return None
    if looks_like_prompt_injection(cleaned):
        return None

    for raw in sensitive_values:
        value = _normalize_sensitive_value(raw)
        if value is None or not _value_eligible_for_scan(value):
            continue
        if _value_appears(cleaned, value):
            return None
    return cleaned


def is_safe_product_name(
    name: object,
    *,
    sensitive_values: Iterable[str] = (),
) -> bool:
    """Whether ``name`` may be included in facts."""
    return clean_product_name(name, sensitive_values=sensitive_values) is not None


def placeholders_for_purpose(purpose: str) -> frozenset[str]:
    """Return the approved placeholders for ``purpose`` (never resolved here)."""
    try:
        return PLACEHOLDERS_BY_PURPOSE[purpose]
    except KeyError as exc:
        raise FactsValidationError("unsupported purpose") from exc


def _iter_string_values(node: object) -> Iterable[str]:
    """Yield every string value in a dumped payload (never numeric facts)."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, Mapping):
        for value in node.values():
            yield from _iter_string_values(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _iter_string_values(value)


def _is_forbidden_key(key: str) -> bool:
    normalized = key.strip().casefold()
    if normalized in FORBIDDEN_FACT_KEYS:
        return True
    if normalized.startswith(("billing_", "shipping_", "woo_")):
        return True
    if normalized == "id" or normalized.endswith("_id"):
        return True
    return normalized.endswith(
        (
            "_email",
            "_phone",
            "_address",
            "_uuid",
            "_timestamp",
        )
    )


def assert_no_forbidden_keys(payload: object) -> None:
    """Recursively reject forbidden keys in a dumped facts payload."""
    if isinstance(payload, Mapping):
        for key, value in payload.items():
            if _is_forbidden_key(str(key)):
                raise ForbiddenFactKeyError("facts contain a forbidden key")
            assert_no_forbidden_keys(value)
    elif isinstance(payload, (list, tuple)):
        for item in payload:
            assert_no_forbidden_keys(item)


# --------------------------------------------------------------------------- #
# Typed facts models (extra fields forbidden)
# --------------------------------------------------------------------------- #


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _SafeNameModel(_StrictModel):
    """Nested free-text fact: a product/item name that passed the scanner."""

    name: str = Field(min_length=1, max_length=PRODUCT_NAME_MAX_LENGTH)

    @field_validator("name", mode="before")
    @classmethod
    def _clean_name(cls, value: object) -> str:
        cleaned = clean_product_name(value)
        if cleaned is None:
            raise ValueError("product name is not safe to send")
        return cleaned


class ItemFacts(_SafeNameModel):
    """One safe order-item name (no SKU, price or identifier)."""


class PurchasedProductFacts(_SafeNameModel):
    """One safe purchased product name and its verified unit count."""

    units: int = Field(ge=1)


class RfmFacts(_StrictModel):
    """Phase 1 RFM scores; no monetary amount is included."""

    recency: int = Field(ge=1, le=5)
    frequency: int = Field(ge=1, le=5)
    monetary: int = Field(ge=1, le=5)
    total: int = Field(ge=3, le=15)

    @model_validator(mode="after")
    def _total_matches_components(self) -> Self:
        if self.total != self.recency + self.frequency + self.monetary:
            raise ValueError("rfm total must equal the component sum")
        return self


class _FactsBase(_StrictModel):
    """Fields common to every approved purpose."""

    tone: Tone = DEFAULT_TONE
    customer_type: CustomerType
    language: Language = DRAFT_LANGUAGE


class _OrderFactsBase(_FactsBase):
    """Fields shared by the two order-related purposes."""

    order_status: OrderStatus
    days_since_order: int = Field(ge=0)
    item_count: int = Field(ge=0)
    items: tuple[ItemFacts, ...] = Field(
        default=(),
        max_length=MAX_FACT_ITEMS,
    )


class OrderFollowUpFacts(_OrderFactsBase):
    """Facts for ``order_follow_up``; no refund/money field exists."""

    purpose: Literal["order_follow_up"] = PURPOSE_ORDER_FOLLOW_UP
    issue_type: None = None


class OrderIssueSupportFacts(_OrderFactsBase):
    """Facts for ``order_issue_support``.

    Refund amount, state and currency are present only for
    ``issue_type="refund_status"``; every other issue type carries nulls.
    """

    purpose: Literal["order_issue_support"] = PURPOSE_ORDER_ISSUE_SUPPORT
    issue_type: IssueType
    refund_amount: Decimal | None = Field(default=None, ge=0)
    refund_state: RefundState | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")

    @model_validator(mode="after")
    def _refund_fields_match_issue_type(self) -> Self:
        refund_values = (self.refund_amount, self.refund_state, self.currency)
        if self.issue_type == ISSUE_TYPE_REFUND_STATUS:
            if any(value is None for value in refund_values):
                raise ValueError(
                    "refund facts are required for refund_status"
                )
        elif any(value is not None for value in refund_values):
            raise ValueError(
                "refund facts are only allowed for refund_status"
            )
        return self


class WinBackFacts(_FactsBase):
    """Facts for ``win_back``; deliberately contains no money amount."""

    purpose: Literal["win_back"] = PURPOSE_WIN_BACK
    lifecycle_status: LifecycleStatus
    flags: tuple[Flag, ...] = ()
    risk_reason_codes: tuple[AtRiskReason, ...] = ()
    net_orders: int = Field(ge=0)
    days_since_last_order: int | None = Field(default=None, ge=0)
    rfm: RfmFacts | None = None
    purchased_products: tuple[PurchasedProductFacts, ...] = Field(
        default=(),
        max_length=MAX_FACT_PRODUCTS,
    )


class InsightFacts(_StrictModel):
    """Facts for the M8 customer-insight endpoint.

    Contains the deterministic Phase 1 profile only: lifecycle, flags,
    at-risk context, RFM, order counts, relative recency and verified money in
    the primary currency. It deliberately excludes customer and order
    identifiers, names, contact data, product names and absolute timestamps.
    """

    customer_type: CustomerType
    lifecycle_status: LifecycleStatus
    flags: tuple[Flag, ...] = ()
    risk_level: RiskLevel | None = None
    risk_reason_codes: tuple[AtRiskReason, ...] = ()
    rfm: RfmFacts | None = None
    net_orders: int = Field(ge=0)
    sales_order_count: int = Field(ge=0)
    days_since_last_order: int | None = Field(default=None, ge=0)
    avg_days_between_orders: Decimal | None = Field(default=None, ge=0)
    primary_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    gross_sales: Decimal | None = None
    refunded_amount: Decimal | None = None
    net_revenue: Decimal | None = None
    refund_rate: Decimal | None = Field(default=None, ge=0)
    cancelled_order_count: int = Field(ge=0)
    fully_refunded_order_count: int = Field(ge=0)
    partially_refunded_order_count: int = Field(ge=0)
    data_warnings: tuple[str, ...] = Field(default=(), max_length=8)


FactsPayload = OrderFollowUpFacts | OrderIssueSupportFacts | WinBackFacts


# --------------------------------------------------------------------------- #
# Serialization and defence-in-depth scanning
# --------------------------------------------------------------------------- #


def assert_facts_safe(
    facts: BaseModel,
    *,
    sensitive_values: Iterable[str] = (),
) -> str:
    """Validate a facts model and return deterministic JSON.

    The payload is dumped in Python mode so Decimal/date values are not turned
    into strings and scanned as if they were free text. Only string values are
    scanned for PII and known personal values.
    """
    if not isinstance(facts, BaseModel):
        raise TypeError("facts must be a Pydantic model")

    payload = facts.model_dump()
    assert_no_forbidden_keys(payload)

    values = tuple(sensitive_values)
    for text in _iter_string_values(payload):
        if scan_text_for_pii(text):
            raise PIILeakError(
                "facts contain personally identifiable information"
            )
        assert_no_known_values(text, values)

    return json.dumps(
        facts.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def serialize_facts(
    facts: BaseModel,
    *,
    sensitive_values: Iterable[str] = (),
) -> str:
    """Return the exact JSON string a later milestone may send to Gemini."""
    return assert_facts_safe(facts, sensitive_values=sensitive_values)


# --------------------------------------------------------------------------- #
# Builder helpers
# --------------------------------------------------------------------------- #


def _merge_sensitive_values(
    *groups: Iterable[str],
) -> tuple[str, ...]:
    merged: set[str] = set()
    for group in groups:
        for raw in group:
            _add_sensitive_value(merged, raw)
    return tuple(sorted(merged, key=lambda value: (value.casefold(), value)))


def _require_aware_as_of(as_of: object) -> None:
    if not isinstance(as_of, datetime):
        raise FactsValidationError("as_of must be a datetime")
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise FactsValidationError("as_of must be timezone-aware")


def _customer_type(customer: "Customer") -> CustomerType:
    value = getattr(customer, "customer_type", None)
    if value not in ("registered", "guest"):
        raise FactsValidationError(
            "customer_type must be 'registered' or 'guest'"
        )
    return cast(CustomerType, value)


def _require_order_owner(customer: "Customer", order: "Order") -> None:
    customer_id = getattr(customer, "id", None)
    if customer_id is None or getattr(order, "customer_id", None) != customer_id:
        raise FactsValidationError("order does not belong to the customer")


def _order_status(order: "Order") -> OrderStatus:
    status = getattr(order, "status", None)
    if not isinstance(status, str) or status not in DRAFTABLE_ORDER_STATUSES:
        raise FactsValidationError("order status is not draftable")
    return cast(OrderStatus, status)


def _order_items(order: "Order") -> tuple["OrderItem", ...]:
    items = getattr(order, "items", ())
    if items is None:
        return ()
    return tuple(items)


def _item_quantity(item: object) -> int:
    quantity = getattr(item, "quantity", None)
    if (
        isinstance(quantity, bool)
        or not isinstance(quantity, int)
        or quantity < 1
    ):
        raise FactsValidationError(
            "order item quantity must be a positive integer"
        )
    return quantity


def _item_count(items: Sequence[object]) -> int:
    total = 0
    for item in items:
        total += _item_quantity(item)
    return total


def _safe_item_names(
    items: Sequence[object],
    sensitive_values: Sequence[str],
) -> tuple[ItemFacts, ...]:
    names: list[str] = []
    seen: set[str] = set()
    for item in items:
        cleaned = clean_product_name(
            getattr(item, "name", None),
            sensitive_values=sensitive_values,
        )
        if cleaned is None:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        names.append(cleaned)

    names.sort(key=lambda value: (value.casefold(), value))
    return tuple(ItemFacts(name=name) for name in names[:MAX_FACT_ITEMS])


def _safe_purchased_products(
    items: Sequence[object],
    sensitive_values: Sequence[str],
) -> tuple[PurchasedProductFacts, ...]:
    aggregated: dict[str, tuple[str, int]] = {}
    for item in items:
        quantity = _item_quantity(item)
        cleaned = clean_product_name(
            getattr(item, "name", None),
            sensitive_values=sensitive_values,
        )
        if cleaned is None:
            continue

        key = cleaned.casefold()
        existing = aggregated.get(key)
        if existing is None:
            aggregated[key] = (cleaned, quantity)
        else:
            display_name, units = existing
            aggregated[key] = (
                min(display_name, cleaned),
                units + quantity,
            )

    ordered = sorted(
        aggregated.values(),
        key=lambda entry: (-entry[1], entry[0].casefold(), entry[0]),
    )
    return tuple(
        PurchasedProductFacts(name=name, units=units)
        for name, units in ordered[:MAX_FACT_PRODUCTS]
    )


def _rfm_facts(segment: "CustomerSegment") -> RfmFacts | None:
    rfm = getattr(segment, "rfm", None)
    if rfm is None:
        return None

    components = (
        getattr(rfm, "recency", None),
        getattr(rfm, "frequency", None),
        getattr(rfm, "monetary", None),
    )
    for value in components:
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        if value < 1 or value > 5:
            return None

    recency = cast(int, components[0])
    frequency = cast(int, components[1])
    monetary = cast(int, components[2])
    return RfmFacts(
        recency=recency,
        frequency=frequency,
        monetary=monetary,
        total=recency + frequency + monetary,
    )


def _order_days(order: "Order", as_of: datetime) -> int:
    created_at = getattr(order, "woo_created_at", None)
    try:
        days = days_since_last_order(created_at, as_of)
    except ValueError as exc:
        raise FactsValidationError(str(exc)) from exc
    if days is None:
        raise FactsValidationError("order has no creation time")
    return days


def _refund_state(order: "Order") -> RefundState:
    state = getattr(order, "refund_state", None)
    if state in ("none", "partial", "full"):
        return cast(RefundState, state)

    refunded = getattr(order, "refunded_total", None)
    total = getattr(order, "total", None)
    if not isinstance(refunded, Decimal) or not isinstance(total, Decimal):
        raise FactsValidationError("refund data is unavailable")
    if refunded < 0 or total < 0 or refunded > total:
        raise FactsValidationError("refund data is inconsistent")
    if refunded == 0:
        return "none"
    if refunded == total:
        return "full"
    return "partial"


def _refund_facts(order: "Order") -> tuple[Decimal, RefundState, str]:
    amount = getattr(order, "refunded_total", None)
    if not isinstance(amount, Decimal) or amount < 0:
        raise FactsValidationError("refund amount is unavailable")

    currency = getattr(order, "currency", None)
    if not isinstance(currency, str) or _CURRENCY_RE.fullmatch(currency) is None:
        raise FactsValidationError("order currency is unavailable")

    return amount, _refund_state(order), currency


def _validate_tone(tone: str) -> None:
    if tone not in TONES:
        raise FactsValidationError("tone must be one of the approved values")


def _validate_issue_type(issue_type: str) -> None:
    if issue_type not in ISSUE_TYPES:
        raise FactsValidationError(
            "issue_type must be one of the approved values"
        )


def _require_segment_owner(
    customer: "Customer",
    segment: "CustomerSegment",
) -> None:
    customer_id = getattr(customer, "id", None)
    if customer_id is None or getattr(segment, "customer_id", None) != customer_id:
        raise FactsValidationError("segment does not belong to the customer")


# --------------------------------------------------------------------------- #
# Public builders
# --------------------------------------------------------------------------- #


def build_order_follow_up_facts(
    *,
    customer: "Customer",
    order: "Order",
    as_of: datetime,
    tone: str = DEFAULT_TONE,
    sensitive_values: Sequence[str] = (),
) -> OrderFollowUpFacts:
    """Build strict facts for ``order_follow_up``."""
    _require_aware_as_of(as_of)
    _validate_tone(tone)
    customer_type = _customer_type(customer)
    _require_order_owner(customer, order)

    sensitive = _merge_sensitive_values(
        collect_sensitive_values(customer, order),
        sensitive_values,
    )
    items = _order_items(order)
    facts = OrderFollowUpFacts(
        tone=tone,
        customer_type=customer_type,
        order_status=_order_status(order),
        days_since_order=_order_days(order, as_of),
        item_count=_item_count(items),
        items=_safe_item_names(items, sensitive),
    )
    assert_facts_safe(facts, sensitive_values=sensitive)
    return facts


def build_order_issue_support_facts(
    *,
    customer: "Customer",
    order: "Order",
    issue_type: str,
    as_of: datetime,
    tone: str = DEFAULT_TONE,
    sensitive_values: Sequence[str] = (),
) -> OrderIssueSupportFacts:
    """Build strict facts for ``order_issue_support``."""
    _require_aware_as_of(as_of)
    _validate_tone(tone)
    _validate_issue_type(issue_type)
    customer_type = _customer_type(customer)
    _require_order_owner(customer, order)

    sensitive = _merge_sensitive_values(
        collect_sensitive_values(customer, order),
        sensitive_values,
    )
    items = _order_items(order)

    refund_amount: Decimal | None = None
    refund_state: RefundState | None = None
    currency: str | None = None
    if issue_type == ISSUE_TYPE_REFUND_STATUS:
        refund_amount, refund_state, currency = _refund_facts(order)

    facts = OrderIssueSupportFacts(
        tone=tone,
        customer_type=customer_type,
        order_status=_order_status(order),
        days_since_order=_order_days(order, as_of),
        item_count=_item_count(items),
        items=_safe_item_names(items, sensitive),
        issue_type=cast(IssueType, issue_type),
        refund_amount=refund_amount,
        refund_state=refund_state,
        currency=currency,
    )
    assert_facts_safe(facts, sensitive_values=sensitive)
    return facts


def build_win_back_facts(
    *,
    customer: "Customer",
    segment: "CustomerSegment",
    as_of: datetime,
    tone: str = DEFAULT_TONE,
    purchased_items: Sequence["OrderItem"] = (),
    sensitive_values: Sequence[str] = (),
) -> WinBackFacts:
    """Build strict facts for ``win_back``; guests are never supported."""
    _require_aware_as_of(as_of)
    _validate_tone(tone)
    customer_type = _customer_type(customer)
    if customer_type != "registered":
        raise FactsValidationError(
            "win_back facts are not available for guest customers"
        )
    _require_segment_owner(customer, segment)

    rejection = win_back_rejection_reason(
        lifecycle_status=segment.lifecycle_status,
        flags=segment.flags,
    )
    if rejection is not None:
        raise FactsValidationError(
            "customer is not eligible for win_back facts"
        )

    sensitive = _merge_sensitive_values(
        collect_sensitive_values(customer),
        sensitive_values,
    )
    facts = WinBackFacts(
        tone=tone,
        customer_type=customer_type,
        lifecycle_status=segment.lifecycle_status,
        flags=tuple(segment.flags),
        risk_reason_codes=tuple(segment.at_risk_reasons),
        net_orders=segment.net_orders,
        days_since_last_order=segment.days_since_last_order,
        rfm=_rfm_facts(segment),
        purchased_products=_safe_purchased_products(
            purchased_items,
            sensitive,
        ),
    )
    assert_facts_safe(facts, sensitive_values=sensitive)
    return facts


def build_insight_facts(
    *,
    customer: "Customer",
    segment: "CustomerSegment",
    sensitive_values: Sequence[str] = (),
) -> InsightFacts:
    """Build strict, PII-free facts for the M8 customer insight.

    The Phase 1 segment supplies every business figure; this builder only
    maps it and adds the persisted customer type. Guests are supported: the
    insight narrative is allowed for them, while the M2 eligibility service
    separately blocks guest win-back actions.
    """

    customer_type = _customer_type(customer)
    _require_segment_owner(customer, segment)

    sensitive = _merge_sensitive_values(
        collect_sensitive_values(customer),
        sensitive_values,
    )
    facts = InsightFacts(
        customer_type=customer_type,
        lifecycle_status=segment.lifecycle_status,
        flags=tuple(segment.flags),
        risk_level=segment.risk_level,
        risk_reason_codes=tuple(segment.at_risk_reasons),
        rfm=_rfm_facts(segment),
        net_orders=segment.net_orders,
        sales_order_count=segment.sales_order_count,
        days_since_last_order=segment.days_since_last_order,
        avg_days_between_orders=segment.avg_days_between_orders,
        primary_currency=segment.primary_currency,
        gross_sales=segment.gross_sales,
        refunded_amount=segment.refunded_amount,
        net_revenue=segment.net_revenue,
        refund_rate=segment.refund_rate,
        cancelled_order_count=segment.cancelled_order_count,
        fully_refunded_order_count=segment.fully_refunded_order_count,
        partially_refunded_order_count=(
            segment.partially_refunded_order_count
        ),
        data_warnings=tuple(segment.data_warnings),
    )
    assert_facts_safe(facts, sensitive_values=sensitive)
    return facts


def build_facts(
    *,
    purpose: str,
    customer: "Customer",
    as_of: datetime,
    tone: str = DEFAULT_TONE,
    order: "Order | None" = None,
    segment: "CustomerSegment | None" = None,
    issue_type: str | None = None,
    purchased_items: Sequence["OrderItem"] = (),
    sensitive_values: Sequence[str] = (),
) -> FactsPayload:
    """Dispatch to the approved builder for ``purpose``."""
    if purpose not in PURPOSES:
        raise FactsValidationError("unsupported purpose")

    if purpose == PURPOSE_ORDER_FOLLOW_UP:
        if order is None:
            raise FactsValidationError(
                "order_follow_up facts require an order"
            )
        if issue_type is not None:
            raise FactsValidationError(
                "order_follow_up does not use an issue type"
            )
        return build_order_follow_up_facts(
            customer=customer,
            order=order,
            as_of=as_of,
            tone=tone,
            sensitive_values=sensitive_values,
        )

    if purpose == PURPOSE_ORDER_ISSUE_SUPPORT:
        if order is None:
            raise FactsValidationError(
                "order_issue_support facts require an order"
            )
        if issue_type is None:
            raise FactsValidationError(
                "order_issue_support requires an issue type"
            )
        return build_order_issue_support_facts(
            customer=customer,
            order=order,
            issue_type=issue_type,
            as_of=as_of,
            tone=tone,
            sensitive_values=sensitive_values,
        )

    if order is not None:
        raise FactsValidationError(
            "win_back facts must not carry order context"
        )
    if issue_type is not None:
        raise FactsValidationError(
            "win_back facts must not carry an issue type"
        )
    if segment is None:
        raise FactsValidationError("win_back facts require a segment")
    return build_win_back_facts(
        customer=customer,
        segment=segment,
        as_of=as_of,
        tone=tone,
        purchased_items=purchased_items,
        sensitive_values=sensitive_values,
    )
