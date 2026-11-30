"""SQLAlchemy ORM mappings for the NexaCRM AI PostgreSQL schema.

The mappings mirror ``backend/database-schema.sql``. PostgreSQL remains the
source of truth for defaults, generated columns, check constraints, triggers,
indexes, and row-level security. This module does not create or migrate any
database objects.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base

__all__ = [
    "AIInsight",
    "Base",
    "Communication",
    "Customer",
    "Order",
    "OrderItem",
    "Product",
    "SyncLog",
]


class Customer(Base):
    """WooCommerce customer or guest profile.

    ``email_normalized`` and ``guest_identity_key`` are PostgreSQL-generated
    columns and must never be assigned by application code.
    """

    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint(
            "customer_type IN ('registered', 'guest')",
            name="ck_customers_type",
        ),
        CheckConstraint(
            "(customer_type = 'registered' AND woo_customer_id IS NOT NULL) OR "
            "(customer_type = 'guest' AND woo_customer_id IS NULL)",
            name="ck_customers_type_matches_woo_id",
        ),
        CheckConstraint(
            "woo_customer_id IS NULL OR woo_customer_id > 0",
            name="ck_customers_woo_id_positive",
        ),
        CheckConstraint(
            "email IS NULL OR btrim(email) <> ''",
            name="ck_customers_email_not_blank",
        ),
        CheckConstraint(
            "customer_type <> 'guest' OR email IS NOT NULL",
            name="ck_customers_guest_email",
        ),
        CheckConstraint(
            "link_decision IS NULL OR link_decision IN ('confirmed', 'rejected')",
            name="ck_customers_link_decision",
        ),
        CheckConstraint(
            "(link_decision IS NULL AND linked_customer_id IS NULL AND "
            "link_reviewed_by IS NULL AND link_reviewed_at IS NULL) OR "
            "(link_decision = 'confirmed' AND linked_customer_id IS NOT NULL AND "
            "link_reviewed_by IS NOT NULL AND link_reviewed_at IS NOT NULL) OR "
            "(link_decision = 'rejected' AND linked_customer_id IS NULL AND "
            "link_reviewed_by IS NOT NULL AND link_reviewed_at IS NOT NULL)",
            name="ck_customers_link_state",
        ),
        CheckConstraint(
            "customer_type = 'guest' OR (linked_customer_id IS NULL AND "
            "link_decision IS NULL AND link_reviewed_by IS NULL AND "
            "link_reviewed_at IS NULL)",
            name="ck_customers_only_guests_can_be_linked",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    woo_customer_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    customer_type: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'guest'::text"),
    )
    email: Mapped[str | None] = mapped_column(Text)
    email_normalized: Mapped[str | None] = mapped_column(
        Text,
        Computed("lower(btrim(email))", persisted=True),
    )
    guest_identity_key: Mapped[str | None] = mapped_column(
        Text,
        Computed(
            "CASE WHEN customer_type = 'guest' "
            "THEN make_guest_identity_key(email, first_name, last_name) END",
            persisted=True,
        ),
    )

    # WooCommerce-owned profile fields; synchronization may refresh these.
    first_name: Mapped[str | None] = mapped_column(Text)
    last_name: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text)
    company: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(Text)
    postcode: Mapped[str | None] = mapped_column(Text)
    billing_address: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    shipping_address: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    is_paying_customer: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    woo_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    woo_modified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    raw_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    # NexaCRM-owned fields; WooCommerce synchronization must not overwrite them.
    notes: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        nullable=False,
        server_default=text("'{}'::text[]"),
    )
    email_opt_out: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )

    # Reviewed guest -> registered customer relationship.
    linked_customer_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="RESTRICT"),
    )
    link_decision: Mapped[str | None] = mapped_column(Text)
    # FK to auth.users is added by the schema only when Supabase Auth exists.
    link_reviewed_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    link_reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    linked_customer: Mapped[Customer | None] = relationship(
        back_populates="linked_guests",
        foreign_keys=[linked_customer_id],
        remote_side=[id],
    )
    linked_guests: Mapped[list[Customer]] = relationship(
        back_populates="linked_customer",
        foreign_keys=[linked_customer_id],
        passive_deletes=True,
    )
    orders: Mapped[list[Order]] = relationship(
        back_populates="customer",
        foreign_keys="Order.customer_id",
    )
    ai_insights: Mapped[list[AIInsight]] = relationship(
        back_populates="customer",
        foreign_keys="AIInsight.customer_id",
    )
    communications: Mapped[list[Communication]] = relationship(
        back_populates="customer",
        foreign_keys="Communication.customer_id",
        passive_deletes=True,
    )


class Product(Base):
    """WooCommerce product snapshot."""

    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint(
            "woo_product_id > 0",
            name="ck_products_woo_id_positive",
        ),
        CheckConstraint(
            "(regular_price IS NULL OR regular_price >= 0) AND "
            "(price IS NULL OR price >= 0)",
            name="ck_products_prices_non_negative",
        ),
        CheckConstraint(
            "stock_quantity IS NULL OR stock_quantity >= -1000000",
            name="ck_products_stock_quantity",
        ),
        CheckConstraint(
            "jsonb_typeof(categories) = 'array'",
            name="ck_products_categories_array",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    woo_product_id: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        unique=True,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    slug: Mapped[str | None] = mapped_column(Text)
    sku: Mapped[str | None] = mapped_column(Text)
    product_type: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'publish'::text"),
    )
    regular_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    stock_status: Mapped[str | None] = mapped_column(Text)
    stock_quantity: Mapped[int | None] = mapped_column(Integer)
    categories: Mapped[list[Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    image_url: Mapped[str | None] = mapped_column(Text)
    woo_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    woo_modified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    raw_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    order_items: Mapped[list[OrderItem]] = relationship(
        back_populates="product",
        foreign_keys="OrderItem.product_id",
    )


class Order(Base):
    """WooCommerce order snapshot with immutable billing and refund totals.

    ``net_total``, ``refund_state``, ``billing_email_normalized``, and
    ``billing_guest_key`` are PostgreSQL-generated columns.
    """

    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(
            "woo_order_id > 0",
            name="ck_orders_woo_id_positive",
        ),
        CheckConstraint(
            "woo_customer_id IS NULL OR woo_customer_id > 0",
            name="ck_orders_woo_customer_positive",
        ),
        CheckConstraint(
            "currency ~ '^[A-Z]{3}$'",
            name="ck_orders_currency",
        ),
        CheckConstraint(
            "billing_email IS NULL OR btrim(billing_email) <> ''",
            name="ck_orders_billing_email_not_blank",
        ),
        CheckConstraint("total >= 0", name="ck_orders_total_non_negative"),
        CheckConstraint(
            "total_tax >= 0",
            name="ck_orders_total_tax_non_negative",
        ),
        CheckConstraint(
            "shipping_total >= 0",
            name="ck_orders_shipping_non_negative",
        ),
        CheckConstraint(
            "discount_total >= 0",
            name="ck_orders_discount_non_negative",
        ),
        CheckConstraint(
            "refunded_total >= 0",
            name="ck_orders_refund_non_negative",
        ),
        CheckConstraint(
            "refunded_total <= total",
            name="ck_orders_refund_not_above_total",
        ),
        CheckConstraint(
            "status <> 'refunded' OR refunded_total = total",
            name="ck_orders_refunded_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    woo_order_id: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        unique=True,
    )
    order_number: Mapped[str] = mapped_column(Text, nullable=False)

    customer_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="SET NULL"),
    )
    woo_customer_id: Mapped[int | None] = mapped_column(BigInteger)

    status: Mapped[str] = mapped_column(Text, nullable=False)
    currency: Mapped[str] = mapped_column(Text, nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    total_tax: Mapped[Decimal] = mapped_column(
        Numeric(14, 4),
        nullable=False,
        server_default=text("0"),
    )
    shipping_total: Mapped[Decimal] = mapped_column(
        Numeric(14, 4),
        nullable=False,
        server_default=text("0"),
    )
    discount_total: Mapped[Decimal] = mapped_column(
        Numeric(14, 4),
        nullable=False,
        server_default=text("0"),
    )
    refunded_total: Mapped[Decimal] = mapped_column(
        Numeric(14, 4),
        nullable=False,
        server_default=text("0"),
    )

    net_total: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 4),
        Computed("total - refunded_total", persisted=True),
    )
    refund_state: Mapped[str | None] = mapped_column(
        Text,
        Computed(
            "CASE WHEN refunded_total = 0 THEN 'none' "
            "WHEN refunded_total = total THEN 'full' "
            "ELSE 'partial' END",
            persisted=True,
        ),
    )

    payment_method: Mapped[str | None] = mapped_column(Text)
    payment_method_title: Mapped[str | None] = mapped_column(Text)

    # Immutable billing snapshot captured at purchase time.
    billing_first_name: Mapped[str | None] = mapped_column(Text)
    billing_last_name: Mapped[str | None] = mapped_column(Text)
    billing_company: Mapped[str | None] = mapped_column(Text)
    billing_email: Mapped[str | None] = mapped_column(Text)
    billing_email_normalized: Mapped[str | None] = mapped_column(
        Text,
        Computed("lower(btrim(billing_email))", persisted=True),
    )
    billing_guest_key: Mapped[str | None] = mapped_column(
        Text,
        Computed(
            "make_guest_identity_key("
            "billing_email, billing_first_name, billing_last_name)",
            persisted=True,
        ),
    )
    billing_phone: Mapped[str | None] = mapped_column(Text)
    billing_address_1: Mapped[str | None] = mapped_column(Text)
    billing_address_2: Mapped[str | None] = mapped_column(Text)
    billing_city: Mapped[str | None] = mapped_column(Text)
    billing_state: Mapped[str | None] = mapped_column(Text)
    billing_postcode: Mapped[str | None] = mapped_column(Text)
    billing_country: Mapped[str | None] = mapped_column(Text)
    shipping_address: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    woo_created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    woo_modified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    raw_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    customer: Mapped[Customer | None] = relationship(
        back_populates="orders",
        foreign_keys=[customer_id],
    )
    items: Mapped[list[OrderItem]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        passive_deletes=True,
        foreign_keys="OrderItem.order_id",
    )
    communications: Mapped[list[Communication]] = relationship(
        back_populates="order",
        foreign_keys="Communication.order_id",
    )


class OrderItem(Base):
    """Immutable purchase line-item snapshot."""

    __tablename__ = "order_items"
    __table_args__ = (
        UniqueConstraint(
            "order_id",
            "woo_item_id",
            name="uq_order_items_order_woo_item",
        ),
        CheckConstraint(
            "woo_item_id > 0",
            name="ck_order_items_woo_item_positive",
        ),
        CheckConstraint(
            "quantity > 0",
            name="ck_order_items_quantity_positive",
        ),
        CheckConstraint(
            "unit_price >= 0",
            name="ck_order_items_unit_price_non_negative",
        ),
        CheckConstraint(
            "line_subtotal >= 0",
            name="ck_order_items_line_subtotal_non_negative",
        ),
        CheckConstraint(
            "line_total >= 0",
            name="ck_order_items_line_total_non_negative",
        ),
        CheckConstraint(
            "line_tax >= 0",
            name="ck_order_items_line_tax_non_negative",
        ),
        CheckConstraint(
            "woo_product_id IS NULL OR woo_product_id > 0",
            name="ck_order_items_woo_product_positive",
        ),
        CheckConstraint(
            "woo_variation_id IS NULL OR woo_variation_id > 0",
            name="ck_order_items_woo_variation_positive",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    order_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    woo_item_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    product_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("products.id", ondelete="SET NULL"),
    )
    woo_product_id: Mapped[int | None] = mapped_column(BigInteger)
    woo_variation_id: Mapped[int | None] = mapped_column(BigInteger)

    sku: Mapped[str | None] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    line_subtotal: Mapped[Decimal] = mapped_column(
        Numeric(14, 4),
        nullable=False,
    )
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    line_tax: Mapped[Decimal] = mapped_column(
        Numeric(14, 4),
        nullable=False,
        server_default=text("0"),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    order: Mapped[Order] = relationship(
        back_populates="items",
        foreign_keys=[order_id],
    )
    product: Mapped[Product | None] = relationship(
        back_populates="order_items",
        foreign_keys=[product_id],
    )


class SyncLog(Base):
    """WooCommerce synchronization run and lease record."""

    __tablename__ = "sync_logs"
    __table_args__ = (
        CheckConstraint(
            "entity_type IN ('customers', 'products', 'orders')",
            name="ck_sync_entity",
        ),
        CheckConstraint(
            "sync_mode IN ('full', 'incremental')",
            name="ck_sync_mode",
        ),
        CheckConstraint(
            "triggered_by IN ('manual', 'scheduled', 'webhook')",
            name="ck_sync_trigger",
        ),
        CheckConstraint(
            "status IN ('running', 'succeeded', 'partial', 'failed', "
            "'abandoned')",
            name="ck_sync_status",
        ),
        CheckConstraint(
            "(status = 'running' AND finished_at IS NULL) OR "
            "(status <> 'running' AND finished_at IS NOT NULL)",
            name="ck_sync_finished",
        ),
        CheckConstraint(
            "lease_seconds > 0",
            name="ck_sync_lease_positive",
        ),
        CheckConstraint(
            "heartbeat_at >= started_at",
            name="ck_sync_heartbeat_order",
        ),
        CheckConstraint(
            "pages_fetched >= 0 AND records_fetched >= 0 AND "
            "records_created >= 0 AND records_updated >= 0 AND "
            "records_skipped >= 0 AND records_failed >= 0",
            name="ck_sync_counts_non_negative",
        ),
        Index(
            "uq_sync_logs_one_running_per_entity",
            "entity_type",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    sync_mode: Mapped[str] = mapped_column(Text, nullable=False)
    triggered_by: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'manual'::text"),
    )
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'running'::text"),
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    lease_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("300"),
    )

    modified_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    watermark_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    pages_fetched: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    records_fetched: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    records_created: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    records_updated: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    records_skipped: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    records_failed: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    error_message: Mapped[str | None] = mapped_column(Text)
    error_details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class AIInsight(Base):
    """AI-generated insight scoped to a customer or the whole store."""

    __tablename__ = "ai_insights"
    __table_args__ = (
        CheckConstraint(
            "insight_type IN ('customer_summary', 'purchase_pattern', "
            "'churn_risk', 'engagement_recommendation', 'store_overview')",
            name="ck_ai_insight_type",
        ),
        CheckConstraint(
            "priority IS NULL OR priority IN ('low', 'medium', 'high')",
            name="ck_ai_insight_priority",
        ),
        CheckConstraint(
            "status IN ('active', 'dismissed', 'actioned', 'superseded')",
            name="ck_ai_insight_status",
        ),
        CheckConstraint(
            "jsonb_typeof(recommendations) = 'array'",
            name="ck_ai_insight_recommendations_array",
        ),
        CheckConstraint(
            "jsonb_typeof(metrics_snapshot) = 'object'",
            name="ck_ai_insight_metrics_object",
        ),
        CheckConstraint(
            "(insight_type = 'store_overview' AND customer_id IS NULL) OR "
            "(insight_type <> 'store_overview' AND customer_id IS NOT NULL)",
            name="ck_ai_insight_scope",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    customer_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="SET NULL"),
    )
    insight_type: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    recommendations: Mapped[list[Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    priority: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'active'::text"),
    )
    metrics_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    model_name: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    customer: Mapped[Customer | None] = relationship(
        back_populates="ai_insights",
        foreign_keys=[customer_id],
    )
    communications: Mapped[list[Communication]] = relationship(
        back_populates="insight",
        foreign_keys="Communication.insight_id",
    )


class Communication(Base):
    """AI or human communication draft awaiting review and delivery."""

    __tablename__ = "communications"
    __table_args__ = (
        CheckConstraint(
            "channel IN ('email', 'sms', 'whatsapp')",
            name="ck_communications_channel",
        ),
        CheckConstraint(
            "status IN ('draft', 'approved', 'sent', 'failed', 'discarded')",
            name="ck_communications_status",
        ),
        CheckConstraint(
            "generated_by IN ('ai', 'human')",
            name="ck_communications_generated_by",
        ),
        CheckConstraint(
            "status NOT IN ('approved', 'sent') OR "
            "(reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)",
            name="ck_communications_review_before_approval",
        ),
        CheckConstraint(
            "(status = 'sent' AND sent_at IS NOT NULL) OR "
            "(status <> 'sent' AND sent_at IS NULL)",
            name="ck_communications_sent_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    customer_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=False,
    )
    order_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="SET NULL"),
    )
    insight_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("ai_insights.id", ondelete="SET NULL"),
    )
    channel: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'email'::text"),
    )
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'draft'::text"),
    )
    generated_by: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'ai'::text"),
    )

    # FK to auth.users is added by the schema only when Supabase Auth exists.
    reviewed_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    customer: Mapped[Customer] = relationship(
        back_populates="communications",
        foreign_keys=[customer_id],
    )
    order: Mapped[Order | None] = relationship(
        back_populates="communications",
        foreign_keys=[order_id],
    )
    insight: Mapped[AIInsight | None] = relationship(
        back_populates="communications",
        foreign_keys=[insight_id],
    )
