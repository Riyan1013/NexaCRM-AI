"""API tests for the customer endpoints of the integrated application.

The repository class is patched at the router's import site
(``app.api.v1.customers.CustomerRepository``) so tests exercise the HTTP
layer exactly as deployed: request parsing, filter translation, response
schemas, pagination envelopes, and error contracts. No database,
WooCommerce, or Gemini access ever happens.
"""

from __future__ import annotations

import unittest
from collections.abc import AsyncIterator
from datetime import datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.models import Customer, Order
from app.database.session import get_db
from app.main import create_app
from app.repositories.customers import CustomerFilters
from app.schemas.customers import CustomerDetail, CustomerSummary
from app.schemas.orders import OrderSummary

API = "/api/v1/customers"

# Fields that must never appear in an API response, even though the
# database rows carry them (raw payload, generated columns, reviewer id).
FORBIDDEN_RESPONSE_KEYS = {
    "raw_data",
    "email_normalized",
    "guest_identity_key",
    "billing_email_normalized",
    "billing_guest_key",
    "deleted_at",
    "link_reviewed_by",
}


def make_test_settings() -> Settings:
    """Isolated settings; ``_env_file=None`` keeps ``backend/.env`` unread."""
    return Settings(
        _env_file=None,
        app_name="NexaCRM AI Test",
        app_env="testing",
        debug=False,
        cors_origins=["http://localhost:3000"],
        # Pinned so a DATABASE_URL environment variable can never influence
        # the tests or leak into an assertion.
        database_url="postgresql://nexa:unit-test-marker@db.example.test/nexacrm",
    )


def make_customer_row(**overrides: Any) -> Customer:
    """Transient ORM row with a value for every customer schema field.

    PostgreSQL-generated and internal-only attributes are populated on
    purpose: responses must drop them even when the row carries them.
    """
    values: dict[str, Any] = dict(
        id=uuid4(),
        woo_customer_id=101,
        customer_type="registered",
        email="ada@example.com",
        email_normalized="ada@example.com",
        guest_identity_key=None,
        first_name="Ada",
        last_name="Lovelace",
        phone="+44 20 7946 0958",
        company="Analytical Engines Ltd",
        country="GB",
        state="Greater London",
        city="London",
        postcode="W1S 1BS",
        billing_address={"address_1": "12 Savile Row", "city": "London"},
        shipping_address=None,
        is_paying_customer=True,
        email_opt_out=False,
        tags=["vip", "beta"],
        raw_data={"source": "woocommerce"},
        notes="Prefers email contact.",
        linked_customer_id=None,
        link_decision=None,
        link_reviewed_by=uuid4(),
        link_reviewed_at=None,
        woo_created_at=datetime(2025, 11, 2, 14, 5, 0),
        woo_modified_at=datetime(2025, 12, 1, 8, 0, 0),
        synced_at=datetime(2026, 1, 10, 6, 0, 0),
        created_at=datetime(2025, 11, 2, 14, 6, 0),
        updated_at=datetime(2026, 1, 10, 6, 0, 0),
    )
    values.update(overrides)
    return Customer(**values)


def make_order_row(**overrides: Any) -> Order:
    """Transient ORM order row covering every ``OrderSummary`` field."""
    values: dict[str, Any] = dict(
        id=uuid4(),
        woo_order_id=2501,
        order_number="WC-2501",
        customer_id=None,
        woo_customer_id=101,
        status="processing",
        currency="USD",
        total=Decimal("59.97"),
        refunded_total=Decimal("10.00"),
        net_total=Decimal("49.97"),
        refund_state="partial",
        billing_first_name="Ada",
        billing_last_name="Lovelace",
        raw_data={"source": "woocommerce"},
        woo_created_at=datetime(2025, 11, 20, 10, 0, 0),
        paid_at=datetime(2025, 11, 20, 10, 4, 0),
    )
    values.update(overrides)
    return Order(**values)


class CustomerApiTestCase(unittest.TestCase):
    """Base fixture: integrated app, stub DB session, patched repository."""

    def setUp(self) -> None:
        self.app = create_app(make_test_settings())
        self.db_session = MagicMock()
        self.db_session.execute = AsyncMock()

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.db_session

        self.app.dependency_overrides[get_db] = override_get_db
        self.addCleanup(self.app.dependency_overrides.clear)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

        patcher = patch(
            "app.api.v1.customers.CustomerRepository",
            autospec=True,
        )
        self.repository_cls = self.enterContext(patcher)
        self.repository = self.repository_cls.return_value
        self.repository.list = AsyncMock(return_value=([], 0))
        self.repository.get = AsyncMock(return_value=None)
        self.repository.list_orders = AsyncMock(return_value=([], 0))


class CustomerListTests(CustomerApiTestCase):
    """GET /api/v1/customers."""

    def test_returns_page_envelope(self) -> None:
        row = make_customer_row()
        self.repository.list = AsyncMock(return_value=([row], 1))

        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(
            body,
            {
                "items": [CustomerSummary.model_validate(row).model_dump(mode="json")],
                "page": 1,
                "page_size": 20,
                "total_records": 1,
                "total_pages": 1,
            },
        )
        self.assertEqual(
            set(body["items"][0]),
            set(CustomerSummary.model_fields),
        )
        item = body["items"][0]
        self.assertEqual(item["id"], str(row.id))
        self.assertEqual(item["email"], "ada@example.com")
        self.assertEqual(item["customer_type"], "registered")
        self.assertEqual(item["tags"], ["vip", "beta"])
        self.assertEqual(item["woo_created_at"], "2025-11-02T14:05:00")
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(item))

    def test_default_pagination_is_page_1_size_20(self) -> None:
        self.repository.list = AsyncMock(return_value=([], 0))

        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        self.repository_cls.assert_called_once_with(self.db_session)
        self.repository.list.assert_called_once_with(
            page=1,
            page_size=20,
            filters=CustomerFilters(),
        )

    def test_custom_pagination_is_forwarded(self) -> None:
        row = make_customer_row()
        self.repository.list = AsyncMock(return_value=([row], 45))

        response = self.client.get(API, params={"page": 3, "page_size": 7})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 3)
        self.assertEqual(body["page_size"], 7)
        self.assertEqual(body["total_records"], 45)
        # ceil(45 / 7) == 7: the envelope derives total pages from the count.
        self.assertEqual(body["total_pages"], 7)
        self.repository.list.assert_called_once_with(
            page=3,
            page_size=7,
            filters=CustomerFilters(),
        )

    def test_max_page_size_boundary_is_accepted(self) -> None:
        self.repository.list = AsyncMock(return_value=([], 0))

        response = self.client.get(API, params={"page_size": 100})

        self.assertEqual(response.status_code, 200)
        self.repository.list.assert_called_once_with(
            page=1,
            page_size=100,
            filters=CustomerFilters(),
        )

    def test_search_and_filters_are_passed_to_repository(self) -> None:
        self.repository.list = AsyncMock(return_value=([], 0))

        response = self.client.get(
            API,
            params={
                "search": "lovelace",
                "customer_type": "registered",
                "is_paying_customer": "true",
                "country": "GB",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.repository.list.assert_called_once_with(
            page=1,
            page_size=20,
            filters=CustomerFilters(
                search="lovelace",
                customer_type="registered",
                is_paying_customer=True,
                country="GB",
            ),
        )

    def test_invalid_customer_type_returns_422(self) -> None:
        response = self.client.get(API, params={"customer_type": "vip"})

        self.assertEqual(response.status_code, 422)
        self.repository_cls.assert_not_called()

    def test_invalid_paying_customer_flag_returns_422(self) -> None:
        response = self.client.get(
            API,
            params={"is_paying_customer": "maybe"},
        )

        self.assertEqual(response.status_code, 422)
        self.repository_cls.assert_not_called()

    def test_invalid_pagination_returns_422(self) -> None:
        for params in (
            {"page": 0},
            {"page": -1},
            {"page": "one"},
            {"page_size": 0},
            {"page_size": 101},
        ):
            with self.subTest(params=params):
                response = self.client.get(API, params=params)

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()


class CustomerDetailTests(CustomerApiTestCase):
    """GET /api/v1/customers/{customer_id}."""

    def test_returns_complete_profile(self) -> None:
        row = make_customer_row()
        self.repository.get = AsyncMock(return_value=row)

        response = self.client.get(f"{API}/{row.id}")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), set(CustomerDetail.model_fields))
        self.assertEqual(body["id"], str(row.id))
        self.assertEqual(body["email"], "ada@example.com")
        self.assertEqual(body["notes"], "Prefers email contact.")
        self.assertEqual(body["phone"], "+44 20 7946 0958")
        self.assertEqual(
            body["billing_address"],
            {"address_1": "12 Savile Row", "city": "London"},
        )
        self.assertEqual(body["created_at"], "2025-11-02T14:06:00")
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(body))
        self.repository.get.assert_called_once_with(row.id)

    def test_unknown_customer_returns_404(self) -> None:
        customer_id = UUID("00000000-0000-4000-8000-0000000000aa")
        self.repository.get = AsyncMock(return_value=None)

        response = self.client.get(f"{API}/{customer_id}")

        self.assertEqual(response.status_code, 404)
        self.assertIn(str(customer_id), response.json()["detail"])
        self.repository.get.assert_called_once_with(customer_id)

    def test_invalid_uuid_returns_422(self) -> None:
        response = self.client.get(f"{API}/not-a-uuid")

        self.assertEqual(response.status_code, 422)
        self.repository_cls.assert_not_called()


class CustomerOrderHistoryTests(CustomerApiTestCase):
    """GET /api/v1/customers/{customer_id}/orders."""

    def test_returns_page_of_order_summaries(self) -> None:
        customer = make_customer_row()
        order = make_order_row(customer_id=customer.id)
        self.repository.get = AsyncMock(return_value=customer)
        self.repository.list_orders = AsyncMock(return_value=([order], 2))

        response = self.client.get(f"{API}/{customer.id}/orders")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_records"], 2)
        self.assertEqual(body["total_pages"], 1)
        self.assertEqual(len(body["items"]), 1)
        self.assertEqual(set(body["items"][0]), set(OrderSummary.model_fields))
        self.assertEqual(body["items"][0]["id"], str(order.id))
        self.assertFalse(
            FORBIDDEN_RESPONSE_KEYS & set(body["items"][0]),
        )
        self.repository.list_orders.assert_called_once_with(
            customer_id=customer.id,
            page=1,
            page_size=20,
        )

    def test_custom_pagination_is_forwarded(self) -> None:
        customer = make_customer_row()
        self.repository.get = AsyncMock(return_value=customer)
        self.repository.list_orders = AsyncMock(return_value=([], 12))

        response = self.client.get(
            f"{API}/{customer.id}/orders",
            params={"page": 2, "page_size": 5},
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 2)
        self.assertEqual(body["page_size"], 5)
        self.assertEqual(body["total_records"], 12)
        self.assertEqual(body["total_pages"], 3)
        self.repository.list_orders.assert_called_once_with(
            customer_id=customer.id,
            page=2,
            page_size=5,
        )

    def test_unknown_customer_returns_404(self) -> None:
        customer_id = UUID("00000000-0000-4000-8000-0000000000bb")
        self.repository.get = AsyncMock(return_value=None)

        response = self.client.get(f"{API}/{customer_id}/orders")

        self.assertEqual(response.status_code, 404)
        self.assertIn(str(customer_id), response.json()["detail"])
        self.repository.list_orders.assert_not_called()

    def test_invalid_uuid_returns_422(self) -> None:
        response = self.client.get(f"{API}/not-a-uuid/orders")

        self.assertEqual(response.status_code, 422)
        self.repository_cls.assert_not_called()

    def test_invalid_pagination_returns_422(self) -> None:
        customer = make_customer_row()
        self.repository.get = AsyncMock(return_value=customer)

        for params in ({"page": 0}, {"page_size": 101}):
            with self.subTest(params=params):
                response = self.client.get(
                    f"{API}/{customer.id}/orders",
                    params=params,
                )

                self.assertEqual(response.status_code, 422)
                self.repository.list_orders.assert_not_called()


if __name__ == "__main__":
    unittest.main()
