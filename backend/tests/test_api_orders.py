"""API tests for the order endpoints of the integrated application.

The repository class is patched at the router's import site
(``app.api.v1.orders.OrderRepository``) so tests exercise the HTTP layer
exactly as deployed: request parsing, filter translation, response
schemas (including line items), pagination envelopes, Decimal JSON
serialization, and error contracts. No database, WooCommerce, or Gemini
access ever happens.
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
from app.database.models import Order, OrderItem
from app.database.session import get_db
from app.main import create_app
from app.repositories.orders import OrderFilters
from app.schemas.orders import OrderDetail, OrderItemOut, OrderSummary

API = "/api/v1/orders"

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
        database_url="postgresql://nexa:unit-test-marker@db.example.test/nexacrm",
    )


def make_order_row(**overrides: Any) -> Order:
    """Transient ORM order row covering every ``OrderDetail`` field.

    Internal-only attributes (raw payload, generated billing columns) are
    populated on purpose: responses must drop them even when present.
    """
    values: dict[str, Any] = dict(
        id=uuid4(),
        woo_order_id=2501,
        order_number="WC-2501",
        customer_id=None,
        woo_customer_id=101,
        status="processing",
        currency="USD",
        total=Decimal("59.97"),
        total_tax=Decimal("4.20"),
        shipping_total=Decimal("5.00"),
        discount_total=Decimal("0.00"),
        refunded_total=Decimal("10.00"),
        net_total=Decimal("49.97"),
        refund_state="partial",
        payment_method="stripe",
        payment_method_title="Credit card",
        billing_first_name="Ada",
        billing_last_name="Lovelace",
        billing_company="Analytical Engines Ltd",
        billing_email="ada@example.com",
        billing_email_normalized="ada@example.com",
        billing_guest_key=None,
        billing_phone="+44 20 7946 0958",
        billing_address_1="12 Savile Row",
        billing_address_2=None,
        billing_city="London",
        billing_state="Greater London",
        billing_postcode="W1S 1BS",
        billing_country="GB",
        shipping_address={"city": "London", "country": "GB"},
        woo_created_at=datetime(2025, 11, 20, 10, 0, 0),
        woo_modified_at=datetime(2025, 11, 21, 9, 30, 0),
        paid_at=datetime(2025, 11, 20, 10, 4, 0),
        completed_at=None,
        raw_data={"source": "woocommerce"},
        synced_at=datetime(2025, 11, 20, 10, 5, 0),
        created_at=datetime(2025, 11, 20, 10, 6, 0),
        updated_at=datetime(2025, 11, 20, 10, 6, 0),
        items=[],
    )
    values.update(overrides)
    return Order(**values)


def make_order_item_row(**overrides: Any) -> OrderItem:
    """Transient ORM line item covering every ``OrderItemOut`` field."""
    values: dict[str, Any] = dict(
        id=uuid4(),
        order_id=None,
        woo_item_id=11,
        product_id=None,
        woo_product_id=501,
        woo_variation_id=None,
        sku="TEE-M",
        name="T-Shirt (M)",
        quantity=2,
        unit_price=Decimal("19.9900"),
        line_subtotal=Decimal("39.9800"),
        line_total=Decimal("39.9800"),
        line_tax=Decimal("3.3200"),
        created_at=datetime(2025, 11, 20, 10, 6, 0),
        updated_at=datetime(2025, 11, 20, 10, 6, 0),
    )
    values.update(overrides)
    return OrderItem(**values)


class OrderApiTestCase(unittest.TestCase):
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
            "app.api.v1.orders.OrderRepository",
            autospec=True,
        )
        self.repository_cls = self.enterContext(patcher)
        self.repository = self.repository_cls.return_value
        self.repository.list = AsyncMock(return_value=([], 0))
        self.repository.get = AsyncMock(return_value=None)


class OrderListTests(OrderApiTestCase):
    """GET /api/v1/orders."""

    def test_returns_page_envelope(self) -> None:
        row = make_order_row(customer_id=uuid4())
        self.repository.list = AsyncMock(return_value=([row], 1))

        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_records"], 1)
        self.assertEqual(body["total_pages"], 1)
        self.assertEqual(len(body["items"]), 1)
        self.assertEqual(set(body["items"][0]), set(OrderSummary.model_fields))
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(body["items"][0]))

    def test_amounts_serialize_as_json_strings(self) -> None:
        """Decimal values must arrive as JSON strings, scale preserved."""
        priced = make_order_row()
        unpriced = make_order_row(net_total=None)
        self.repository.list = AsyncMock(return_value=([priced, unpriced], 2))

        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        items = response.json()["items"]
        self.assertEqual(items[0]["total"], "59.97")
        self.assertEqual(items[0]["refunded_total"], "10.00")
        self.assertEqual(items[0]["net_total"], "49.97")
        self.assertIsNone(items[1]["net_total"])

    def test_default_pagination_is_page_1_size_20(self) -> None:
        self.repository.list = AsyncMock(return_value=([], 0))

        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        self.repository_cls.assert_called_once_with(self.db_session)
        self.repository.list.assert_called_once_with(
            page=1,
            page_size=20,
            filters=OrderFilters(),
        )

    def test_custom_pagination_is_forwarded(self) -> None:
        self.repository.list = AsyncMock(return_value=([], 57))

        response = self.client.get(API, params={"page": 2, "page_size": 25})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 2)
        self.assertEqual(body["page_size"], 25)
        self.assertEqual(body["total_records"], 57)
        self.assertEqual(body["total_pages"], 3)
        self.repository.list.assert_called_once_with(
            page=2,
            page_size=25,
            filters=OrderFilters(),
        )

    def test_filters_are_passed_to_repository(self) -> None:
        customer_id = UUID("00000000-0000-4000-8000-0000000000cc")
        self.repository.list = AsyncMock(return_value=([], 0))

        response = self.client.get(
            API,
            params={
                "status": "processing",
                "customer_id": str(customer_id),
                "currency": "USD",
                "created_from": "2025-11-01T00:00:00",
                "created_to": "2025-11-30T23:59:59",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.repository.list.assert_called_once_with(
            page=1,
            page_size=20,
            filters=OrderFilters(
                status="processing",
                customer_id=customer_id,
                currency="USD",
                created_from=datetime(2025, 11, 1, 0, 0, 0),
                created_to=datetime(2025, 11, 30, 23, 59, 59),
            ),
        )

    def test_invalid_currency_returns_422(self) -> None:
        for currency in ("usd", "USDD", "US", "123", ""):
            with self.subTest(currency=currency):
                response = self.client.get(API, params={"currency": currency})

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()

    def test_invalid_customer_id_filter_returns_422(self) -> None:
        response = self.client.get(API, params={"customer_id": "not-a-uuid"})

        self.assertEqual(response.status_code, 422)
        self.repository_cls.assert_not_called()

    def test_invalid_pagination_returns_422(self) -> None:
        for params in ({"page": 0}, {"page_size": 0}, {"page_size": 101}):
            with self.subTest(params=params):
                response = self.client.get(API, params=params)

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()


class OrderDetailTests(OrderApiTestCase):
    """GET /api/v1/orders/{order_id}."""

    def test_returns_detail_with_line_items(self) -> None:
        item_one = make_order_item_row()
        item_two = make_order_item_row(
            woo_item_id=12,
            sku="TEE-L",
            name="T-Shirt (L)",
            quantity=1,
            unit_price=Decimal("19.9900"),
        )
        row = make_order_row(items=[item_one, item_two])
        self.repository.get = AsyncMock(return_value=row)

        response = self.client.get(f"{API}/{row.id}")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), set(OrderDetail.model_fields))
        self.assertEqual(body["id"], str(row.id))
        self.assertEqual(body["currency"], "USD")
        self.assertEqual(body["total"], "59.97")
        self.assertEqual(body["shipping_address"], {"city": "London", "country": "GB"})
        self.assertEqual(len(body["items"]), 2)
        self.assertEqual(set(body["items"][0]), set(OrderItemOut.model_fields))
        self.assertEqual(body["items"][0]["sku"], "TEE-M")
        self.assertEqual(body["items"][0]["quantity"], 2)
        self.assertEqual(body["items"][0]["unit_price"], "19.9900")
        self.assertEqual(body["items"][0]["line_total"], "39.9800")
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(body))
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(body["items"][0]))
        self.repository.get.assert_called_once_with(row.id)

    def test_unknown_order_returns_404(self) -> None:
        order_id = UUID("00000000-0000-4000-8000-0000000000dd")
        self.repository.get = AsyncMock(return_value=None)

        response = self.client.get(f"{API}/{order_id}")

        self.assertEqual(response.status_code, 404)
        self.assertIn(str(order_id), response.json()["detail"])
        self.repository.get.assert_called_once_with(order_id)

    def test_invalid_uuid_returns_422(self) -> None:
        response = self.client.get(f"{API}/not-a-uuid")

        self.assertEqual(response.status_code, 422)
        self.repository_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
