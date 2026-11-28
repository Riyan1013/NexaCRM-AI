"""Response schemas for the Order API."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class OrderItemOut(BaseModel):
    """Immutable purchase line item included in an order detail."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Internal order item identifier.")
    woo_item_id: int = Field(description="WooCommerce line item identifier.")
    product_id: UUID | None = Field(
        description="Internal product identifier; null when not resolvable."
    )
    woo_product_id: int | None = Field(
        description="WooCommerce product identifier of the line item."
    )
    woo_variation_id: int | None = Field(
        description="WooCommerce variation identifier, when applicable."
    )
    sku: str | None = Field(description="Stock keeping unit at purchase time.")
    name: str = Field(description="Product name captured at purchase time.")
    quantity: int = Field(description="Number of units purchased.")
    unit_price: Decimal = Field(description="Unit price at purchase time.")
    line_subtotal: Decimal = Field(
        description="Line subtotal before discounts, in order currency."
    )
    line_total: Decimal = Field(
        description="Line total after discounts, in order currency."
    )
    line_tax: Decimal = Field(description="Line tax amount.")


class OrderSummary(BaseModel):
    """Order fields returned in listings."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Internal order identifier.")
    woo_order_id: int = Field(description="WooCommerce order identifier.")
    order_number: str = Field(description="Human-facing order number.")
    customer_id: UUID | None = Field(
        description="Internal customer identifier; null for unmatched guests."
    )
    woo_customer_id: int | None = Field(
        description="WooCommerce customer identifier; null for guest checkouts."
    )
    status: str = Field(
        description="Order status, for example processing or completed."
    )
    currency: str = Field(description="Three-letter currency code.")
    total: Decimal = Field(description="Order total, in order currency.")
    refunded_total: Decimal = Field(
        description="Refunded amount, in order currency."
    )
    net_total: Decimal | None = Field(
        description=(
            "Order total minus refunds, in order currency; "
            "database-generated."
        )
    )
    refund_state: Literal["none", "partial", "full"] | None = Field(
        description="Database-generated refund classification."
    )
    billing_first_name: str | None = Field(
        description="Billing first name captured at purchase time."
    )
    billing_last_name: str | None = Field(
        description="Billing last name captured at purchase time."
    )
    woo_created_at: datetime = Field(
        description="Order creation time reported by WooCommerce."
    )
    paid_at: datetime | None = Field(description="Payment time.")


class OrderDetail(OrderSummary):
    """Complete order with totals, billing snapshot, and line items."""

    total_tax: Decimal = Field(description="Order tax amount.")
    shipping_total: Decimal = Field(description="Order shipping amount.")
    discount_total: Decimal = Field(description="Order discount amount.")
    payment_method: str | None = Field(
        description="Payment method identifier reported by WooCommerce."
    )
    payment_method_title: str | None = Field(
        description="Human-facing payment method name."
    )
    billing_company: str | None = Field(description="Billing company.")
    billing_email: str | None = Field(description="Billing email address.")
    billing_phone: str | None = Field(description="Billing phone number.")
    billing_address_1: str | None = Field(description="Billing address line 1.")
    billing_address_2: str | None = Field(description="Billing address line 2.")
    billing_city: str | None = Field(description="Billing city.")
    billing_state: str | None = Field(description="Billing state or region.")
    billing_postcode: str | None = Field(description="Billing postal code.")
    billing_country: str | None = Field(description="Billing country.")
    shipping_address: dict[str, Any] | None = Field(
        description="Shipping address snapshot."
    )
    completed_at: datetime | None = Field(description="Order completion time.")
    woo_modified_at: datetime | None = Field(
        description="Order modification time reported by WooCommerce."
    )
    synced_at: datetime | None = Field(
        description="When the order was last synchronized."
    )
    created_at: datetime = Field(description="Row creation time.")
    updated_at: datetime = Field(description="Row update time.")
    items: list[OrderItemOut] = Field(description="Order line items.")
