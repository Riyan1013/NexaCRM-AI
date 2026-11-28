"""Metadata and mapper tests for the NexaCRM AI table models."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    inspect,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import configure_mappers

from app.database.models import (
    AIInsight,
    Base,
    Communication,
    Customer,
    Order,
    OrderItem,
    Product,
    SyncLog,
)

TABLE_MODELS = {
    Customer: "customers",
    Product: "products",
    Order: "orders",
    OrderItem: "order_items",
    SyncLog: "sync_logs",
    AIInsight: "ai_insights",
    Communication: "communications",
}

EXPECTED_COLUMNS = {
    "customers": {
        "id",
        "woo_customer_id",
        "customer_type",
        "email",
        "email_normalized",
        "guest_identity_key",
        "first_name",
        "last_name",
        "phone",
        "company",
        "country",
        "state",
        "city",
        "postcode",
        "billing_address",
        "shipping_address",
        "is_paying_customer",
        "woo_created_at",
        "woo_modified_at",
        "raw_data",
        "notes",
        "tags",
        "email_opt_out",
        "linked_customer_id",
        "link_decision",
        "link_reviewed_by",
        "link_reviewed_at",
        "synced_at",
        "created_at",
        "updated_at",
    },
    "products": {
        "id",
        "woo_product_id",
        "name",
        "slug",
        "sku",
        "product_type",
        "status",
        "regular_price",
        "price",
        "stock_status",
        "stock_quantity",
        "categories",
        "image_url",
        "woo_created_at",
        "woo_modified_at",
        "deleted_at",
        "raw_data",
        "synced_at",
        "created_at",
        "updated_at",
    },
    "orders": {
        "id",
        "woo_order_id",
        "order_number",
        "customer_id",
        "woo_customer_id",
        "status",
        "currency",
        "total",
        "total_tax",
        "shipping_total",
        "discount_total",
        "refunded_total",
        "net_total",
        "refund_state",
        "payment_method",
        "payment_method_title",
        "billing_first_name",
        "billing_last_name",
        "billing_company",
        "billing_email",
        "billing_email_normalized",
        "billing_guest_key",
        "billing_phone",
        "billing_address_1",
        "billing_address_2",
        "billing_city",
        "billing_state",
        "billing_postcode",
        "billing_country",
        "shipping_address",
        "woo_created_at",
        "woo_modified_at",
        "paid_at",
        "completed_at",
        "raw_data",
        "synced_at",
        "created_at",
        "updated_at",
    },
    "order_items": {
        "id",
        "order_id",
        "woo_item_id",
        "product_id",
        "woo_product_id",
        "woo_variation_id",
        "sku",
        "name",
        "quantity",
        "unit_price",
        "line_subtotal",
        "line_total",
        "line_tax",
        "created_at",
        "updated_at",
    },
    "sync_logs": {
        "id",
        "entity_type",
        "sync_mode",
        "triggered_by",
        "status",
        "started_at",
        "finished_at",
        "heartbeat_at",
        "lease_seconds",
        "modified_after",
        "watermark_to",
        "pages_fetched",
        "records_fetched",
        "records_created",
        "records_updated",
        "records_skipped",
        "records_failed",
        "error_message",
        "error_details",
        "created_at",
    },
    "ai_insights": {
        "id",
        "customer_id",
        "insight_type",
        "title",
        "summary",
        "recommendations",
        "priority",
        "status",
        "metrics_snapshot",
        "model_name",
        "prompt_version",
        "generated_at",
        "created_at",
        "updated_at",
    },
    "communications": {
        "id",
        "customer_id",
        "order_id",
        "insight_id",
        "channel",
        "purpose",
        "subject",
        "body",
        "status",
        "generated_by",
        "reviewed_by",
        "reviewed_at",
        "sent_at",
        "error_message",
        "created_at",
        "updated_at",
    },
}

EXPECTED_FOREIGN_KEYS = {
    ("customers", "linked_customer_id"): ("customers.id", "RESTRICT"),
    ("orders", "customer_id"): ("customers.id", "SET NULL"),
    ("order_items", "order_id"): ("orders.id", "CASCADE"),
    ("order_items", "product_id"): ("products.id", "SET NULL"),
    ("ai_insights", "customer_id"): ("customers.id", "SET NULL"),
    ("communications", "customer_id"): ("customers.id", "RESTRICT"),
    ("communications", "order_id"): ("orders.id", "SET NULL"),
    ("communications", "insight_id"): ("ai_insights.id", "SET NULL"),
}

EXPECTED_CHECKS = {
    "customers": {
        "ck_customers_type",
        "ck_customers_type_matches_woo_id",
        "ck_customers_woo_id_positive",
        "ck_customers_email_not_blank",
        "ck_customers_guest_email",
        "ck_customers_link_decision",
        "ck_customers_link_state",
        "ck_customers_only_guests_can_be_linked",
    },
    "products": {
        "ck_products_woo_id_positive",
        "ck_products_prices_non_negative",
        "ck_products_stock_quantity",
        "ck_products_categories_array",
    },
    "orders": {
        "ck_orders_woo_id_positive",
        "ck_orders_woo_customer_positive",
        "ck_orders_currency",
        "ck_orders_billing_email_not_blank",
        "ck_orders_total_non_negative",
        "ck_orders_total_tax_non_negative",
        "ck_orders_shipping_non_negative",
        "ck_orders_discount_non_negative",
        "ck_orders_refund_non_negative",
        "ck_orders_refund_not_above_total",
        "ck_orders_refunded_status",
    },
    "order_items": {
        "ck_order_items_woo_item_positive",
        "ck_order_items_quantity_positive",
        "ck_order_items_unit_price_non_negative",
        "ck_order_items_line_subtotal_non_negative",
        "ck_order_items_line_total_non_negative",
        "ck_order_items_line_tax_non_negative",
        "ck_order_items_woo_product_positive",
        "ck_order_items_woo_variation_positive",
    },
    "sync_logs": {
        "ck_sync_entity",
        "ck_sync_mode",
        "ck_sync_trigger",
        "ck_sync_status",
        "ck_sync_finished",
        "ck_sync_lease_positive",
        "ck_sync_heartbeat_order",
        "ck_sync_counts_non_negative",
    },
    "ai_insights": {
        "ck_ai_insight_type",
        "ck_ai_insight_priority",
        "ck_ai_insight_status",
        "ck_ai_insight_recommendations_array",
        "ck_ai_insight_metrics_object",
        "ck_ai_insight_scope",
    },
    "communications": {
        "ck_communications_channel",
        "ck_communications_status",
        "ck_communications_generated_by",
        "ck_communications_review_before_approval",
        "ck_communications_sent_at",
    },
}

EXPECTED_DEFAULTS = {
    "customers": {
        "id": "gen_random_uuid()",
        "customer_type": "'guest'::text",
        "is_paying_customer": "false",
        "tags": "'{}'::text[]",
        "email_opt_out": "false",
        "created_at": "now()",
        "updated_at": "now()",
    },
    "products": {
        "id": "gen_random_uuid()",
        "status": "'publish'::text",
        "categories": "'[]'::jsonb",
        "created_at": "now()",
        "updated_at": "now()",
    },
    "orders": {
        "id": "gen_random_uuid()",
        "total_tax": "0",
        "shipping_total": "0",
        "discount_total": "0",
        "refunded_total": "0",
        "created_at": "now()",
        "updated_at": "now()",
    },
    "order_items": {
        "id": "gen_random_uuid()",
        "line_tax": "0",
        "created_at": "now()",
        "updated_at": "now()",
    },
    "sync_logs": {
        "id": "gen_random_uuid()",
        "triggered_by": "'manual'::text",
        "status": "'running'::text",
        "started_at": "now()",
        "heartbeat_at": "now()",
        "lease_seconds": "300",
        "pages_fetched": "0",
        "records_fetched": "0",
        "records_created": "0",
        "records_updated": "0",
        "records_skipped": "0",
        "records_failed": "0",
        "created_at": "now()",
    },
    "ai_insights": {
        "id": "gen_random_uuid()",
        "recommendations": "'[]'::jsonb",
        "status": "'active'::text",
        "metrics_snapshot": "'{}'::jsonb",
        "generated_at": "now()",
        "created_at": "now()",
        "updated_at": "now()",
    },
    "communications": {
        "id": "gen_random_uuid()",
        "channel": "'email'::text",
        "status": "'draft'::text",
        "generated_by": "'ai'::text",
        "created_at": "now()",
        "updated_at": "now()",
    },
}

EXPECTED_GENERATED_COLUMNS = {
    Customer: {
        "email_normalized": "lower(btrim(email))",
        "guest_identity_key": "make_guest_identity_key",
    },
    Order: {
        "net_total": "total - refunded_total",
        "refund_state": "CASE WHEN refunded_total = 0",
        "billing_email_normalized": "lower(btrim(billing_email))",
        "billing_guest_key": "make_guest_identity_key",
    },
}


class TableModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        configure_mappers()

    def test_seven_table_models_share_one_metadata_registry(self) -> None:
        self.assertEqual(len(TABLE_MODELS), 7)

        for model, table_name in TABLE_MODELS.items():
            self.assertIs(model.metadata, Base.metadata)
            self.assertIs(model.__table__, Base.metadata.tables[table_name])

    def test_all_table_columns_match_schema(self) -> None:
        for table_name, expected_columns in EXPECTED_COLUMNS.items():
            table = Base.metadata.tables[table_name]
            self.assertEqual(set(table.columns.keys()), expected_columns)

    def test_foreign_keys_and_delete_actions(self) -> None:
        for (table_name, column_name), expected in EXPECTED_FOREIGN_KEYS.items():
            foreign_keys = Base.metadata.tables[table_name].c[
                column_name
            ].foreign_keys
            self.assertEqual(len(foreign_keys), 1)

            foreign_key = next(iter(foreign_keys))
            self.assertEqual(foreign_key.target_fullname, expected[0])
            self.assertEqual(foreign_key.ondelete, expected[1])

        for table_name, column_name in (
            ("customers", "link_reviewed_by"),
            ("communications", "reviewed_by"),
        ):
            self.assertFalse(
                Base.metadata.tables[table_name].c[column_name].foreign_keys
            )

    def test_relationships_are_configured_without_incorrect_cascades(self) -> None:
        customer_relationships = inspect(Customer).relationships
        self.assertEqual(
            customer_relationships["orders"].mapper.class_,
            Order,
        )
        self.assertEqual(
            customer_relationships["ai_insights"].mapper.class_,
            AIInsight,
        )
        self.assertEqual(
            customer_relationships["communications"].mapper.class_,
            Communication,
        )
        self.assertEqual(
            customer_relationships["linked_customer"].mapper.class_,
            Customer,
        )
        self.assertEqual(
            customer_relationships["linked_guests"].mapper.class_,
            Customer,
        )
        self.assertTrue(customer_relationships["linked_guests"].passive_deletes)
        self.assertTrue(customer_relationships["communications"].passive_deletes)

        order_relationships = inspect(Order).relationships
        self.assertEqual(order_relationships["customer"].mapper.class_, Customer)
        self.assertEqual(order_relationships["items"].mapper.class_, OrderItem)
        self.assertEqual(
            order_relationships["communications"].mapper.class_,
            Communication,
        )
        self.assertIn("delete", order_relationships["items"].cascade)
        self.assertIn("delete-orphan", order_relationships["items"].cascade)
        self.assertTrue(order_relationships["items"].passive_deletes)

        self.assertEqual(
            inspect(OrderItem).relationships["order"].mapper.class_,
            Order,
        )
        self.assertEqual(
            inspect(OrderItem).relationships["product"].mapper.class_,
            Product,
        )
        self.assertEqual(
            inspect(Product).relationships["order_items"].mapper.class_,
            OrderItem,
        )
        self.assertEqual(
            inspect(AIInsight).relationships["customer"].mapper.class_,
            Customer,
        )
        self.assertEqual(
            inspect(AIInsight).relationships["communications"].mapper.class_,
            Communication,
        )
        self.assertEqual(
            inspect(Communication).relationships["customer"].mapper.class_,
            Customer,
        )
        self.assertEqual(
            inspect(Communication).relationships["order"].mapper.class_,
            Order,
        )
        self.assertEqual(
            inspect(Communication).relationships["insight"].mapper.class_,
            AIInsight,
        )

    def test_generated_columns_are_database_generated(self) -> None:
        for model, generated_columns in EXPECTED_GENERATED_COLUMNS.items():
            for column_name, expression_fragment in generated_columns.items():
                column = model.__table__.c[column_name]
                self.assertIsNotNone(column.computed)
                self.assertTrue(column.computed.persisted)
                self.assertIn(
                    expression_fragment,
                    str(column.computed.sqltext),
                )

    def test_generated_columns_are_excluded_from_inserts(self) -> None:
        dialect = postgresql.dialect()
        insert_values = {
            Customer: {
                "customer_type": "guest",
                "email": "guest@example.com",
            },
            Order: {
                "woo_order_id": 1,
                "order_number": "1",
                "status": "completed",
                "currency": "USD",
                "total": 10,
                "woo_created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
            },
        }

        for model, generated_columns in EXPECTED_GENERATED_COLUMNS.items():
            insert_sql = str(
                model.__table__.insert()
                .values(**insert_values[model])
                .compile(dialect=dialect)
            )
            for column_name in generated_columns:
                self.assertNotIn(column_name, insert_sql)

    def test_server_defaults_match_schema(self) -> None:
        for table_name, expected_defaults in EXPECTED_DEFAULTS.items():
            table = Base.metadata.tables[table_name]
            for column_name, expected_default in expected_defaults.items():
                column = table.c[column_name]
                self.assertIsNotNone(column.server_default)
                self.assertEqual(
                    str(column.server_default.arg),
                    expected_default,
                )

    def test_selected_nullability_matches_schema(self) -> None:
        customers = Base.metadata.tables["customers"]
        self.assertFalse(customers.c.customer_type.nullable)
        self.assertTrue(customers.c.email.nullable)
        self.assertTrue(customers.c.email_normalized.nullable)
        self.assertFalse(customers.c.tags.nullable)

        orders = Base.metadata.tables["orders"]
        self.assertTrue(orders.c.customer_id.nullable)
        self.assertFalse(orders.c.total.nullable)
        self.assertTrue(orders.c.net_total.nullable)
        self.assertFalse(orders.c.woo_created_at.nullable)

        order_items = Base.metadata.tables["order_items"]
        self.assertFalse(order_items.c.order_id.nullable)
        self.assertTrue(order_items.c.product_id.nullable)

        sync_logs = Base.metadata.tables["sync_logs"]
        self.assertTrue(sync_logs.c.finished_at.nullable)

        ai_insights = Base.metadata.tables["ai_insights"]
        self.assertTrue(ai_insights.c.customer_id.nullable)
        self.assertFalse(ai_insights.c.recommendations.nullable)

        communications = Base.metadata.tables["communications"]
        self.assertFalse(communications.c.customer_id.nullable)
        self.assertTrue(communications.c.order_id.nullable)

    def test_postgresql_types_are_mapped(self) -> None:
        customers = Base.metadata.tables["customers"]
        self.assertIsInstance(customers.c.id.type, PGUUID)
        self.assertTrue(customers.c.id.type.as_uuid)
        self.assertIsInstance(customers.c.billing_address.type, JSONB)
        self.assertIsInstance(customers.c.tags.type, ARRAY)
        self.assertIsInstance(customers.c.tags.type.item_type, Text)
        self.assertIsInstance(customers.c.is_paying_customer.type, Boolean)

        products = Base.metadata.tables["products"]
        self.assertIsInstance(products.c.woo_product_id.type, BigInteger)
        self.assertIsInstance(products.c.categories.type, JSONB)
        self.assertIsInstance(products.c.stock_quantity.type, Integer)

        orders = Base.metadata.tables["orders"]
        self.assertIsInstance(orders.c.total.type, Numeric)
        self.assertEqual(orders.c.total.type.precision, 14)
        self.assertEqual(orders.c.total.type.scale, 4)
        self.assertIsInstance(orders.c.woo_created_at.type, DateTime)
        self.assertTrue(orders.c.woo_created_at.type.timezone)
        self.assertIsInstance(orders.c.shipping_address.type, JSONB)

        order_items = Base.metadata.tables["order_items"]
        self.assertIsInstance(order_items.c.quantity.type, Integer)
        self.assertIsInstance(order_items.c.unit_price.type, Numeric)

        sync_logs = Base.metadata.tables["sync_logs"]
        self.assertIsInstance(sync_logs.c.error_details.type, JSONB)
        self.assertIsInstance(sync_logs.c.lease_seconds.type, Integer)

        ai_insights = Base.metadata.tables["ai_insights"]
        self.assertIsInstance(ai_insights.c.recommendations.type, JSONB)
        self.assertIsInstance(ai_insights.c.metrics_snapshot.type, JSONB)

        communications = Base.metadata.tables["communications"]
        self.assertIsInstance(communications.c.reviewed_by.type, PGUUID)

    def test_unique_constraints_match_schema(self) -> None:
        customers = Base.metadata.tables["customers"]
        self.assertTrue(customers.c.woo_customer_id.unique)

        products = Base.metadata.tables["products"]
        self.assertTrue(products.c.woo_product_id.unique)

        orders = Base.metadata.tables["orders"]
        self.assertTrue(orders.c.woo_order_id.unique)

        order_items = Base.metadata.tables["order_items"]
        constraint = next(
            constraint
            for constraint in order_items.constraints
            if isinstance(constraint, UniqueConstraint)
            and constraint.name == "uq_order_items_order_woo_item"
        )
        self.assertEqual(
            tuple(column.name for column in constraint.columns),
            ("order_id", "woo_item_id"),
        )

        sync_logs = Base.metadata.tables["sync_logs"]
        index = next(
            index
            for index in sync_logs.indexes
            if index.name == "uq_sync_logs_one_running_per_entity"
        )
        self.assertTrue(index.unique)
        self.assertEqual(
            str(index.dialect_options["postgresql"]["where"]),
            "status = 'running'",
        )

    def test_check_constraints_match_schema(self) -> None:
        for table_name, expected_names in EXPECTED_CHECKS.items():
            table = Base.metadata.tables[table_name]
            actual_names = {
                constraint.name
                for constraint in table.constraints
                if isinstance(constraint, CheckConstraint)
            }
            self.assertEqual(actual_names, expected_names)

    def test_mapper_configuration_succeeds(self) -> None:
        configure_mappers()

        for model in TABLE_MODELS:
            self.assertIsNotNone(inspect(model).mapper)
            self.assertEqual(
                inspect(model).mapper.class_,
                model,
            )


if __name__ == "__main__":
    unittest.main()
