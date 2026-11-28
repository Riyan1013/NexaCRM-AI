"""API tests for the product endpoints of the integrated application.

The repository class is patched at the router's import site
(``app.api.v1.products.ProductRepository``) so tests exercise the HTTP
layer exactly as deployed: request parsing, filter translation, response
schemas, pagination envelopes, Decimal JSON serialization, and the
soft-deletion contract. No database, WooCommerce, or Gemini access ever
happens.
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
from app.database.models import Product
from app.database.session import get_db
from app.main import create_app
from app.repositories.products import ProductFilters
from app.schemas.products import ProductDetail, ProductSummary

API = "/api/v1/products"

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


def make_product_row(**overrides: Any) -> Product:
    """Transient ORM product row covering every ``ProductDetail`` field.

    ``raw_data`` and ``deleted_at`` are populated on purpose: responses
    must drop them even when the row carries them.
    """
    values: dict[str, Any] = dict(
        id=uuid4(),
        woo_product_id=501,
        name="T-Shirt (M)",
        slug="t-shirt-m",
        sku="TEE-M",
        product_type="simple",
        status="publish",
        regular_price=Decimal("24.9000"),
        price=Decimal("24.9000"),
        stock_status="instock",
        stock_quantity=12,
        categories=[{"id": 27, "name": "Apparel", "slug": "apparel"}],
        image_url="https://cdn.example.test/tee-m.jpg",
        deleted_at=None,
        raw_data={"source": "woocommerce"},
        woo_created_at=datetime(2025, 11, 1, 8, 0, 0),
        woo_modified_at=datetime(2025, 12, 5, 11, 30, 0),
        synced_at=datetime(2026, 1, 12, 5, 0, 0),
        created_at=datetime(2025, 11, 1, 8, 1, 0),
        updated_at=datetime(2026, 1, 12, 5, 0, 0),
    )
    values.update(overrides)
    return Product(**values)


class ProductApiTestCase(unittest.TestCase):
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
            "app.api.v1.products.ProductRepository",
            autospec=True,
        )
        self.repository_cls = self.enterContext(patcher)
        self.repository = self.repository_cls.return_value
        self.repository.list = AsyncMock(return_value=([], 0))
        self.repository.get = AsyncMock(return_value=None)


class ProductListTests(ProductApiTestCase):
    """GET /api/v1/products."""

    def test_returns_page_envelope(self) -> None:
        row = make_product_row()
        self.repository.list = AsyncMock(return_value=([row], 1))

        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_records"], 1)
        self.assertEqual(body["total_pages"], 1)
        self.assertEqual(len(body["items"]), 1)
        self.assertEqual(set(body["items"][0]), set(ProductSummary.model_fields))
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(body["items"][0]))

    def test_prices_serialize_as_json_strings_or_null(self) -> None:
        """Decimal prices arrive as JSON strings, scale preserved."""
        priced = make_product_row()
        unpriced = make_product_row(
            name="Gift Wrap Add-On",
            sku="WRAP",
            price=None,
            regular_price=None,
        )
        self.repository.list = AsyncMock(return_value=([priced, unpriced], 2))

        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        items = response.json()["items"]
        self.assertEqual(items[0]["price"], "24.9000")
        self.assertEqual(items[0]["regular_price"], "24.9000")
        self.assertIsNone(items[1]["price"])
        self.assertIsNone(items[1]["regular_price"])

    def test_default_pagination_is_page_1_size_20(self) -> None:
        self.repository.list = AsyncMock(return_value=([], 0))

        response = self.client.get(API)

        self.assertEqual(response.status_code, 200)
        self.repository_cls.assert_called_once_with(self.db_session)
        self.repository.list.assert_called_once_with(
            page=1,
            page_size=20,
            filters=ProductFilters(),
        )

    def test_custom_pagination_is_forwarded(self) -> None:
        self.repository.list = AsyncMock(return_value=([], 33))

        response = self.client.get(API, params={"page": 2, "page_size": 10})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 2)
        self.assertEqual(body["page_size"], 10)
        self.assertEqual(body["total_records"], 33)
        self.assertEqual(body["total_pages"], 4)
        self.repository.list.assert_called_once_with(
            page=2,
            page_size=10,
            filters=ProductFilters(),
        )

    def test_search_and_filters_are_passed_to_repository(self) -> None:
        self.repository.list = AsyncMock(return_value=([], 0))

        response = self.client.get(
            API,
            params={
                "search": "Tee",
                "product_type": "simple",
                "status": "publish",
                "stock_status": "instock",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.repository.list.assert_called_once_with(
            page=1,
            page_size=20,
            filters=ProductFilters(
                search="Tee",
                product_type="simple",
                status="publish",
                stock_status="instock",
            ),
        )

    def test_invalid_pagination_returns_422(self) -> None:
        for params in ({"page": 0}, {"page_size": 0}, {"page_size": 101}):
            with self.subTest(params=params):
                response = self.client.get(API, params=params)

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()


class ProductDetailTests(ProductApiTestCase):
    """GET /api/v1/products/{product_id}."""

    def test_returns_complete_profile(self) -> None:
        row = make_product_row()
        self.repository.get = AsyncMock(return_value=row)

        response = self.client.get(f"{API}/{row.id}")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), set(ProductDetail.model_fields))
        self.assertEqual(body["id"], str(row.id))
        self.assertEqual(body["name"], "T-Shirt (M)")
        self.assertEqual(body["product_type"], "simple")
        self.assertEqual(body["stock_quantity"], 12)
        self.assertEqual(body["price"], "24.9000")
        self.assertEqual(
            body["categories"],
            [{"id": 27, "name": "Apparel", "slug": "apparel"}],
        )
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(body))
        self.repository.get.assert_called_once_with(row.id)

    def test_unknown_product_returns_404(self) -> None:
        product_id = UUID("00000000-0000-4000-8000-0000000000ee")
        self.repository.get = AsyncMock(return_value=None)

        response = self.client.get(f"{API}/{product_id}")

        self.assertEqual(response.status_code, 404)
        self.assertIn(str(product_id), response.json()["detail"])
        self.repository.get.assert_called_once_with(product_id)

    def test_soft_deleted_product_returns_404(self) -> None:
        """Soft-deleted rows surface as 404, like unknown identifiers.

        The repository contract excludes soft-deleted products from every
        lookup, so the router receives ``None`` and must answer 404 with
        the same message as for an unknown identifier.
        """
        product_id = UUID("00000000-0000-4000-8000-0000000000ef")
        self.repository.get = AsyncMock(return_value=None)

        response = self.client.get(f"{API}/{product_id}")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json()["detail"],
            f"Product {product_id} not found",
        )

    def test_invalid_uuid_returns_422(self) -> None:
        response = self.client.get(f"{API}/not-a-uuid")

        self.assertEqual(response.status_code, 422)
        self.repository_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
