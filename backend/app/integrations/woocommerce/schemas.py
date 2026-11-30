"""Pydantic v2 models for WooCommerce REST API v3 payloads and client results.

Design notes
------------
* **Tolerant on input.** Unknown fields are ignored (WooCommerce plugins add many).
  Blank strings become ``None``; money arrives as strings (``"1720.00"``) and is
  parsed to ``Decimal`` (never ``float``); ``*_gmt`` timestamps arrive *without* a
  timezone suffix and are interpreted as UTC.
* **Raw, not mapped.** These models describe what WooCommerce sends. Mapping into
  NexaCRM tables (for example Woo ``customer_id == 0`` -> guest, ``variation_id == 0``
  -> ``NULL``) belongs to the synchronization layer, not here.
* **PII-safe ``repr``.** Customer-identifying fields are excluded from ``repr``
  so that accidentally logging a model does not leak personal data.
* Only the fields NexaCRM needs are declared; everything else is ignored.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Any, Generic, TypeVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

# --------------------------------------------------------------------------- #
# Input normalisation helpers
# --------------------------------------------------------------------------- #


def _blank_to_none(value: Any) -> Any:
    """Treat empty / whitespace-only strings as missing."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _blank_to_zero(value: Any) -> Any:
    """Treat empty / missing money amounts as zero (non-essential order amounts)."""
    value = _blank_to_none(value)
    return Decimal("0") if value is None else value


def _null_to_empty_dict(value: Any) -> Any:
    return {} if value is None else value


def _null_to_empty_list(value: Any) -> Any:
    return [] if value is None else value


def _to_utc(value: Any) -> Any:
    """Parse a WooCommerce ``*_gmt`` timestamp and return an aware UTC datetime.

    WooCommerce sends e.g. ``"2026-11-20T10:00:00"`` (no offset) for ``*_gmt`` fields.
    A value without a timezone is therefore interpreted as UTC.
    """
    value = _blank_to_none(value)
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip())
        except ValueError:
            raise ValueError("not a valid ISO 8601 datetime") from None
    if not isinstance(value, datetime):
        raise ValueError("not a valid ISO 8601 datetime")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


OptionalStr = Annotated[str | None, BeforeValidator(_blank_to_none)]
Money = Annotated[Decimal, Field(allow_inf_nan=False)]
MoneyOrZero = Annotated[Decimal, BeforeValidator(_blank_to_zero), Field(allow_inf_nan=False)]
# The finite-number guard must wrap only the Decimal branch, not ``None``.
OptionalMoney = Annotated[Money | None, BeforeValidator(_blank_to_none)]
UtcDatetime = Annotated[datetime | None, BeforeValidator(_to_utc)]


class WooModel(BaseModel):
    """Base model: ignore unknown fields, immutable after validation."""

    model_config = ConfigDict(extra="ignore", frozen=True)


# --------------------------------------------------------------------------- #
# Shared building blocks
# --------------------------------------------------------------------------- #


class WooAddress(WooModel):
    """A billing or shipping address block. Every field is personal data."""

    first_name: OptionalStr = Field(default=None, repr=False)
    last_name: OptionalStr = Field(default=None, repr=False)
    company: OptionalStr = Field(default=None, repr=False)
    address_1: OptionalStr = Field(default=None, repr=False)
    address_2: OptionalStr = Field(default=None, repr=False)
    city: OptionalStr = Field(default=None, repr=False)
    state: OptionalStr = Field(default=None, repr=False)
    postcode: OptionalStr = Field(default=None, repr=False)
    country: OptionalStr = Field(default=None, repr=False)
    email: OptionalStr = Field(default=None, repr=False)
    phone: OptionalStr = Field(default=None, repr=False)


_Address = Annotated[WooAddress, BeforeValidator(_null_to_empty_dict)]


class WooCategoryRef(WooModel):
    id: int
    name: OptionalStr = None
    slug: OptionalStr = None


class WooImage(WooModel):
    id: int | None = None
    src: OptionalStr = None


# --------------------------------------------------------------------------- #
# Products
# --------------------------------------------------------------------------- #


class WooProduct(WooModel):
    """``GET /products`` item (parent products; variations are not modelled)."""

    id: int = Field(gt=0)
    name: str = ""
    slug: OptionalStr = None
    sku: OptionalStr = None
    type: OptionalStr = None  # simple | variable | grouped | external
    status: OptionalStr = None  # publish | draft | pending | private | trash
    regular_price: OptionalMoney = None
    price: OptionalMoney = None
    sale_price: OptionalMoney = None
    stock_status: OptionalStr = None
    stock_quantity: int | None = None
    categories: Annotated[list[WooCategoryRef], BeforeValidator(_null_to_empty_list)] = Field(
        default_factory=list
    )
    images: Annotated[list[WooImage], BeforeValidator(_null_to_empty_list)] = Field(
        default_factory=list
    )
    date_created_gmt: UtcDatetime = None
    date_modified_gmt: UtcDatetime = None


# --------------------------------------------------------------------------- #
# Customers
# --------------------------------------------------------------------------- #


class WooCustomer(WooModel):
    """``GET /customers`` item (registered accounts only; guests are not listed)."""

    id: int = Field(gt=0)
    email: OptionalStr = Field(default=None, repr=False)
    first_name: OptionalStr = Field(default=None, repr=False)
    last_name: OptionalStr = Field(default=None, repr=False)
    username: OptionalStr = Field(default=None, repr=False)
    role: OptionalStr = None
    billing: _Address = Field(default_factory=WooAddress, repr=False)
    shipping: _Address = Field(default_factory=WooAddress, repr=False)
    is_paying_customer: bool = False
    date_created_gmt: UtcDatetime = None
    date_modified_gmt: UtcDatetime = None


# --------------------------------------------------------------------------- #
# Orders
# --------------------------------------------------------------------------- #


class WooOrderLineItem(WooModel):
    """One entry of an order's ``line_items``."""

    id: int = Field(gt=0)
    name: str = ""
    product_id: int = Field(default=0, ge=0)  # 0 when the product no longer exists
    variation_id: int = Field(default=0, ge=0)  # 0 when not a variation
    quantity: int = Field(default=0, ge=0)
    sku: OptionalStr = None
    price: MoneyOrZero = Decimal("0")  # unit price; WooCommerce sends a JSON number
    subtotal: MoneyOrZero = Decimal("0")  # before discounts, ex tax
    total: MoneyOrZero = Decimal("0")  # after discounts, ex tax
    total_tax: MoneyOrZero = Decimal("0")


class WooOrderRefund(WooModel):
    """One entry of an order's ``refunds``. WooCommerce reports ``total`` as negative."""

    id: int = Field(gt=0)
    reason: OptionalStr = Field(default=None, repr=False)
    total: Money


class WooOrder(WooModel):
    """``GET /orders`` item."""

    id: int = Field(gt=0)
    number: OptionalStr = None
    status: str
    currency: str
    customer_id: int = Field(default=0, ge=0)  # 0 = guest checkout
    total: Money
    total_tax: MoneyOrZero = Decimal("0")
    shipping_total: MoneyOrZero = Decimal("0")
    discount_total: MoneyOrZero = Decimal("0")
    payment_method: OptionalStr = None
    payment_method_title: OptionalStr = None
    billing: _Address = Field(default_factory=WooAddress, repr=False)
    shipping: _Address = Field(default_factory=WooAddress, repr=False)
    line_items: Annotated[list[WooOrderLineItem], BeforeValidator(_null_to_empty_list)] = Field(
        default_factory=list
    )
    refunds: Annotated[list[WooOrderRefund], BeforeValidator(_null_to_empty_list)] = Field(
        default_factory=list
    )
    date_created_gmt: UtcDatetime = None
    date_modified_gmt: UtcDatetime = None
    date_paid_gmt: UtcDatetime = None
    date_completed_gmt: UtcDatetime = None

    @property
    def refunded_total(self) -> Decimal:
        """Positive sum of all refunds on this order (WooCommerce reports them negative)."""
        return sum((abs(refund.total) for refund in self.refunds), Decimal("0"))


# --------------------------------------------------------------------------- #
# Client results
# --------------------------------------------------------------------------- #

T = TypeVar("T")


@dataclass(frozen=True)
class WooInvalidRecord:
    """A record in a page that failed validation.

    Deliberately contains **no payload values**: only the WooCommerce ID (when it
    could be read) and a list of ``"<field path>: <error type>"`` strings, so it is
    safe to log or store in ``sync_logs.error_details``.
    """

    resource: str
    woo_id: int | None
    problems: tuple[str, ...]


@dataclass(frozen=True)
class WooPage(Generic[T]):
    """One page of a WooCommerce collection."""

    items: list[T]
    invalid_records: list[WooInvalidRecord] = field(default_factory=list)
    page: int = 1
    per_page: int = 100
    #: ``X-WP-Total``: total records in the collection (``None`` if the header is missing).
    total: int | None = None
    #: ``X-WP-TotalPages`` (``None`` if the header is missing).
    total_pages: int | None = None
    #: Records WooCommerce returned on this page, valid or not.
    raw_count: int = 0

    @property
    def has_next(self) -> bool:
        if self.raw_count == 0:
            return False
        if self.total_pages is not None:
            return self.page < self.total_pages
        # Header missing: a full page suggests there may be more.
        return self.raw_count >= self.per_page


class WooSiteIndex(WooModel):
    """Subset of the public WordPress REST root index (``GET /wp-json/``)."""

    name: OptionalStr = None
    description: OptionalStr = None
    url: OptionalStr = None
    gmt_offset: Annotated[float | None, BeforeValidator(_blank_to_none)] = None
    timezone_string: OptionalStr = None
    namespaces: Annotated[list[str], BeforeValidator(_null_to_empty_list)] = Field(
        default_factory=list
    )


class StoreInfo(BaseModel):
    """Best-effort description of the connected store. Fields may be ``None``."""

    model_config = ConfigDict(frozen=True)

    store_url: str
    name: str | None = None
    description: str | None = None
    site_url: str | None = None
    timezone_string: str | None = None
    gmt_offset_hours: float | None = None
    currency: str | None = None
    #: ``True`` when the site advertises the ``wc/v3`` namespace, ``None`` if unknown.
    wc_rest_api_available: bool | None = None


class ConnectionTestResult(BaseModel):
    """Result of a successful connection test (failures raise exceptions)."""

    model_config = ConfigDict(frozen=True)

    ok: bool = True
    store_url: str
    api_base_url: str
    #: Total products reported by ``X-WP-Total`` on the probe request, if present.
    product_total: int | None = None
    elapsed_ms: float