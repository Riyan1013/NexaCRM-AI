
"""Tests for WooCommerce product synchronization."""

import unittest
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, Mock, patch

from app.integrations.woocommerce.schemas import (
    WooCategoryRef,
    WooImage,
    WooInvalidRecord,
    WooPage,
    WooProduct,
)
from app.services.woocommerce.products import ProductSyncService


def make_product(
    product_id: int = 101,
    name: str = "Wireless Headphones",
) -> WooProduct:
    """Create a representative WooCommerce product."""

    return WooProduct(
        id=product_id,
        name=name,
        slug="wireless-headphones",
        sku="WH-001",
        type="simple",
        status="publish",
        regular_price=Decimal("79.99"),
        price=Decimal("69.99"),
        stock_status="instock",
        stock_quantity=50,
        categories=[
            WooCategoryRef(
                id=10,
                name="Electronics",
                slug="electronics",
            )
        ],
        images=[
            WooImage(
                id=20,
                src="https://example.com/headphones.jpg",
            )
        ],
        date_created_gmt="2026-11-20T10:00:00",
        date_modified_gmt="2026-11-25T12:00:00",
    )


class StubWooCommerceClient:
    """Fake WooCommerce client for synchronization tests."""

    def __init__(self, pages=None, error=None):
        self.pages = pages or []
        self.error = error

    async def iter_product_pages(self, **kwargs):
        for page in self.pages:
            yield page

        if self.error:
            raise self.error


class TestProductMapping(unittest.TestCase):
    """Test conversion from WooCommerce to database fields."""

    def test_maps_product_fields_correctly(self):
        product = make_product()

        mapped = ProductSyncService._map_product(product)

        self.assertEqual(mapped["woo_product_id"], 101)
        self.assertEqual(mapped["name"], "Wireless Headphones")
        self.assertEqual(mapped["sku"], "WH-001")
        self.assertEqual(mapped["product_type"], "simple")
        self.assertEqual(mapped["status"], "publish")
        self.assertEqual(mapped["regular_price"], Decimal("79.99"))
        self.assertEqual(mapped["price"], Decimal("69.99"))
        self.assertEqual(mapped["stock_quantity"], 50)
        self.assertEqual(mapped["image_url"], "https://example.com/headphones.jpg")
        self.assertEqual(mapped["categories"][0]["name"], "Electronics")
        self.assertIsNone(mapped["deleted_at"])
        self.assertIsNotNone(mapped["synced_at"])

    def test_maps_product_without_images_or_categories(self):
        product = WooProduct(
            id=102,
            name="Basic Product",
        )

        mapped = ProductSyncService._map_product(product)

        self.assertIsNone(mapped["image_url"])
        self.assertEqual(mapped["categories"], [])

    def test_product_timestamps_are_utc_aware(self):
        mapped = ProductSyncService._map_product(make_product())

        self.assertIsNotNone(mapped["woo_created_at"].tzinfo)
        self.assertEqual(
            mapped["woo_created_at"].utcoffset().total_seconds(),
            0,
        )


class TestProductUpsert(unittest.IsolatedAsyncioTestCase):
    """Test PostgreSQL product upsert behavior."""

    async def test_creates_and_updates_products_without_duplicates(self):
        session = Mock()
        session.execute = AsyncMock()

        existing_result = Mock()
        existing_result.scalars.return_value.all.return_value = [101]

        session.execute.side_effect = [
            existing_result,
            Mock(),
        ]

        service = ProductSyncService(
            session=session,
            client=Mock(),
        )

        # Product 102 appears twice. It should only be upserted once.
        products = [
            make_product(101, "Existing Product"),
            make_product(102, "New Product"),
            make_product(102, "New Product"),
        ]

        created, updated = await service._upsert_page(products)

        self.assertEqual(created, 1)
        self.assertEqual(updated, 1)
        self.assertEqual(session.execute.await_count, 2)

    async def test_empty_page_does_not_execute_database_queries(self):
        session = Mock()
        session.execute = AsyncMock()

        service = ProductSyncService(
            session=session,
            client=Mock(),
        )

        created, updated = await service._upsert_page([])

        self.assertEqual(created, 0)
        self.assertEqual(updated, 0)
        session.execute.assert_not_awaited()


class TestProductSynchronization(unittest.IsolatedAsyncioTestCase):
    """Test complete synchronization runs."""

    async def test_sync_products_returns_correct_summary(self):
        product = make_product()

        page = WooPage(
            items=[product],
            page=1,
            per_page=100,
            raw_count=1,
        )

        client = StubWooCommerceClient(pages=[page])

        session = Mock()
        session.execute = AsyncMock()
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        service = ProductSyncService(
            session=session,
            client=client,
        )

        with patch.object(
            service,
            "_upsert_page",
            new_callable=AsyncMock,
            return_value=(1, 0),
        ):
            result = await service.sync_products()

        self.assertEqual(result.pages_processed, 1)
        self.assertEqual(result.products_fetched, 1)
        self.assertEqual(result.products_created, 1)
        self.assertEqual(result.products_updated, 0)
        self.assertTrue(result.successful)
        self.assertIsNotNone(result.completed_at)

        session.commit.assert_awaited_once()
        session.rollback.assert_not_awaited()

        log = session.execute.await_args.args[0].compile().params
        self.assertEqual(log["entity_type"], "products")
        self.assertEqual(log["sync_mode"], "full")
        self.assertEqual(log["triggered_by"], "manual")
        self.assertEqual(log["status"], "succeeded")
        self.assertEqual(log["pages_fetched"], 1)
        self.assertEqual(log["records_fetched"], 1)
        self.assertEqual(log["records_created"], 1)
        self.assertEqual(log["records_updated"], 0)
        self.assertEqual(log["records_skipped"], 0)
        self.assertEqual(log["records_failed"], 0)
        self.assertIsNone(log["error_message"])

    async def test_invalid_records_are_reported(self):
        invalid_record = WooInvalidRecord(
            resource="product",
            woo_id=999,
            problems=("price: validation error",),
        )

        page = WooPage(
            items=[make_product()],
            invalid_records=[invalid_record],
            page=1,
            per_page=100,
            raw_count=2,
        )

        client = StubWooCommerceClient(pages=[page])

        session = Mock()
        session.execute = AsyncMock()
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        service = ProductSyncService(
            session=session,
            client=client,
        )

        with patch.object(
            service,
            "_upsert_page",
            new_callable=AsyncMock,
            return_value=(1, 0),
        ):
            result = await service.sync_products()

        self.assertEqual(result.invalid_records, 1)
        self.assertFalse(result.successful)
        self.assertEqual(len(result.errors), 1)
        self.assertEqual(result.errors[0].woo_product_id, 999)

        # Valid products are still committed.
        session.commit.assert_awaited_once()

        log = session.execute.await_args.args[0].compile().params
        self.assertEqual(log["status"], "partial")
        self.assertEqual(log["records_created"], 1)
        self.assertEqual(log["records_failed"], 1)
        self.assertIn("failed validation", log["error_message"])

    async def test_empty_sync_completes_successfully(self):
        client = StubWooCommerceClient(pages=[])

        session = Mock()
        session.execute = AsyncMock()
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        service = ProductSyncService(
            session=session,
            client=client,
        )

        result = await service.sync_products()

        self.assertEqual(result.pages_processed, 0)
        self.assertEqual(result.products_fetched, 0)
        self.assertTrue(result.successful)

        session.commit.assert_awaited_once()

        log = session.execute.await_args.args[0].compile().params
        self.assertEqual(log["status"], "succeeded")
        self.assertEqual(log["records_fetched"], 0)

    async def test_sync_failure_rolls_back_transaction(self):
        client = StubWooCommerceClient(
            error=RuntimeError("Simulated API failure")
        )

        session = Mock()
        session.execute = AsyncMock()
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        service = ProductSyncService(
            session=session,
            client=client,
        )

        with self.assertRaises(RuntimeError):
            await service.sync_products()

        session.rollback.assert_awaited_once()
        session.commit.assert_awaited_once()

        log = session.execute.await_args.args[0].compile().params
        self.assertEqual(log["status"], "failed")
        self.assertEqual(log["entity_type"], "products")
        self.assertIn("RuntimeError", log["error_message"])
        self.assertNotIn("Simulated API failure", log["error_message"])

    async def test_failure_log_is_written_after_rollback(self):
        client = StubWooCommerceClient(error=RuntimeError("Simulated failure"))

        events = []
        session = Mock()
        session.commit = AsyncMock()
        session.rollback = AsyncMock(
            side_effect=lambda: events.append("rollback")
        )
        session.execute = AsyncMock(
            side_effect=lambda statement: events.append(
                ("insert", statement.table.name)
            )
        )

        service = ProductSyncService(session=session, client=client)

        with self.assertRaises(RuntimeError):
            await service.sync_products()

        self.assertEqual(events, ["rollback", ("insert", "sync_logs")])

    async def test_logging_failure_is_not_silently_ignored(self):
        client = StubWooCommerceClient(pages=[])

        session = Mock()
        session.execute = AsyncMock()
        session.commit = AsyncMock()
        session.rollback = AsyncMock()

        service = ProductSyncService(session=session, client=client)

        with patch(
            "app.services.woocommerce.products.record_sync_log",
            new_callable=AsyncMock,
            side_effect=RuntimeError("log write failed"),
        ):
            with self.assertRaises(RuntimeError):
                await service.sync_products()

        session.rollback.assert_awaited()
        session.commit.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
