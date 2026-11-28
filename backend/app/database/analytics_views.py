"""Read-only SQLAlchemy mappings for the NexaCRM AI analytics views.

The views are defined in ``backend/database-schema.sql`` and are owned by
PostgreSQL. These mappings exist for SELECT queries only. Do not use them to
insert, update, or delete rows, and do not create those workflows later.

Each view is mapped to a SQLAlchemy ``Table`` with ``info["readonly"] = True``
and ``info["is_view"] = True``. Composite primary keys reflect the grouping or
join keys that make each view row unique.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Column,
    Date,
    DateTime,
    Numeric,
    Table,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID

from app.database.base import Base

__all__ = [
    "CustomerMetricsView",
    "DailySalesView",
    "GuestLinkCandidateView",
    "ProductSalesView",
    "v_customer_metrics",
    "v_daily_sales",
    "v_guest_link_candidates",
    "v_product_sales",
]


class ReadOnlyView:
    """Marker mixin for ORM mappings that must only be queried."""

    __readonly__ = True


v_customer_metrics = Table(
    "v_customer_metrics",
    Base.metadata,
    Column("customer_id", PGUUID(as_uuid=True), primary_key=True),
    Column("currency", Text, primary_key=True),
    Column("sales_order_count", BigInteger, nullable=False),
    Column("gross_sales", Numeric(), nullable=False),
    Column("refunded_amount", Numeric(), nullable=False),
    Column("net_revenue", Numeric(), nullable=False),
    Column("fully_refunded_order_count", BigInteger, nullable=False),
    Column("partially_refunded_order_count", BigInteger, nullable=False),
    Column("avg_net_order_value", Numeric(), nullable=True),
    Column("first_order_at", DateTime(timezone=True), nullable=True),
    Column("last_order_at", DateTime(timezone=True), nullable=True),
    Column("cancelled_order_count", BigInteger, nullable=False),
    info={"is_view": True, "readonly": True},
)


class CustomerMetricsView(ReadOnlyView, Base):
    """Read-only mapping for ``v_customer_metrics``.

    This mapping is for SELECT queries only. Uniqueness is
    ``(customer_id, currency)`` because the view groups by the
    linked/individual customer and order currency.
    """

    __table__ = v_customer_metrics


v_daily_sales = Table(
    "v_daily_sales",
    Base.metadata,
    Column("order_date_utc", Date, primary_key=True),
    Column("currency", Text, primary_key=True),
    Column("sales_order_count", BigInteger, nullable=False),
    Column("gross_sales", Numeric(), nullable=False),
    Column("refunded_amount", Numeric(), nullable=False),
    Column("net_revenue", Numeric(), nullable=False),
    Column("fully_refunded_order_count", BigInteger, nullable=False),
    Column("partially_refunded_order_count", BigInteger, nullable=False),
    info={"is_view": True, "readonly": True},
)


class DailySalesView(ReadOnlyView, Base):
    """Read-only mapping for ``v_daily_sales``.

    This mapping is for SELECT queries only. Uniqueness is
    ``(order_date_utc, currency)``.
    """

    __table__ = v_daily_sales


v_product_sales = Table(
    "v_product_sales",
    Base.metadata,
    Column("woo_product_id", BigInteger, primary_key=True),
    Column("currency", Text, primary_key=True),
    Column("product_name", Text, nullable=False),
    Column("order_count", BigInteger, nullable=False),
    Column("units_ordered", BigInteger, nullable=False),
    Column("gross_line_sales", Numeric(), nullable=False),
    Column("units_in_fully_refunded_orders", BigInteger, nullable=False),
    Column("line_sales_in_fully_refunded_orders", Numeric(), nullable=False),
    Column("net_line_sales_excl_full_refunds", Numeric(), nullable=False),
    Column("partially_refunded_order_count", BigInteger, nullable=False),
    Column(
        "line_sales_in_partially_refunded_orders",
        Numeric(),
        nullable=False,
    ),
    info={"is_view": True, "readonly": True},
)


class ProductSalesView(ReadOnlyView, Base):
    """Read-only mapping for ``v_product_sales``.

    This mapping is for SELECT queries only. Uniqueness is
    ``(woo_product_id, currency)``.
    """

    __table__ = v_product_sales


v_guest_link_candidates = Table(
    "v_guest_link_candidates",
    Base.metadata,
    Column("guest_customer_id", PGUUID(as_uuid=True), primary_key=True),
    Column(
        "registered_customer_id",
        PGUUID(as_uuid=True),
        primary_key=True,
    ),
    Column("registered_woo_customer_id", BigInteger, nullable=False),
    Column("match_basis", Text, nullable=False),
    Column("guest_order_count", BigInteger, nullable=False),
    info={"is_view": True, "readonly": True},
)


class GuestLinkCandidateView(ReadOnlyView, Base):
    """Read-only mapping for ``v_guest_link_candidates``.

    This mapping is for SELECT queries only. Uniqueness is
    ``(guest_customer_id, registered_customer_id)``. These rows are suggestions
    for human review and must never be treated as proof of identity or used to
    merge customers automatically.
    """

    __table__ = v_guest_link_candidates
