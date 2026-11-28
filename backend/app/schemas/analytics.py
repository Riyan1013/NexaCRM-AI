"""Response schemas for the Analytics API, mapped from read-only views."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CustomerMetricsOut(BaseModel):
    """Row of ``v_customer_metrics`` for one customer and currency."""

    model_config = ConfigDict(from_attributes=True)

    customer_id: UUID = Field(description="Internal customer identifier.")
    currency: str = Field(description="Currency the metrics are reported in.")
    sales_order_count: int = Field(
        description="Number of sales orders in this currency."
    )
    gross_sales: Decimal = Field(
        description="Gross sales amount, in the metric currency."
    )
    refunded_amount: Decimal = Field(
        description="Refunded amount, in the metric currency."
    )
    net_revenue: Decimal = Field(
        description="Net revenue, in the metric currency."
    )
    fully_refunded_order_count: int = Field(
        description="Number of fully refunded orders in this currency."
    )
    partially_refunded_order_count: int = Field(
        description="Number of partially refunded orders in this currency."
    )
    avg_net_order_value: Decimal | None = Field(
        description="Average net order value; null before any sales."
    )
    first_order_at: datetime | None = Field(
        description="First order time; null before any sales."
    )
    last_order_at: datetime | None = Field(
        description="Most recent order time; null before any sales."
    )
    cancelled_order_count: int = Field(
        description="Number of cancelled orders in this currency."
    )


class DailySalesOut(BaseModel):
    """Row of ``v_daily_sales`` for one UTC day and currency."""

    model_config = ConfigDict(from_attributes=True)

    order_date_utc: date = Field(description="Sales day, in UTC.")
    currency: str = Field(description="Currency the metrics are reported in.")
    sales_order_count: int = Field(
        description="Number of sales orders on this day."
    )
    gross_sales: Decimal = Field(
        description="Gross sales amount, in the metric currency."
    )
    refunded_amount: Decimal = Field(
        description="Refunded amount, in the metric currency."
    )
    net_revenue: Decimal = Field(
        description="Net revenue, in the metric currency."
    )
    fully_refunded_order_count: int = Field(
        description="Number of fully refunded orders on this day."
    )
    partially_refunded_order_count: int = Field(
        description="Number of partially refunded orders on this day."
    )


class ProductSalesOut(BaseModel):
    """Row of ``v_product_sales`` for one WooCommerce product and currency."""

    model_config = ConfigDict(from_attributes=True)

    woo_product_id: int = Field(description="WooCommerce product identifier.")
    currency: str = Field(description="Currency the metrics are reported in.")
    product_name: str = Field(
        description="Product name captured at purchase time."
    )
    order_count: int = Field(
        description="Number of orders containing the product."
    )
    units_ordered: int = Field(description="Total units ordered.")
    gross_line_sales: Decimal = Field(
        description="Gross line sales, in the metric currency."
    )
    units_in_fully_refunded_orders: int = Field(
        description="Units ordered within fully refunded orders."
    )
    line_sales_in_fully_refunded_orders: Decimal = Field(
        description="Line sales within fully refunded orders."
    )
    net_line_sales_excl_full_refunds: Decimal = Field(
        description="Line sales excluding fully refunded orders."
    )
    partially_refunded_order_count: int = Field(
        description="Number of partially refunded orders containing the product."
    )
    line_sales_in_partially_refunded_orders: Decimal = Field(
        description="Line sales within partially refunded orders."
    )


class GuestLinkCandidateOut(BaseModel):
    """Row of ``v_guest_link_candidates`` pending human review."""

    model_config = ConfigDict(from_attributes=True)

    guest_customer_id: UUID = Field(
        description="Internal identifier of the guest customer."
    )
    registered_customer_id: UUID = Field(
        description="Internal identifier of the registered customer."
    )
    registered_woo_customer_id: int = Field(
        description="WooCommerce identifier of the registered customer."
    )
    match_basis: str = Field(
        description="Basis on which the candidate match was suggested."
    )
    guest_order_count: int = Field(
        description="Number of orders placed under the guest profile."
    )
