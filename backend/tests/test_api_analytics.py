"""API tests for the analytics endpoints of the integrated application.

The repository class is patched at the router's import site
(``app.api.v1.analytics.AnalyticsRepository``) so tests exercise the HTTP
layer exactly as deployed: request parsing, filter translation, response
schemas over the analytics views, pagination envelopes, Decimal JSON
serialization, and error contracts. No database, WooCommerce, or Gemini
access ever happens.
"""

from __future__ import annotations

import unittest
from collections.abc import AsyncIterator
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.analytics_views import (
    CustomerMetricsView,
    DailySalesView,
    GuestLinkCandidateView,
    ProductSalesView,
)
from app.database.session import get_db
from app.main import create_app
from app.repositories.analytics import (
    CustomerMetricsFilters,
    DailySalesFilters,
    ProductSalesFilters,
)
from app.schemas.analytics import (
    CustomerMetricsOut,
    DailySalesOut,
    GuestLinkCandidateOut,
    ProductSalesOut,
)

API = "/api/v1/analytics"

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


def make_customer_metrics_row(**overrides: Any) -> CustomerMetricsView:
    """Transient view row covering every ``CustomerMetricsOut`` field."""
    values: dict[str, Any] = dict(
        customer_id=uuid4(),
        currency="USD",
        sales_order_count=3,
        gross_sales=Decimal("159.97"),
        refunded_amount=Decimal("10.00"),
        net_revenue=Decimal("149.97"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=1,
        avg_net_order_value=Decimal("49.99"),
        first_order_at=datetime(2025, 11, 2, 14, 5, 0),
        last_order_at=datetime(2026, 1, 10, 9, 0, 0),
        cancelled_order_count=0,
    )
    values.update(overrides)
    return CustomerMetricsView(**values)


def make_daily_sales_row(**overrides: Any) -> DailySalesView:
    """Transient view row covering every ``DailySalesOut`` field."""
    values: dict[str, Any] = dict(
        order_date_utc=date(2026, 1, 15),
        currency="USD",
        sales_order_count=7,
        gross_sales=Decimal("419.79"),
        refunded_amount=Decimal("10.00"),
        net_revenue=Decimal("409.79"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=1,
    )
    values.update(overrides)
    return DailySalesView(**values)


def make_product_sales_row(**overrides: Any) -> ProductSalesView:
    """Transient view row covering every ``ProductSalesOut`` field."""
    values: dict[str, Any] = dict(
        woo_product_id=501,
        currency="USD",
        product_name="T-Shirt (M)",
        order_count=25,
        units_ordered=58,
        gross_line_sales=Decimal("1159.42"),
        units_in_fully_refunded_orders=0,
        line_sales_in_fully_refunded_orders=Decimal("0.00"),
        net_line_sales_excl_full_refunds=Decimal("1159.42"),
        partially_refunded_order_count=2,
        line_sales_in_partially_refunded_orders=Decimal("39.98"),
    )
    values.update(overrides)
    return ProductSalesView(**values)


def make_guest_link_candidate_row(**overrides: Any) -> GuestLinkCandidateView:
    """Transient view row covering every ``GuestLinkCandidateOut`` field."""
    values: dict[str, Any] = dict(
        guest_customer_id=uuid4(),
        registered_customer_id=uuid4(),
        registered_woo_customer_id=101,
        match_basis="billing_email",
        guest_order_count=3,
    )
    values.update(overrides)
    return GuestLinkCandidateView(**values)


class AnalyticsApiTestCase(unittest.TestCase):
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
            "app.api.v1.analytics.AnalyticsRepository",
            autospec=True,
        )
        self.repository_cls = self.enterContext(patcher)
        self.repository = self.repository_cls.return_value
        self.repository.list_customer_metrics = AsyncMock(return_value=([], 0))
        self.repository.list_daily_sales = AsyncMock(return_value=([], 0))
        self.repository.list_product_sales = AsyncMock(return_value=([], 0))
        self.repository.list_guest_link_candidates = AsyncMock(return_value=([], 0))


class CustomerMetricsTests(AnalyticsApiTestCase):
    """GET /api/v1/analytics/customer-metrics."""

    def test_returns_page_envelope(self) -> None:
        row = make_customer_metrics_row()
        self.repository.list_customer_metrics = AsyncMock(return_value=([row], 1))

        response = self.client.get(f"{API}/customer-metrics")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_records"], 1)
        self.assertEqual(body["total_pages"], 1)
        self.assertEqual(set(body["items"][0]), set(CustomerMetricsOut.model_fields))
        item = body["items"][0]
        self.assertEqual(item["customer_id"], str(row.customer_id))
        self.assertEqual(item["sales_order_count"], 3)
        self.assertEqual(item["gross_sales"], "159.97")
        self.assertEqual(item["net_revenue"], "149.97")
        self.assertEqual(item["avg_net_order_value"], "49.99")
        self.assertEqual(item["first_order_at"], "2025-11-02T14:05:00")
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(item))

    def test_default_pagination_is_page_1_size_20(self) -> None:
        self.repository.list_customer_metrics = AsyncMock(return_value=([], 0))

        response = self.client.get(f"{API}/customer-metrics")

        self.assertEqual(response.status_code, 200)
        self.repository_cls.assert_called_once_with(self.db_session)
        self.repository.list_customer_metrics.assert_called_once_with(
            page=1,
            page_size=20,
            filters=CustomerMetricsFilters(),
        )

    def test_customer_and_currency_filters_are_passed_to_repository(self) -> None:
        customer_id = UUID("00000000-0000-4000-8000-000000000101")
        self.repository.list_customer_metrics = AsyncMock(return_value=([], 0))

        response = self.client.get(
            f"{API}/customer-metrics",
            params={"customer_id": str(customer_id), "currency": "USD"},
        )

        self.assertEqual(response.status_code, 200)
        self.repository.list_customer_metrics.assert_called_once_with(
            page=1,
            page_size=20,
            filters=CustomerMetricsFilters(
                customer_id=customer_id,
                currency="USD",
            ),
        )

    def test_custom_pagination_is_forwarded(self) -> None:
        self.repository.list_customer_metrics = AsyncMock(return_value=([], 61))

        response = self.client.get(
            f"{API}/customer-metrics",
            params={"page": 4, "page_size": 20},
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 4)
        self.assertEqual(body["total_records"], 61)
        self.assertEqual(body["total_pages"], 4)
        self.repository.list_customer_metrics.assert_called_once_with(
            page=4,
            page_size=20,
            filters=CustomerMetricsFilters(),
        )

    def test_invalid_currency_returns_422(self) -> None:
        for currency in ("usd", "USDD", "123"):
            with self.subTest(currency=currency):
                response = self.client.get(
                    f"{API}/customer-metrics",
                    params={"currency": currency},
                )

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()

    def test_invalid_pagination_returns_422(self) -> None:
        for params in ({"page": 0}, {"page_size": 101}):
            with self.subTest(params=params):
                response = self.client.get(
                    f"{API}/customer-metrics",
                    params=params,
                )

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()


class DailySalesTests(AnalyticsApiTestCase):
    """GET /api/v1/analytics/daily-sales."""

    def test_returns_page_envelope(self) -> None:
        row = make_daily_sales_row()
        self.repository.list_daily_sales = AsyncMock(return_value=([row], 1))

        response = self.client.get(f"{API}/daily-sales")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_records"], 1)
        self.assertEqual(body["total_pages"], 1)
        self.assertEqual(set(body["items"][0]), set(DailySalesOut.model_fields))
        item = body["items"][0]
        self.assertEqual(item["order_date_utc"], "2026-01-15")
        self.assertEqual(item["currency"], "USD")
        self.assertEqual(item["sales_order_count"], 7)
        self.assertEqual(item["gross_sales"], "419.79")
        self.assertEqual(item["net_revenue"], "409.79")
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(item))

    def test_inclusive_date_bounds_are_parsed_and_forwarded(self) -> None:
        """The parsed inclusive bounds reach the repository unchanged.

        Inclusive semantics are the repository's and database's contract;
        here the API contract is verified: both bounds are accepted as
        ISO dates and passed through as ``date`` objects.
        """
        self.repository.list_daily_sales = AsyncMock(return_value=([], 0))

        response = self.client.get(
            f"{API}/daily-sales",
            params={
                "currency": "USD",
                "date_from": "2026-01-01",
                "date_to": "2026-01-31",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.repository.list_daily_sales.assert_called_once_with(
            page=1,
            page_size=20,
            filters=DailySalesFilters(
                currency="USD",
                date_from=date(2026, 1, 1),
                date_to=date(2026, 1, 31),
            ),
        )

    def test_invalid_currency_returns_422(self) -> None:
        response = self.client.get(f"{API}/daily-sales", params={"currency": "usd"})

        self.assertEqual(response.status_code, 422)
        self.repository_cls.assert_not_called()

    def test_invalid_dates_return_422(self) -> None:
        for params in (
            {"date_from": "2026-13-01"},
            {"date_from": "not-a-date"},
            {"date_to": "31-01-2026"},
        ):
            with self.subTest(params=params):
                response = self.client.get(f"{API}/daily-sales", params=params)

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()

    def test_custom_pagination_is_forwarded(self) -> None:
        self.repository.list_daily_sales = AsyncMock(return_value=([], 90))

        response = self.client.get(
            f"{API}/daily-sales",
            params={"page": 3, "page_size": 50},
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 3)
        self.assertEqual(body["page_size"], 50)
        self.assertEqual(body["total_records"], 90)
        self.assertEqual(body["total_pages"], 2)
        self.repository.list_daily_sales.assert_called_once_with(
            page=3,
            page_size=50,
            filters=DailySalesFilters(),
        )


class ProductSalesTests(AnalyticsApiTestCase):
    """GET /api/v1/analytics/product-sales."""

    def test_returns_page_envelope(self) -> None:
        row = make_product_sales_row()
        self.repository.list_product_sales = AsyncMock(return_value=([row], 1))

        response = self.client.get(f"{API}/product-sales")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_records"], 1)
        self.assertEqual(body["total_pages"], 1)
        self.assertEqual(set(body["items"][0]), set(ProductSalesOut.model_fields))
        item = body["items"][0]
        self.assertEqual(item["woo_product_id"], 501)
        self.assertEqual(item["product_name"], "T-Shirt (M)")
        self.assertEqual(item["units_ordered"], 58)
        self.assertEqual(item["gross_line_sales"], "1159.42")
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(item))

    def test_currency_and_woo_product_filters_are_passed_to_repository(self) -> None:
        self.repository.list_product_sales = AsyncMock(return_value=([], 0))

        response = self.client.get(
            f"{API}/product-sales",
            params={"currency": "EUR", "woo_product_id": "501"},
        )

        self.assertEqual(response.status_code, 200)
        self.repository.list_product_sales.assert_called_once_with(
            page=1,
            page_size=20,
            filters=ProductSalesFilters(
                currency="EUR",
                woo_product_id=501,
            ),
        )

    def test_invalid_product_id_returns_422(self) -> None:
        for woo_product_id in ("0", "-1", "abc"):
            with self.subTest(woo_product_id=woo_product_id):
                response = self.client.get(
                    f"{API}/product-sales",
                    params={"woo_product_id": woo_product_id},
                )

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()

    def test_invalid_currency_returns_422(self) -> None:
        response = self.client.get(f"{API}/product-sales", params={"currency": "USDD"})

        self.assertEqual(response.status_code, 422)
        self.repository_cls.assert_not_called()

    def test_default_pagination_is_page_1_size_20(self) -> None:
        self.repository.list_product_sales = AsyncMock(return_value=([], 0))

        response = self.client.get(f"{API}/product-sales")

        self.assertEqual(response.status_code, 200)
        self.repository.list_product_sales.assert_called_once_with(
            page=1,
            page_size=20,
            filters=ProductSalesFilters(),
        )


class GuestLinkCandidateTests(AnalyticsApiTestCase):
    """GET /api/v1/analytics/guest-link-candidates."""

    def test_returns_page_envelope(self) -> None:
        row = make_guest_link_candidate_row()
        self.repository.list_guest_link_candidates = AsyncMock(
            return_value=([row], 1),
        )

        response = self.client.get(f"{API}/guest-link-candidates")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_records"], 1)
        self.assertEqual(body["total_pages"], 1)
        self.assertEqual(
            set(body["items"][0]),
            set(GuestLinkCandidateOut.model_fields),
        )
        item = body["items"][0]
        self.assertEqual(item["match_basis"], "billing_email")
        self.assertEqual(item["guest_order_count"], 3)
        self.assertFalse(FORBIDDEN_RESPONSE_KEYS & set(item))

    def test_default_pagination_is_page_1_size_20_without_filters(self) -> None:
        """The candidate listing accepts pagination only, no filters."""
        self.repository.list_guest_link_candidates = AsyncMock(return_value=([], 0))

        response = self.client.get(f"{API}/guest-link-candidates")

        self.assertEqual(response.status_code, 200)
        self.repository_cls.assert_called_once_with(self.db_session)
        self.repository.list_guest_link_candidates.assert_called_once_with(
            page=1,
            page_size=20,
        )

    def test_custom_pagination_is_forwarded(self) -> None:
        self.repository.list_guest_link_candidates = AsyncMock(return_value=([], 9))

        response = self.client.get(
            f"{API}/guest-link-candidates",
            params={"page": 2, "page_size": 4},
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["page"], 2)
        self.assertEqual(body["page_size"], 4)
        self.assertEqual(body["total_records"], 9)
        self.assertEqual(body["total_pages"], 3)
        self.repository.list_guest_link_candidates.assert_called_once_with(
            page=2,
            page_size=4,
        )

    def test_invalid_pagination_returns_422(self) -> None:
        for params in ({"page": 0}, {"page_size": 0}, {"page_size": 101}):
            with self.subTest(params=params):
                response = self.client.get(
                    f"{API}/guest-link-candidates",
                    params=params,
                )

                self.assertEqual(response.status_code, 422)
                self.repository_cls.assert_not_called()


class AnalyticsReadOnlyContractTests(AnalyticsApiTestCase):
    """The analytics surface must stay read-only."""

    def test_analytics_endpoints_expose_no_write_methods(self) -> None:
        analytics_paths = {
            f"{API}/customer-metrics",
            f"{API}/daily-sales",
            f"{API}/product-sales",
            f"{API}/guest-link-candidates",
        }
        # Inspect the public OpenAPI path map instead of app.routes:
        # FastAPI 0.165 can include internal _IncludedRouter wrappers there,
        # which do not expose the APIRoute.path attribute.
        document = self.client.get("/openapi.json").json()
        routes = {
            path: set(operations)
            for path, operations in document["paths"].items()
            if path in analytics_paths
        }
        self.assertEqual(set(routes), analytics_paths)
        for path, methods in routes.items():
            with self.subTest(path=path):
                self.assertEqual(methods, {"get"})

    def test_analytics_endpoints_reject_post(self) -> None:
        for path in (
            f"{API}/customer-metrics",
            f"{API}/daily-sales",
            f"{API}/product-sales",
            f"{API}/guest-link-candidates",
        ):
            with self.subTest(path=path):
                response = self.client.post(path)

                self.assertEqual(response.status_code, 405)


if __name__ == "__main__":
    unittest.main()
