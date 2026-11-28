"""Metadata tests for the NexaCRM AI read-only analytics view mappings."""

from __future__ import annotations

import unittest

from sqlalchemy import BigInteger, Date, DateTime, Numeric, Text, inspect
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import configure_mappers

from app.database.analytics_views import (
    CustomerMetricsView,
    DailySalesView,
    GuestLinkCandidateView,
    ProductSalesView,
)
from app.database.base import Base

VIEW_MODELS = {
    CustomerMetricsView: "v_customer_metrics",
    DailySalesView: "v_daily_sales",
    ProductSalesView: "v_product_sales",
    GuestLinkCandidateView: "v_guest_link_candidates",
}

EXPECTED_COLUMNS = {
    "v_customer_metrics": {
        "customer_id",
        "currency",
        "sales_order_count",
        "gross_sales",
        "refunded_amount",
        "net_revenue",
        "fully_refunded_order_count",
        "partially_refunded_order_count",
        "avg_net_order_value",
        "first_order_at",
        "last_order_at",
        "cancelled_order_count",
    },
    "v_daily_sales": {
        "order_date_utc",
        "currency",
        "sales_order_count",
        "gross_sales",
        "refunded_amount",
        "net_revenue",
        "fully_refunded_order_count",
        "partially_refunded_order_count",
    },
    "v_product_sales": {
        "woo_product_id",
        "currency",
        "product_name",
        "order_count",
        "units_ordered",
        "gross_line_sales",
        "units_in_fully_refunded_orders",
        "line_sales_in_fully_refunded_orders",
        "net_line_sales_excl_full_refunds",
        "partially_refunded_order_count",
        "line_sales_in_partially_refunded_orders",
    },
    "v_guest_link_candidates": {
        "guest_customer_id",
        "registered_customer_id",
        "registered_woo_customer_id",
        "match_basis",
        "guest_order_count",
    },
}

EXPECTED_PRIMARY_KEYS = {
    CustomerMetricsView: ("customer_id", "currency"),
    DailySalesView: ("order_date_utc", "currency"),
    ProductSalesView: ("woo_product_id", "currency"),
    GuestLinkCandidateView: (
        "guest_customer_id",
        "registered_customer_id",
    ),
}


class AnalyticsViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        configure_mappers()

    def test_four_view_mappings_share_one_metadata_registry(self) -> None:
        self.assertEqual(len(VIEW_MODELS), 4)

        for view, table_name in VIEW_MODELS.items():
            self.assertIs(view.metadata, Base.metadata)
            self.assertIs(view.__table__, Base.metadata.tables[table_name])

    def test_view_columns_match_schema(self) -> None:
        for table_name, expected_columns in EXPECTED_COLUMNS.items():
            table = Base.metadata.tables[table_name]
            self.assertEqual(set(table.columns.keys()), expected_columns)

    def test_view_primary_keys_support_identity_mapping(self) -> None:
        for view, expected_primary_key in EXPECTED_PRIMARY_KEYS.items():
            mapper = inspect(view)
            self.assertEqual(
                tuple(column.key for column in mapper.primary_key),
                expected_primary_key,
            )

    def test_view_postgresql_types_are_mapped(self) -> None:
        customer_metrics = Base.metadata.tables["v_customer_metrics"]
        self.assertIsInstance(customer_metrics.c.customer_id.type, PGUUID)
        self.assertIsInstance(customer_metrics.c.gross_sales.type, Numeric)
        self.assertIsNone(customer_metrics.c.gross_sales.type.precision)
        self.assertIsInstance(
            customer_metrics.c.sales_order_count.type,
            BigInteger,
        )
        self.assertIsInstance(
            customer_metrics.c.first_order_at.type,
            DateTime,
        )
        self.assertTrue(customer_metrics.c.first_order_at.type.timezone)

        daily_sales = Base.metadata.tables["v_daily_sales"]
        self.assertIsInstance(daily_sales.c.order_date_utc.type, Date)
        self.assertIsInstance(daily_sales.c.gross_sales.type, Numeric)
        self.assertIsInstance(daily_sales.c.net_revenue.type, Numeric)

        product_sales = Base.metadata.tables["v_product_sales"]
        self.assertIsInstance(product_sales.c.woo_product_id.type, BigInteger)
        self.assertIsInstance(product_sales.c.product_name.type, Text)
        self.assertIsInstance(product_sales.c.units_ordered.type, BigInteger)
        self.assertIsInstance(product_sales.c.gross_line_sales.type, Numeric)

        guest_candidates = Base.metadata.tables["v_guest_link_candidates"]
        self.assertIsInstance(guest_candidates.c.guest_customer_id.type, PGUUID)
        self.assertIsInstance(
            guest_candidates.c.registered_customer_id.type,
            PGUUID,
        )
        self.assertIsInstance(
            guest_candidates.c.registered_woo_customer_id.type,
            BigInteger,
        )
        self.assertIsInstance(guest_candidates.c.match_basis.type, Text)
        self.assertIsInstance(
            guest_candidates.c.guest_order_count.type,
            BigInteger,
        )

    def test_view_mappings_are_documented_as_read_only(self) -> None:
        for view in VIEW_MODELS:
            self.assertTrue(view.__table__.info["readonly"])
            self.assertTrue(view.__table__.info["is_view"])
            self.assertTrue(view.__readonly__)
            self.assertIn("Read-only", view.__doc__)
            self.assertIn("SELECT", view.__doc__)

    def test_view_mapper_configuration_succeeds(self) -> None:
        configure_mappers()

        for view in VIEW_MODELS:
            self.assertIsNotNone(inspect(view).mapper)
            self.assertEqual(inspect(view).mapper.class_, view)


if __name__ == "__main__":
    unittest.main()
