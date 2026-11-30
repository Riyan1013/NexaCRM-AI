
"""Unit tests for the WooCommerce customer synchronization service."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from app.database.models import Customer
from app.integrations.woocommerce.schemas import (
    WooAddress,
    WooCustomer,
    WooInvalidRecord,
    WooPage,
)
from app.services.woocommerce.customers import CustomerSyncService


def make_woo_customer(
    customer_id: int = 101,
    email: str = "customer@example.com",
    **overrides,
) -> WooCustomer:
    """Build a valid WooCommerce customer fixture."""

    values = {
        "id": customer_id,
        "email": email,
        "first_name": "Jane",
        "last_name": "Smith",
        "username": "janesmith",
        "role": "customer",
        "billing": WooAddress(
            first_name="Jane",
            last_name="Smith",
            company="Example Company",
            address_1="123 Main Street",
            city="Mumbai",
            state="MH",
            postcode="400001",
            country="IN",
            email=email,
            phone="+911234567890",
        ),
        "shipping": WooAddress(
            first_name="Jane",
            last_name="Smith",
            address_1="456 Delivery Road",
            city="Mumbai",
            state="MH",
            postcode="400002",
            country="IN",
        ),
        "is_paying_customer": True,
        "date_created_gmt": datetime(
            2026, 1, 10, 10, 0, tzinfo=timezone.utc
        ),
        "date_modified_gmt": datetime(
            2026, 1, 15, 10, 0, tzinfo=timezone.utc
        ),
    }
    values.update(overrides)
    return WooCustomer(**values)


def make_page(
    customers=None,
    invalid_records=None,
    page=1,
    raw_count=None,
) -> WooPage:
    """Build a WooCommerce customer page fixture."""

    customers = customers or []
    return WooPage(
        items=customers,
        invalid_records=invalid_records or [],
        page=page,
        per_page=100,
        total=len(customers),
        total_pages=1,
        raw_count=(
            len(customers) if raw_count is None else raw_count
        ),
    )


async def async_pages(*pages):
    """Yield pages as an async generator."""
    for page in pages:
        yield page


class CustomerMappingTests(unittest.TestCase):
    """Tests for mapping WooCommerce customers to CRM records."""

    def setUp(self) -> None:
        self.service = CustomerSyncService(
            session=MagicMock(),
            client=MagicMock(),
        )

    def test_maps_registered_customer_fields(self) -> None:
        customer = make_woo_customer()

        mapped = self.service._map_customer(customer)

        self.assertEqual(mapped["woo_customer_id"], 101)
        self.assertEqual(mapped["customer_type"], "registered")
        self.assertEqual(mapped["email"], "customer@example.com")
        self.assertEqual(mapped["first_name"], "Jane")
        self.assertEqual(mapped["last_name"], "Smith")
        self.assertEqual(mapped["phone"], "+911234567890")
        self.assertEqual(mapped["company"], "Example Company")
        self.assertEqual(mapped["country"], "IN")
        self.assertEqual(mapped["city"], "Mumbai")
        self.assertTrue(mapped["is_paying_customer"])

    def test_uses_billing_name_as_customer_name(self) -> None:
        customer = make_woo_customer(
            first_name="",
            last_name="",
            billing=WooAddress(
                first_name="Billing Jane",
                last_name="Billing Smith",
                email="customer@example.com",
            ),
        )

        mapped = self.service._map_customer(customer)

        self.assertEqual(mapped["first_name"], "Billing Jane")
        self.assertEqual(mapped["last_name"], "Billing Smith")

    def test_maps_addresses_and_raw_data(self) -> None:
        customer = make_woo_customer()

        mapped = self.service._map_customer(customer)

        self.assertEqual(
            mapped["billing_address"]["city"],
            "Mumbai",
        )
        self.assertEqual(
            mapped["shipping_address"]["postcode"],
            "400002",
        )
        self.assertIn("id", mapped["raw_data"])
        self.assertEqual(mapped["raw_data"]["id"], 101)

    def test_sets_sync_timestamp(self) -> None:
        mapped = self.service._map_customer(make_woo_customer())

        self.assertIsNotNone(mapped["synced_at"])
        self.assertIsNotNone(mapped["synced_at"].tzinfo)


class CustomerUpsertTests(unittest.IsolatedAsyncioTestCase):
    """Tests for database upsert behavior."""

    def setUp(self) -> None:
        self.session = MagicMock()
        self.session.execute = AsyncMock()
        self.service = CustomerSyncService(
            session=self.session,
            client=MagicMock(),
        )

    async def test_upsert_deduplicates_customer_ids(self) -> None:
        customer = make_woo_customer(customer_id=101)

        existing_result = MagicMock()
        existing_result.scalars.return_value.all.return_value = []

        self.session.execute.side_effect = [
            existing_result,
            MagicMock(),
        ]

        result = await self.service._upsert_page(
            [customer, customer]
        )

        self.assertEqual(result, (1, 0))
        self.assertEqual(self.session.execute.await_count, 2)

    async def test_upsert_counts_existing_customer_as_updated(self) -> None:
        customer = make_woo_customer(customer_id=101)

        existing_result = MagicMock()
        existing_result.scalars.return_value.all.return_value = [101]

        self.session.execute.side_effect = [
            existing_result,
            MagicMock(),
        ]

        result = await self.service._upsert_page([customer])

        self.assertEqual(result, (0, 1))

    async def test_empty_page_does_not_execute_database_queries(self) -> None:
        result = await self.service._upsert_page([])

        self.assertEqual(result, (0, 0))
        self.session.execute.assert_not_awaited()

    async def test_upsert_preserves_crm_owned_fields(self) -> None:
        customer = make_woo_customer()

        existing_result = MagicMock()
        existing_result.scalars.return_value.all.return_value = [101]

        self.session.execute.side_effect = [
            existing_result,
            MagicMock(),
        ]

        await self.service._upsert_page([customer])

        insert_statement = self.session.execute.await_args_list[1].args[0]
        compiled_sql = str(
            insert_statement.compile(
                compile_kwargs={"literal_binds": False}
            )
        )

        update_section = compiled_sql.upper().split(
            "DO UPDATE SET", 1
        )[1]

        protected_fields = {
            "notes",
            "tags",
            "email_opt_out",
            "customer_type",
            "linked_customer_id",
            "link_decision",
            "link_reviewed_by",
            "link_reviewed_at",
            "email_normalized",
            "guest_identity_key",
        }

        for field in protected_fields:
            self.assertNotRegex(
                update_section,
                rf"\b{field.upper()}\s*=",
                f"Protected customer field '{field}' found in update.",
            )

        self.assertIn("ON CONFLICT", compiled_sql.upper())


class CustomerSyncTests(unittest.IsolatedAsyncioTestCase):
    """Tests for the complete customer synchronization workflow."""

    def setUp(self) -> None:
        self.session = MagicMock()
        self.session.commit = AsyncMock()
        self.session.rollback = AsyncMock()
        self.session.execute = AsyncMock()

        self.client = MagicMock()

        self.service = CustomerSyncService(
            session=self.session,
            client=self.client,
        )

    async def test_sync_returns_successful_summary(self) -> None:
        customer = make_woo_customer()

        self.client.iter_customer_pages.return_value = async_pages(
            make_page([customer])
        )

        self.service._upsert_page = AsyncMock(return_value=(1, 0))

        result = await self.service.sync_customers()

        self.assertEqual(result.pages_processed, 1)
        self.assertEqual(result.customers_fetched, 1)
        self.assertEqual(result.customers_created, 1)
        self.assertEqual(result.customers_updated, 0)
        self.assertEqual(result.customers_processed, 1)
        self.assertTrue(result.successful)
        self.assertIsNotNone(result.completed_at)

        self.session.commit.assert_awaited_once()

        log = self.session.execute.await_args.args[0].compile().params
        self.assertEqual(log["entity_type"], "customers")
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

    async def test_sync_counts_updated_customers(self) -> None:
        customer = make_woo_customer()

        self.client.iter_customer_pages.return_value = async_pages(
            make_page([customer])
        )

        self.service._upsert_page = AsyncMock(return_value=(0, 1))

        result = await self.service.sync_customers()

        self.assertEqual(result.customers_created, 0)
        self.assertEqual(result.customers_updated, 1)

    async def test_sync_handles_empty_store(self) -> None:
        self.client.iter_customer_pages.return_value = async_pages(
            make_page([])
        )

        self.service._upsert_page = AsyncMock(return_value=(0, 0))

        result = await self.service.sync_customers()

        self.assertEqual(result.pages_processed, 1)
        self.assertEqual(result.customers_fetched, 0)
        self.assertEqual(result.customers_processed, 0)
        self.assertTrue(result.successful)

        self.session.commit.assert_awaited_once()

    async def test_sync_tracks_invalid_records(self) -> None:
        invalid = WooInvalidRecord(
            resource="customers",
            woo_id=202,
            problems=("email: string_type",),
        )

        self.client.iter_customer_pages.return_value = async_pages(
            make_page(
                [make_woo_customer()],
                invalid_records=[invalid],
                raw_count=2,
            )
        )

        self.service._upsert_page = AsyncMock(return_value=(1, 0))

        result = await self.service.sync_customers()

        self.assertEqual(result.customers_fetched, 1)
        self.assertEqual(result.invalid_records, 1)
        self.assertGreaterEqual(len(result.errors), 1)

        log = self.session.execute.await_args.args[0].compile().params
        self.assertEqual(log["status"], "partial")
        self.assertEqual(log["records_created"], 1)
        self.assertEqual(log["records_failed"], 1)
        self.assertIn("failed validation", log["error_message"])

    async def test_sync_rolls_back_when_database_operation_fails(self) -> None:
        customer = make_woo_customer()

        self.client.iter_customer_pages.return_value = async_pages(
            make_page([customer])
        )

        self.service._upsert_page = AsyncMock(
            side_effect=RuntimeError("Database test failure")
        )

        with self.assertRaises(RuntimeError):
            await self.service.sync_customers()

        self.session.rollback.assert_awaited_once()
        self.session.commit.assert_awaited_once()

        log = self.session.execute.await_args.args[0].compile().params
        self.assertEqual(log["status"], "failed")
        self.assertEqual(log["entity_type"], "customers")
        self.assertIn("RuntimeError", log["error_message"])
        self.assertNotIn("Database test failure", log["error_message"])

    async def test_failure_log_is_written_after_rollback(self) -> None:
        events = []

        self.service._upsert_page = AsyncMock(
            side_effect=RuntimeError("Database test failure")
        )
        self.client.iter_customer_pages.return_value = async_pages(
            make_page([make_woo_customer()])
        )
        self.session.rollback = AsyncMock(
            side_effect=lambda: events.append("rollback")
        )
        self.session.execute = AsyncMock(
            side_effect=lambda statement: events.append(
                ("insert", statement.table.name)
            )
        )

        with self.assertRaises(RuntimeError):
            await self.service.sync_customers()

        self.assertEqual(events, ["rollback", ("insert", "sync_logs")])

    async def test_failure_log_contains_no_personal_data(self) -> None:
        email = "private.person@example.com"
        self.client.iter_customer_pages.return_value = async_pages(
            make_page([make_woo_customer(email=email)])
        )
        self.service._upsert_page = AsyncMock(
            side_effect=RuntimeError(f"insert failed for {email}")
        )

        with self.assertRaises(RuntimeError):
            await self.service.sync_customers()

        log = self.session.execute.await_args.args[0].compile().params
        serialized = f"{log['error_message']} {log['error_details']}"
        self.assertNotIn(email, serialized)
        self.assertNotIn("private.person", serialized)

    async def test_logging_failure_is_not_silently_ignored(self) -> None:
        self.client.iter_customer_pages.return_value = async_pages(
            make_page([])
        )

        with patch(
            "app.services.woocommerce.customers.record_sync_log",
            new_callable=AsyncMock,
            side_effect=RuntimeError("log write failed"),
        ):
            with self.assertRaises(RuntimeError):
                await self.service.sync_customers()

        self.session.rollback.assert_awaited()
        self.session.commit.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
