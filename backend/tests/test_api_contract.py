"""Cross-cutting API contract tests for the integrated application.

These tests verify properties that span all seven routers: the exact set
of registered API paths, GET/POST/PATCH method exposure, unique operation
IDs, OpenAPI tag documentation, pagination envelope math, Decimal JSON
serialization, internal-field and secret exclusion, and the survival of
the root and health endpoints after router integration.

All repository classes are patched at their router import sites,
so the full application is exercised without a database, WooCommerce,
or Gemini access. The AI endpoints reuse the sync operator key, so
their positive-path checks run against an app whose key is configured
explicitly (never ``backend/.env``).
"""

from __future__ import annotations

import unittest
from collections.abc import AsyncIterator, Iterator
from datetime import date, datetime, timezone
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
from app.database.models import Customer, Order, OrderItem, Product, SyncLog
from app.database.session import get_db
from app.main import APP_VERSION, create_app
from app.schemas.ai_communications import (
    CommunicationDraftCreationOut,
    CommunicationDraftOut,
    CommunicationOpenDraftOut,
    CommunicationOptionOut,
    CommunicationOptionsOut,
)
from app.schemas.ai_insights import (
    CustomerInsightOut,
    InsightFactUsedOut,
    InsightObservationOut,
    InsightRecommendedActionOut,
)
from app.schemas.ai_segments import (
    CustomerProfileOut,
    CustomerSegmentOut,
    CustomerSegmentPage,
    SegmentSummaryOut,
)
from app.schemas.ai_status import AIStatusOut
from app.schemas.analytics import (
    CustomerMetricsOut,
    DailySalesOut,
    GuestLinkCandidateOut,
    ProductSalesOut,
)
from app.schemas.customers import CustomerDetail, CustomerSummary
from app.schemas.health import HealthResponse, ReadinessResponse, RootResponse
from app.schemas.orders import OrderDetail, OrderItemOut, OrderSummary
from app.schemas.pagination import Page
from app.schemas.products import ProductDetail, ProductSummary
from app.schemas.sync_logs import SyncLogOut
from app.repositories.ai_metrics import CustomerMetricRow

PREFIX = "/api/v1"

DRAFT_CREATION_PATH = f"{PREFIX}/ai/communications/drafts"
COMMUNICATIONS_PATH = f"{PREFIX}/ai/communications"
COMMUNICATION_DETAIL_PATH = (
    f"{PREFIX}/ai/communications/{{communication_id}}"
)
COMMUNICATION_TRANSITION_PATH = (
    f"{PREFIX}/ai/communications/{{communication_id}}/transition"
)
INSIGHT_PATH = f"{PREFIX}/ai/customers/{{customer_id}}/insight"

# The complete API surface this increment is required to expose.
EXPECTED_API_PATHS = {
    f"{PREFIX}/customers",
    f"{PREFIX}/customers/{{customer_id}}",
    f"{PREFIX}/customers/{{customer_id}}/orders",
    f"{PREFIX}/orders",
    f"{PREFIX}/orders/{{order_id}}",
    f"{PREFIX}/products",
    f"{PREFIX}/products/{{product_id}}",
    f"{PREFIX}/analytics/customer-metrics",
    f"{PREFIX}/analytics/daily-sales",
    f"{PREFIX}/analytics/product-sales",
    f"{PREFIX}/analytics/guest-link-candidates",
    f"{PREFIX}/sync-logs",
    f"{PREFIX}/sync-logs/{{sync_log_id}}",
    f"{PREFIX}/sync/products",
    f"{PREFIX}/sync/customers",
    f"{PREFIX}/sync/orders",
    f"{PREFIX}/ai/segments/customers",
    f"{PREFIX}/ai/customers/{{customer_id}}/profile",
    f"{PREFIX}/ai/customers/{{customer_id}}/communication-options",
    INSIGHT_PATH,
    DRAFT_CREATION_PATH,
    COMMUNICATIONS_PATH,
    COMMUNICATION_DETAIL_PATH,
    COMMUNICATION_TRANSITION_PATH,
    f"{PREFIX}/ai/segments/summary",
    f"{PREFIX}/ai/status",
}

SYNC_API_PATHS = {
    f"{PREFIX}/sync/products",
    f"{PREFIX}/sync/customers",
    f"{PREFIX}/sync/orders",
}

# Every POST path in the current surface: the three sync runs, M6 draft
# creation, the M7 transition endpoint and the M8 insight endpoint. The M7
# detail path is GET+PATCH.
POST_API_PATHS = SYNC_API_PATHS | {
    DRAFT_CREATION_PATH,
    COMMUNICATION_TRANSITION_PATH,
    INSIGHT_PATH,
}
PATCH_API_PATHS = {COMMUNICATION_DETAIL_PATH}

AI_API_PATHS = {
    f"{PREFIX}/ai/segments/customers",
    f"{PREFIX}/ai/customers/{{customer_id}}/profile",
    f"{PREFIX}/ai/customers/{{customer_id}}/communication-options",
    INSIGHT_PATH,
    DRAFT_CREATION_PATH,
    COMMUNICATIONS_PATH,
    COMMUNICATION_DETAIL_PATH,
    COMMUNICATION_TRANSITION_PATH,
    f"{PREFIX}/ai/segments/summary",
    f"{PREFIX}/ai/status",
}

META_PATHS = {"/", "/health", "/health/ready"}

RESOURCE_TAGS = {"Customers", "Orders", "Products", "Analytics", "Sync Logs", "AI"}

# Fields that must never appear in an API response even though the rows
# behind them carry the values (raw payload, generated columns, reviewer
# identity, soft-deletion marker).
FORBIDDEN_RESPONSE_KEYS = {
    "raw_data",
    "email_normalized",
    "guest_identity_key",
    "billing_email_normalized",
    "billing_guest_key",
    "deleted_at",
    "link_reviewed_by",
}

# Every response schema ever returned by the application.
RESPONSE_SCHEMAS = (
    RootResponse,
    HealthResponse,
    ReadinessResponse,
    Page,
    CustomerSummary,
    CustomerDetail,
    OrderSummary,
    OrderDetail,
    OrderItemOut,
    ProductSummary,
    ProductDetail,
    CustomerMetricsOut,
    DailySalesOut,
    ProductSalesOut,
    GuestLinkCandidateOut,
    SyncLogOut,
    CustomerSegmentOut,
    CustomerProfileOut,
    CustomerSegmentPage,
    SegmentSummaryOut,
    CommunicationOptionOut,
    CommunicationOpenDraftOut,
    CommunicationOptionsOut,
    CommunicationDraftCreationOut,
    CommunicationDraftOut,
    CustomerInsightOut,
    InsightFactUsedOut,
    InsightObservationOut,
    InsightRecommendedActionOut,
    AIStatusOut,
)


def make_test_settings(
    api_v1_prefix: str = "/api/v1",
    nexacrm_sync_api_key: str | None = None,
) -> Settings:
    """Isolated settings; ``_env_file=None`` keeps ``backend/.env`` unread.

    The sync operator key stays unset by default (the unconfigured-key
    guard must fail closed with 503); positive AI-path tests opt in.
    """
    return Settings(
        _env_file=None,
        app_name="NexaCRM AI Test",
        app_env="testing",
        debug=False,
        cors_origins=["http://localhost:3000"],
        api_v1_prefix=api_v1_prefix,
        database_url="postgresql://nexa:unit-test-marker@db.example.test/nexacrm",
        nexacrm_sync_api_key=nexacrm_sync_api_key,
    )


def make_customer_row() -> Customer:
    """Transient customer row carrying internal-only attributes."""
    return Customer(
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
        billing_address={"city": "London"},
        shipping_address=None,
        is_paying_customer=True,
        email_opt_out=False,
        tags=["vip"],
        raw_data={"source": "woocommerce"},
        notes="Prefers email contact.",
        linked_customer_id=None,
        link_decision=None,
        link_reviewed_by=uuid4(),
        link_reviewed_at=None,
        woo_created_at=datetime(2025, 11, 2, 14, 5, 0),
        woo_modified_at=None,
        synced_at=None,
        created_at=datetime(2025, 11, 2, 14, 6, 0),
        updated_at=datetime(2025, 11, 3, 9, 0, 0),
    )


def make_order_item_row() -> OrderItem:
    """Transient line item row."""
    return OrderItem(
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
        updated_at=None,
    )


def make_order_row() -> Order:
    """Transient order row (with one line item) carrying internal-only
    generated billing columns."""
    return Order(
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
        billing_company=None,
        billing_email="ada@example.com",
        billing_email_normalized="ada@example.com",
        billing_guest_key=None,
        billing_phone=None,
        billing_address_1="12 Savile Row",
        billing_address_2=None,
        billing_city="London",
        billing_state="Greater London",
        billing_postcode="W1S 1BS",
        billing_country="GB",
        shipping_address={"city": "London"},
        woo_created_at=datetime(2025, 11, 20, 10, 0, 0),
        woo_modified_at=None,
        paid_at=None,
        completed_at=None,
        raw_data={"source": "woocommerce"},
        synced_at=None,
        created_at=datetime(2025, 11, 20, 10, 6, 0),
        updated_at=datetime(2025, 11, 20, 10, 7, 0),
        items=[make_order_item_row()],
    )


def make_product_row() -> Product:
    """Transient product row with a non-null ``deleted_at`` marker."""
    return Product(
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
        categories=[{"id": 27, "name": "Apparel"}],
        image_url="https://cdn.example.test/tee-m.jpg",
        deleted_at=datetime(2026, 1, 1, 0, 0, 0),
        raw_data={"source": "woocommerce"},
        woo_created_at=None,
        woo_modified_at=None,
        synced_at=None,
        created_at=datetime(2025, 11, 1, 8, 1, 0),
        updated_at=datetime(2025, 12, 5, 11, 30, 0),
    )


def make_customer_metrics_row() -> CustomerMetricsView:
    """Transient analytics view row."""
    return CustomerMetricsView(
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


def make_daily_sales_row() -> DailySalesView:
    """Transient analytics view row."""
    return DailySalesView(
        order_date_utc=date(2026, 1, 15),
        currency="USD",
        sales_order_count=7,
        gross_sales=Decimal("419.79"),
        refunded_amount=Decimal("10.00"),
        net_revenue=Decimal("409.79"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=1,
    )


def make_product_sales_row() -> ProductSalesView:
    """Transient analytics view row."""
    return ProductSalesView(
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


def make_guest_candidate_row() -> GuestLinkCandidateView:
    """Transient analytics view row."""
    return GuestLinkCandidateView(
        guest_customer_id=uuid4(),
        registered_customer_id=uuid4(),
        registered_woo_customer_id=101,
        match_basis="billing_email",
        guest_order_count=3,
    )


def make_sync_log_row() -> SyncLog:
    """Transient sync log row."""
    return SyncLog(
        id=uuid4(),
        entity_type="orders",
        sync_mode="incremental",
        triggered_by="scheduled",
        status="succeeded",
        started_at=datetime(2026, 1, 15, 3, 0, 0),
        finished_at=datetime(2026, 1, 15, 3, 4, 0),
        heartbeat_at=datetime(2026, 1, 15, 3, 4, 0),
        lease_seconds=600,
        modified_after=None,
        watermark_to=None,
        pages_fetched=4,
        records_fetched=210,
        records_created=12,
        records_updated=190,
        records_skipped=8,
        records_failed=0,
        error_message=None,
        error_details=None,
        created_at=datetime(2026, 1, 15, 3, 5, 0),
    )


#: Header carrying the operator key shared by the sync and AI routers.
SYNC_API_KEY_HEADER = "X-Sync-API-Key"


def make_ai_metric_row(
    customer_id: UUID | None = None,
    *,
    currency: str = "USD",
) -> CustomerMetricRow:
    """Transient ``v_customer_metrics`` row for the AI cohort loader.

    Order timestamps are timezone-aware, as the ``DateTime(timezone=True)``
    view columns deliver them.
    """
    return CustomerMetricRow(
        customer_id=customer_id or uuid4(),
        customer_type="registered",
        currency=currency,
        sales_order_count=3,
        gross_sales=Decimal("159.9700"),
        refunded_amount=Decimal("10.0000"),
        net_revenue=Decimal("149.9700"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=1,
        avg_net_order_value=Decimal("49.9900"),
        first_order_at=datetime(2025, 11, 2, 14, 5, 0, tzinfo=timezone.utc),
        last_order_at=datetime(2026, 1, 10, 9, 0, 0, tzinfo=timezone.utc),
        cancelled_order_count=0,
    )


def iter_json_keys(node: Any) -> Iterator[str]:
    """Yield every object key anywhere inside a decoded JSON payload."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from iter_json_keys(value)
    elif isinstance(node, list):
        for value in node:
            yield from iter_json_keys(value)


class ApiContractTestCase(unittest.TestCase):
    """Base fixture: integrated app, stub DB session, all repositories
    patched at their router import sites."""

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

        self.customer_repo_cls = self.enterContext(
            patch("app.api.v1.customers.CustomerRepository", autospec=True),
        )
        self.order_repo_cls = self.enterContext(
            patch("app.api.v1.orders.OrderRepository", autospec=True),
        )
        self.product_repo_cls = self.enterContext(
            patch("app.api.v1.products.ProductRepository", autospec=True),
        )
        self.analytics_repo_cls = self.enterContext(
            patch("app.api.v1.analytics.AnalyticsRepository", autospec=True),
        )
        self.sync_log_repo_cls = self.enterContext(
            patch("app.api.v1.sync_logs.SyncLogRepository", autospec=True),
        )

        # AI router repositories, patched at their own import sites.
        self.ai_repo_cls = self.enterContext(
            patch("app.api.v1.ai.AIMetricsRepository", autospec=True),
        )
        self.ai_customer_repo_cls = self.enterContext(
            patch("app.api.v1.ai.CustomerRepository", autospec=True),
        )
        self.ai_analytics_repo_cls = self.enterContext(
            patch("app.api.v1.ai.AnalyticsRepository", autospec=True),
        )
        self.ai_sync_log_repo_cls = self.enterContext(
            patch("app.api.v1.ai.SyncLogRepository", autospec=True),
        )

        self.ai_repo = self.ai_repo_cls.return_value
        self.ai_repo.load_customer_metric_rows = AsyncMock(return_value=[])
        self.ai_repo.resolve_primary_currency = AsyncMock(return_value=None)
        self.ai_customer_repo = self.ai_customer_repo_cls.return_value
        self.ai_customer_repo.get = AsyncMock(return_value=None)
        self.ai_analytics_repo = self.ai_analytics_repo_cls.return_value
        self.ai_analytics_repo.list_guest_link_candidates = AsyncMock(
            return_value=([], 0),
        )
        self.ai_sync_log_repo = self.ai_sync_log_repo_cls.return_value
        self.ai_sync_log_repo.list = AsyncMock(return_value=([], 0))

        self.customer_repo = self.customer_repo_cls.return_value
        self.customer_repo.list = AsyncMock(return_value=([], 0))
        self.customer_repo.get = AsyncMock(return_value=None)
        self.customer_repo.list_orders = AsyncMock(return_value=([], 0))
        self.order_repo = self.order_repo_cls.return_value
        self.order_repo.list = AsyncMock(return_value=([], 0))
        self.order_repo.get = AsyncMock(return_value=None)
        self.product_repo = self.product_repo_cls.return_value
        self.product_repo.list = AsyncMock(return_value=([], 0))
        self.product_repo.get = AsyncMock(return_value=None)
        self.analytics_repo = self.analytics_repo_cls.return_value
        self.analytics_repo.list_customer_metrics = AsyncMock(return_value=([], 0))
        self.analytics_repo.list_daily_sales = AsyncMock(return_value=([], 0))
        self.analytics_repo.list_product_sales = AsyncMock(return_value=([], 0))
        self.analytics_repo.list_guest_link_candidates = AsyncMock(
            return_value=([], 0),
        )
        self.sync_log_repo = self.sync_log_repo_cls.return_value
        self.sync_log_repo.list = AsyncMock(return_value=([], 0))
        self.sync_log_repo.get = AsyncMock(return_value=None)


class RouteSurfaceTests(ApiContractTestCase):
    """Structural contracts over the registered route table."""

    def api_paths(self) -> dict[str, set[str]]:
        """Return documented API paths and their HTTP methods.

        FastAPI 0.165 may expose included routers as internal wrapper objects
        in ``app.routes``. The generated OpenAPI document is the stable,
        public representation of the application's registered HTTP surface.
        """
        document = self.client.get("/openapi.json").json()
        return {
            path: set(operations)
            for path, operations in document["paths"].items()
            if path.startswith(f"{PREFIX}/")
        }

    def ai_operations(self) -> list[tuple[str, str]]:
        """Every AI path with the HTTP method(s) it actually exposes."""
        operations: list[tuple[str, str]] = []
        for path in sorted(AI_API_PATHS):
            if path in (
                DRAFT_CREATION_PATH,
                COMMUNICATION_TRANSITION_PATH,
                INSIGHT_PATH,
            ):
                operations.append(("post", path))
            elif path == COMMUNICATION_DETAIL_PATH:
                operations.append(("get", path))
                operations.append(("patch", path))
            else:
                operations.append(("get", path))
        return operations

    def concrete_ai_path(self, path: str) -> str:
        detail_id = UUID("00000000-0000-4000-8000-000000000401")
        return path.format(
            customer_id=detail_id,
            communication_id=detail_id,
        )

    def test_all_26_api_paths_are_registered(self) -> None:
        paths = self.api_paths()

        self.assertEqual(set(paths), EXPECTED_API_PATHS)
        self.assertEqual(len(paths), 26)

    def test_meta_routes_survive_integration(self) -> None:
        document = self.client.get("/openapi.json").json()
        meta_paths = {
            path
            for path in document["paths"]
            if not path.startswith(f"{PREFIX}/")
        }
        self.assertEqual(meta_paths, META_PATHS)
        self.assertEqual(len(meta_paths), 3)

    def test_resource_routes_expose_only_expected_methods(self) -> None:
        paths = self.api_paths()

        for path, methods in paths.items():
            with self.subTest(path=path):
                expected = (
                    {"post"} if path in POST_API_PATHS else {"get"}
                )
                if path in PATCH_API_PATHS:
                    expected.add("patch")
                self.assertEqual(methods, expected)

    def test_openapi_exposes_only_expected_http_methods(self) -> None:
        paths = self.api_paths()

        self.assertEqual(
            {path for path, methods in paths.items() if "post" in methods},
            POST_API_PATHS,
        )
        self.assertEqual(
            {path for path, methods in paths.items() if "patch" in methods},
            PATCH_API_PATHS,
        )
        self.assertEqual(
            {path for path, methods in paths.items() if methods == {"get"}},
            EXPECTED_API_PATHS - POST_API_PATHS - PATCH_API_PATHS,
        )

    def test_non_post_api_paths_reject_post_requests(self) -> None:
        detail_id = UUID("00000000-0000-4000-8000-000000000401")
        non_post_paths = EXPECTED_API_PATHS - POST_API_PATHS

        concrete_paths = [
            path.format(
                customer_id=detail_id,
                communication_id=detail_id,
                order_id=detail_id,
                product_id=detail_id,
                sync_log_id=detail_id,
            )
            for path in non_post_paths
        ]

        # All 20 non-POST paths made concrete, and every placeholder
        # was substituted.
        self.assertEqual(len(concrete_paths), 20)
        self.assertFalse(any("{" in path for path in concrete_paths))

        for path in concrete_paths:
            with self.subTest(path=path):
                response = self.client.post(path)
                self.assertEqual(response.status_code, 405)

    def test_get_only_api_paths_reject_patch_requests(self) -> None:
        response = self.client.patch(f"{PREFIX}/customers")
        self.assertEqual(response.status_code, 405)

        response = self.client.patch(f"{PREFIX}/orders")
        self.assertEqual(response.status_code, 405)

    def test_sync_paths_reject_get_requests(self) -> None:
        for path in SYNC_API_PATHS:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 405)

    def test_transition_path_rejects_get_requests(self) -> None:
        path = self.concrete_ai_path(COMMUNICATION_TRANSITION_PATH)
        response = self.client.get(path)
        self.assertEqual(response.status_code, 405)

    def test_sync_paths_require_the_api_key_before_database_access(self) -> None:
        for path in SYNC_API_PATHS:
            with self.subTest(path=path):
                response = self.client.post(path)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(self.db_session.execute.await_count, 0)

    def test_ai_paths_require_the_api_key_before_database_access(self) -> None:
        """The whole AI router is protected, GET endpoints included (D1).

        With no operator key configured the guard fails closed with 503
        before any repository is constructed or the session is used.
        """
        for method, path in self.ai_operations():
            with self.subTest(method=method, path=path):
                response = self.client.request(
                    method.upper(),
                    self.concrete_ai_path(path),
                    json={},
                )
                self.assertEqual(response.status_code, 503)
                self.assertEqual(self.db_session.execute.await_count, 0)
                self.assertEqual(
                    self.ai_repo.load_customer_metric_rows.await_count,
                    0,
                )

    def test_ai_paths_reject_missing_or_invalid_api_key(self) -> None:
        """Configured key plus a missing or wrong header gives 401."""
        keyed_app = create_app(
            make_test_settings(nexacrm_sync_api_key="contract-key"),
        )

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.db_session

        keyed_app.dependency_overrides[get_db] = override_get_db
        keyed_client = TestClient(keyed_app)
        self.addCleanup(keyed_client.close)

        for method, path in self.ai_operations():
            for headers in ({}, {SYNC_API_KEY_HEADER: "wrong-key"}):
                with self.subTest(
                    method=method,
                    path=path,
                    headers=headers,
                ):
                    response = keyed_client.request(
                        method.upper(),
                        self.concrete_ai_path(path),
                        headers=headers,
                        json={},
                    )
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(self.db_session.execute.await_count, 0)

    def test_api_prefix_comes_from_settings(self) -> None:
        """The prefix must not be hardcoded to /api/v1 in the app factory."""

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.db_session

        custom_app = create_app(make_test_settings(api_v1_prefix="/custom/v1"))
        custom_app.dependency_overrides[get_db] = override_get_db
        custom_client = TestClient(custom_app)
        self.addCleanup(custom_client.close)

        response = custom_client.get("/custom/v1/customers")
        self.assertEqual(response.status_code, 200)

        legacy = custom_client.get(f"{PREFIX}/customers")
        self.assertEqual(legacy.status_code, 404)


class OpenApiContractTests(ApiContractTestCase):
    """OpenAPI document contracts."""

    def test_operation_ids_are_unique(self) -> None:
        document = self.client.get("/openapi.json").json()

        operations = [
            operation
            for path_operations in document["paths"].values()
            for operation in path_operations.values()
        ]
        operation_ids = [op["operationId"] for op in operations]

        self.assertEqual(len(operation_ids), len(set(operation_ids)))
        # 27 API operations plus 3 meta endpoints.
        self.assertEqual(len(operation_ids), 30)

        api_operation_ids = [
            op["operationId"]
            for path, path_operations in document["paths"].items()
            if path.startswith(f"{PREFIX}/")
            for op in path_operations.values()
        ]
        self.assertEqual(len(api_operation_ids), 27)

    def test_openapi_documents_all_resource_tags(self) -> None:
        document = self.client.get("/openapi.json").json()

        tag_descriptions = {
            tag["name"]: tag.get("description", "")
            for tag in document["tags"]
        }
        self.assertTrue(
            RESOURCE_TAGS | {"meta"} <= set(tag_descriptions),
        )
        for name, description in tag_descriptions.items():
            with self.subTest(tag=name):
                self.assertTrue(description.strip())

        used_tags = {
            tag
            for path_operations in document["paths"].values()
            for operation in path_operations.values()
            for tag in operation.get("tags", [])
        }
        self.assertTrue(RESOURCE_TAGS <= used_tags)
        self.assertIn("meta", used_tags)


class PaginationContractTests(ApiContractTestCase):
    """Pagination envelope math across list endpoints."""

    def test_envelope_metadata_matches_totals(self) -> None:
        row = make_customer_row()
        self.customer_repo.list = AsyncMock(return_value=([row], 45))

        response = self.client.get(
            f"{PREFIX}/customers",
            params={"page": 2, "page_size": 20},
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["items"], [CustomerSummary.model_validate(row).model_dump(mode="json")])
        self.assertEqual(body["page"], 2)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_records"], 45)
        # ceil(45 / 20) == 3.
        self.assertEqual(body["total_pages"], 3)

    def test_out_of_range_page_returns_empty_items(self) -> None:
        self.customer_repo.list = AsyncMock(return_value=([], 45))

        response = self.client.get(
            f"{PREFIX}/customers",
            params={"page": 999},
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["items"], [])
        self.assertEqual(body["page"], 999)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_records"], 45)
        self.assertEqual(body["total_pages"], 3)

    def test_decimal_amounts_serialize_as_json_strings(self) -> None:
        """Amounts must arrive as strings that preserve the exact scale."""
        self.order_repo.list = AsyncMock(return_value=([make_order_row()], 1))

        response = self.client.get(f"{PREFIX}/orders")

        self.assertEqual(response.status_code, 200)
        item = response.json()["items"][0]
        self.assertEqual(item["total"], "59.97")
        self.assertEqual(item["net_total"], "49.97")
        self.assertEqual(item["refunded_total"], "10.00")

    def test_decimal_scales_survive_serialization(self) -> None:
        """The line item keeps its four-decimal scale, untouched."""
        order = make_order_row()
        self.order_repo.get = AsyncMock(return_value=order)

        response = self.client.get(f"{PREFIX}/orders/{order.id}")

        self.assertEqual(response.status_code, 200)
        items = response.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["unit_price"], "19.9900")
        self.assertEqual(items[0]["line_total"], "39.9800")

    def test_analytics_amounts_serialize_as_json_strings(self) -> None:
        self.analytics_repo.list_customer_metrics = AsyncMock(
            return_value=([make_customer_metrics_row()], 1),
        )
        self.analytics_repo.list_daily_sales = AsyncMock(
            return_value=([make_daily_sales_row()], 1),
        )

        metrics = self.client.get(f"{PREFIX}/analytics/customer-metrics")
        daily = self.client.get(f"{PREFIX}/analytics/daily-sales")

        self.assertEqual(metrics.status_code, 200)
        self.assertEqual(metrics.json()["items"][0]["gross_sales"], "159.97")
        self.assertEqual(metrics.json()["items"][0]["avg_net_order_value"], "49.99")
        self.assertEqual(daily.status_code, 200)
        self.assertEqual(daily.json()["items"][0]["net_revenue"], "409.79")


class FieldExposureContractTests(ApiContractTestCase):
    """No internal field or secret may ever appear in a response."""

    def test_response_schemas_exclude_internal_fields(self) -> None:
        for schema in RESPONSE_SCHEMAS:
            with self.subTest(schema=schema.__name__):
                self.assertFalse(
                    FORBIDDEN_RESPONSE_KEYS & set(schema.model_fields),
                )

    def test_responses_never_expose_internal_fields(self) -> None:
        """Hit every endpoint with rows that carry internal attributes."""
        customer = make_customer_row()
        order = make_order_row()
        product = make_product_row()
        self.customer_repo.list = AsyncMock(return_value=([customer], 1))
        self.customer_repo.get = AsyncMock(return_value=customer)
        self.customer_repo.list_orders = AsyncMock(return_value=([order], 1))
        self.order_repo.list = AsyncMock(return_value=([order], 1))
        self.order_repo.get = AsyncMock(return_value=order)
        self.product_repo.list = AsyncMock(return_value=([product], 1))
        self.product_repo.get = AsyncMock(return_value=product)
        self.analytics_repo.list_customer_metrics = AsyncMock(
            return_value=([make_customer_metrics_row()], 1),
        )
        self.analytics_repo.list_daily_sales = AsyncMock(
            return_value=([make_daily_sales_row()], 1),
        )
        self.analytics_repo.list_product_sales = AsyncMock(
            return_value=([make_product_sales_row()], 1),
        )
        self.analytics_repo.list_guest_link_candidates = AsyncMock(
            return_value=([make_guest_candidate_row()], 1),
        )
        self.sync_log_repo.list = AsyncMock(return_value=([make_sync_log_row()], 1))
        self.sync_log_repo.get = AsyncMock(return_value=make_sync_log_row())

        requests = (
            f"{PREFIX}/customers",
            f"{PREFIX}/customers/{customer.id}",
            f"{PREFIX}/customers/{customer.id}/orders",
            f"{PREFIX}/orders",
            f"{PREFIX}/orders/{order.id}",
            f"{PREFIX}/products",
            f"{PREFIX}/products/{product.id}",
            f"{PREFIX}/analytics/customer-metrics",
            f"{PREFIX}/analytics/daily-sales",
            f"{PREFIX}/analytics/product-sales",
            f"{PREFIX}/analytics/guest-link-candidates",
            f"{PREFIX}/sync-logs",
            f"{PREFIX}/sync-logs/{UUID('00000000-0000-4000-8000-000000000301')}",
        )

        for url in requests:
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertEqual(response.status_code, 200, response.text)
                present = FORBIDDEN_RESPONSE_KEYS & set(
                    iter_json_keys(response.json()),
                )
                self.assertEqual(present, set())

    def test_ai_responses_never_expose_internal_fields_or_pii(self) -> None:
        """Hit the AI endpoints with the key configured and data present.

        The engine rows themselves carry no PII, but the response is
        checked the same way as every other endpoint, plus the explicit
        email/phone ban of the AI contract (D11).
        """
        keyed_app = create_app(
            make_test_settings(nexacrm_sync_api_key="contract-key"),
        )

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.db_session

        keyed_app.dependency_overrides[get_db] = override_get_db
        keyed_client = TestClient(keyed_app)
        self.addCleanup(keyed_client.close)

        segment_row = make_ai_metric_row()
        self.ai_repo.load_customer_metric_rows = AsyncMock(
            return_value=[segment_row],
        )
        self.ai_repo.resolve_primary_currency = AsyncMock(return_value="USD")
        self.ai_customer_repo.get = AsyncMock(return_value=make_customer_row())
        self.ai_sync_log_repo.list = AsyncMock(
            return_value=([make_sync_log_row()], 1),
        )

        headers = {SYNC_API_KEY_HEADER: "contract-key"}
        requests = (
            f"{PREFIX}/ai/segments/customers",
            f"{PREFIX}/ai/segments/summary",
            f"{PREFIX}/ai/customers/{segment_row.customer_id}/profile",
        )

        for url in requests:
            with self.subTest(url=url):
                response = keyed_client.get(url, headers=headers)

                self.assertEqual(response.status_code, 200, response.text)
                present = FORBIDDEN_RESPONSE_KEYS & set(
                    iter_json_keys(response.json()),
                )
                self.assertEqual(present, set())
                # No email addresses or phone numbers anywhere in the payload.
                self.assertNotIn("@", response.text)
                for key in iter_json_keys(response.json()):
                    self.assertNotIn("phone", key)
                    self.assertNotIn("email", key.replace("email_opt_out", ""))

    def test_responses_do_not_expose_credentials(self) -> None:
        """Secrets loaded into settings must never surface in responses."""
        secret_settings = Settings(
            _env_file=None,
            app_name="NexaCRM AI Test",
            app_env="testing",
            debug=False,
            cors_origins=["http://localhost:3000"],
            database_url=(
                "postgresql://nexa:db-unit-test-secret@db.example.test/nexacrm"
            ),
            gemini_api_key="gemini-unit-test-secret",
            woocommerce_store_url="https://store-unit-test.example",
            woocommerce_consumer_key="woo-key-unit-test-secret",
            woocommerce_consumer_secret="woo-secret-unit-test-secret",
            nexacrm_sync_api_key="sync-unit-test-secret",
        )
        app = create_app(secret_settings)

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.db_session

        app.dependency_overrides[get_db] = override_get_db
        client = TestClient(app)
        self.addCleanup(client.close)

        markers = (
            "db-unit-test-secret",
            "gemini-unit-test-secret",
            "woo-key-unit-test-secret",
            "woo-secret-unit-test-secret",
            "store-unit-test.example",
            "sync-unit-test-secret",
        )
        urls = (
            "/",
            "/health",
            "/health/ready",
            "/openapi.json",
            f"{PREFIX}/customers",
            f"{PREFIX}/orders/{UUID('00000000-0000-4000-8000-000000000302')}",
            f"{PREFIX}/ai/segments/summary",
            f"{PREFIX}/ai/status",
        )

        for url in urls:
            with self.subTest(url=url):
                response = client.get(
                    url,
                    headers={SYNC_API_KEY_HEADER: "sync-unit-test-secret"},
                )

                # ``/ai/status`` fails closed here because AI is not enabled
                # in these settings; the 503 body must stay secret-free too.
                self.assertIn(response.status_code, (200, 404, 503))
                for marker in markers:
                    self.assertNotIn(marker, response.text)


class MetaEndpointContractTests(ApiContractTestCase):
    """Root and health endpoints after router integration."""

    def test_root_endpoint_remains_functional(self) -> None:
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "name": "NexaCRM AI Test",
                "version": APP_VERSION,
                "environment": "testing",
                "docs_url": "/docs",
                "health_url": "/health",
            },
        )

    def test_health_endpoint_remains_functional(self) -> None:
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "status": "ok",
                "service": "NexaCRM AI Test",
                "version": APP_VERSION,
                "environment": "testing",
            },
        )

    def test_readiness_returns_ready_when_database_responds(self) -> None:
        response = self.client.get("/health/ready")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ready")
        self.db_session.execute.assert_called_once()

    def test_readiness_returns_graceful_503_without_details(self) -> None:
        self.db_session.execute = AsyncMock(
            side_effect=RuntimeError(
                "connection refused to db-internal.example.test:5432",
            ),
        )

        response = self.client.get("/health/ready")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {
                "status": "unavailable",
                "service": "NexaCRM AI Test",
                "version": APP_VERSION,
                "environment": "testing",
            },
        )
        # Driver-level details must not leak into the response.
        self.assertNotIn("connection refused", response.text)


if __name__ == "__main__":
    unittest.main()
