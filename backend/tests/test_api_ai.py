"""AI Customer Intelligence API tests (Phase 1).

End-to-end tests of the three deterministic AI endpoints through the full
FastAPI application, with every repository patched at the router import
site: no database, no WooCommerce, no Gemini and no network. The operator
key is configured explicitly in the test settings (never ``backend/.env``).

The service and engine run for real behind the fake repository, so the
expectations exercise the whole deterministic pipeline. The cohort mirrors
the implementation plan's Section 4.7 worked vectors (``as_of`` =
2026-11-30T00:00:00Z, primary currency INR):

* C1 loyal active (6 orders, last order 5 days ago)  - active, returning;
* C2 lapsing loyal (3 orders, 51 days)               - inactive, at risk;
* C3 active but overdue (4 orders, 20 days)          - active, at risk;
* C4 inactive one-timer (1 order, 76 days)           - inactive, plain;
* C5 all refunded (2 fully refunded orders)          - no_net_value;
* C6 only cancelled, a guest (0 sales orders)        - no_purchase;
* C7 refund friction (35% refunded, 10 days)         - active, high risk;
* C8 dormant (3 orders, 243 days)                    - inactive, dormant.

Monetary cohort (positive INR net revenue): [1000, 3000, 4000, 4500,
6000, 6500] - 6 members, median 4250.0000, median-ratio method, so
M(C1)=3, M(C2)=3, M(C3)=3, M(C4)=1, M(C7)=4, M(C8)=2.

The router's clock helper (``app.api.v1.ai._utc_now``) is patched to the
fixed ``as_of`` so every outcome is deterministic.

Test groups
-----------
* ``TestSegmentListing``     - success, envelope, filters, sorting,
  pagination bounds, privacy, Decimal serialization, determinism.
* ``TestCustomerProfile``    - profile content, 404, existence
  short-circuit, privacy.
* ``TestSegmentSummary``     - counts, thresholds, cohort statistics,
  guest-link count, freshness (including the missing-data case and a
  still-running latest run), and the ``data_may_be_incomplete``
  warning rules (clean runs, each problematic status on either entity,
  both entities problematic, no runs at all).
* ``TestAuthentication``     - 503 unconfigured, 401 missing/wrong key,
  200 with the correct key, authentication before database access, and
  behaviour without Gemini configuration.
* ``AiStatusApiTestCase``    - Phase 2 ``GET /ai/status``: safe payload,
  freshness warnings, unavailable model, disabled/misconfigured 503s,
  operator-key protection and key non-disclosure.
"""

from __future__ import annotations

import unittest
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.session import get_db
from app.main import create_app
from app.repositories.ai_metrics import CustomerMetricRow
from app.repositories.sync_logs import SyncLogFilters
from app.services.ai.gemini_client import ModelAvailability, get_gemini_client
from app.services.ai.constants import (
    ACTIVE_MAX_DAYS_SINCE_LAST_ORDER,
    CADENCE_OVERDUE_INTERVAL_MULTIPLIER,
    DORMANT_DAYS_SINCE_LAST_ORDER,
    HIGH_RISK_MIN_REASONS,
    MONETARY_MIN_COHORT_SIZE,
    MONETARY_PERCENTILE_MIN_COHORT_SIZE,
    REFUND_FRICTION_MIN_REFUND_RATE,
)

PREFIX = "/api/v1"
SEGMENTS_URL = f"{PREFIX}/ai/segments/customers"
PROFILE_URL = f"{PREFIX}/ai/customers/{{customer_id}}/profile"
SUMMARY_URL = f"{PREFIX}/ai/segments/summary"
STATUS_URL = f"{PREFIX}/ai/status"

SYNC_API_KEY_HEADER = "X-Sync-API-Key"
SYNC_API_KEY = "ai-unit-test-key"

AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)


def at(year: int, month: int, day: int) -> datetime:
    """Midnight UTC on the given date."""
    return datetime(year, month, day, tzinfo=timezone.utc)


C1 = UUID("00000000-0000-4000-8000-000000000001")
C2 = UUID("00000000-0000-4000-8000-000000000002")
C3 = UUID("00000000-0000-4000-8000-000000000003")
C4 = UUID("00000000-0000-4000-8000-000000000004")
C5 = UUID("00000000-0000-4000-8000-000000000005")
C6 = UUID("00000000-0000-4000-8000-000000000006")
C7 = UUID("00000000-0000-4000-8000-000000000007")
C8 = UUID("00000000-0000-4000-8000-000000000008")

# The Section 4.7 cohort as ``AIMetricsRepository`` would return it.
COHORT_ROWS: tuple[CustomerMetricRow, ...] = (
    CustomerMetricRow(
        customer_id=C1,
        customer_type="registered",
        currency="INR",
        sales_order_count=6,
        gross_sales=Decimal("6000.0000"),
        refunded_amount=Decimal("0.0000"),
        net_revenue=Decimal("6000.0000"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=0,
        avg_net_order_value=Decimal("1000.0000"),
        first_order_at=at(2026, 5, 1),
        last_order_at=at(2026, 11, 25),
        cancelled_order_count=0,
    ),
    CustomerMetricRow(
        customer_id=C2,
        customer_type="registered",
        currency="INR",
        sales_order_count=3,
        gross_sales=Decimal("4500.0000"),
        refunded_amount=Decimal("0.0000"),
        net_revenue=Decimal("4500.0000"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=0,
        avg_net_order_value=Decimal("1500.0000"),
        first_order_at=at(2026, 7, 1),
        last_order_at=at(2026, 10, 10),
        cancelled_order_count=0,
    ),
    CustomerMetricRow(
        customer_id=C3,
        customer_type="registered",
        currency="INR",
        sales_order_count=4,
        gross_sales=Decimal("4000.0000"),
        refunded_amount=Decimal("0.0000"),
        net_revenue=Decimal("4000.0000"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=0,
        avg_net_order_value=Decimal("1000.0000"),
        first_order_at=at(2026, 10, 25),
        last_order_at=at(2026, 11, 10),
        cancelled_order_count=0,
    ),
    CustomerMetricRow(
        customer_id=C4,
        customer_type="registered",
        currency="INR",
        sales_order_count=1,
        gross_sales=Decimal("1000.0000"),
        refunded_amount=Decimal("0.0000"),
        net_revenue=Decimal("1000.0000"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=0,
        avg_net_order_value=Decimal("1000.0000"),
        first_order_at=at(2026, 9, 15),
        last_order_at=at(2026, 9, 15),
        cancelled_order_count=0,
    ),
    CustomerMetricRow(
        customer_id=C5,
        customer_type="registered",
        currency="INR",
        sales_order_count=2,
        gross_sales=Decimal("2000.0000"),
        refunded_amount=Decimal("2000.0000"),
        net_revenue=Decimal("0.0000"),
        fully_refunded_order_count=2,
        partially_refunded_order_count=0,
        avg_net_order_value=Decimal("0.0000"),
        first_order_at=at(2026, 8, 5),
        last_order_at=at(2026, 8, 5),
        cancelled_order_count=0,
    ),
    CustomerMetricRow(
        customer_id=C6,
        customer_type="guest",
        currency="INR",
        sales_order_count=0,
        gross_sales=Decimal("0.0000"),
        refunded_amount=Decimal("0.0000"),
        net_revenue=Decimal("0.0000"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=0,
        avg_net_order_value=None,
        first_order_at=None,
        last_order_at=None,
        cancelled_order_count=2,
    ),
    CustomerMetricRow(
        customer_id=C7,
        customer_type="registered",
        currency="INR",
        sales_order_count=2,
        gross_sales=Decimal("10000.0000"),
        refunded_amount=Decimal("3500.0000"),
        net_revenue=Decimal("6500.0000"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=0,
        avg_net_order_value=Decimal("3250.0000"),
        first_order_at=at(2026, 10, 1),
        last_order_at=at(2026, 11, 20),
        cancelled_order_count=0,
    ),
    CustomerMetricRow(
        customer_id=C8,
        customer_type="registered",
        currency="INR",
        sales_order_count=3,
        gross_sales=Decimal("3000.0000"),
        refunded_amount=Decimal("0.0000"),
        net_revenue=Decimal("3000.0000"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=0,
        avg_net_order_value=Decimal("1000.0000"),
        first_order_at=at(2026, 2, 10),
        last_order_at=at(2026, 4, 1),
        cancelled_order_count=0,
    ),
)


def make_sync_run(
    *,
    entity_type: str,
    status: str,
    started_at: datetime,
    finished_at: datetime | None,
) -> SimpleNamespace:
    """Latest-run row shape used by the freshness helper."""
    return SimpleNamespace(
        entity_type=entity_type,
        status=status,
        started_at=started_at,
        finished_at=finished_at,
    )


class AiApiTestCase(unittest.TestCase):
    """Base fixture: keyed app, stub session, patched router repositories
    and a patched clock, so every endpoint runs deterministically."""

    def setUp(self) -> None:
        self.settings = Settings(
            _env_file=None,
            app_name="NexaCRM AI Test",
            app_env="testing",
            debug=False,
            cors_origins=["http://localhost:3000"],
            database_url="postgresql://nexa:unit-test-marker@db.example.test/nexacrm",
            nexacrm_sync_api_key=SYNC_API_KEY,
        )
        self.app = create_app(self.settings)
        self.db_session = MagicMock()
        self.db_session.execute = AsyncMock()

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.db_session

        self.app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(self.app)
        self.addCleanup(self.app.dependency_overrides.clear)
        self.addCleanup(self.client.close)

        self.ai_repo_cls = self.enterContext(
            patch("app.api.v1.ai.AIMetricsRepository", autospec=True),
        )
        self.customer_repo_cls = self.enterContext(
            patch("app.api.v1.ai.CustomerRepository", autospec=True),
        )
        self.analytics_repo_cls = self.enterContext(
            patch("app.api.v1.ai.AnalyticsRepository", autospec=True),
        )
        self.sync_log_repo_cls = self.enterContext(
            patch("app.api.v1.ai.SyncLogRepository", autospec=True),
        )
        self.clock = self.enterContext(
            patch("app.api.v1.ai._utc_now", return_value=AS_OF),
        )

        self.ai_repo = self.ai_repo_cls.return_value
        self.ai_repo.load_customer_metric_rows = AsyncMock(
            return_value=list(COHORT_ROWS),
        )
        self.ai_repo.resolve_primary_currency = AsyncMock(return_value="INR")

        self.customer_repo = self.customer_repo_cls.return_value
        self.customer_repo.get = AsyncMock(return_value=object())

        self.analytics_repo = self.analytics_repo_cls.return_value
        self.analytics_repo.list_guest_link_candidates = AsyncMock(
            return_value=([], 4),
        )

        self.sync_log_repo = self.sync_log_repo_cls.return_value
        self.sync_log_repo.list = AsyncMock(return_value=([], 0))

    def auth(self) -> dict[str, str]:
        """Request headers carrying the configured operator key."""
        return {SYNC_API_KEY_HEADER: SYNC_API_KEY}

    def get(self, url: str, **kwargs: object) -> object:
        """GET with the operator key applied by default."""
        kwargs.setdefault("headers", self.auth())
        return self.client.get(url, **kwargs)


class TestSegmentListing(AiApiTestCase):
    """GET /ai/segments/customers: envelope, filters, sorting, pagination."""

    def test_successful_segment_listing(self) -> None:
        response = self.get(SEGMENTS_URL)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_records"], 8)
        self.assertEqual(body["total_pages"], 1)
        self.assertEqual(len(body["items"]), 8)
        # Default sort: highest primary-currency net revenue first,
        # zero-revenue ties broken by customer id (C5 < C6).
        self.assertEqual(
            [item["customer_id"] for item in body["items"]],
            [str(customer) for customer in (C7, C1, C2, C3, C8, C4, C5, C6)],
        )

    def test_listing_item_matches_the_approved_contract(self) -> None:
        response = self.get(SEGMENTS_URL)
        item = next(
            candidate
            for candidate in response.json()["items"]
            if candidate["customer_id"] == str(C2)
        )

        self.assertEqual(item["customer_type"], "registered")
        self.assertIsNone(item["first_name"])
        self.assertIsNone(item["last_name"])
        self.assertIsNone(item["country"])
        self.assertIsNone(item["email_opt_out"])
        self.assertEqual(item["lifecycle_status"], "inactive")
        self.assertEqual(item["flags"], ["returning", "at_risk"])
        self.assertEqual(item["at_risk_reasons"], ["lapsing_loyal"])
        self.assertEqual(item["risk_level"], "medium")
        self.assertEqual(
            item["rfm"],
            {
                "r": 3,
                "f": 3,
                "m": 3,
                "score": "R3F3M3",
                "total": 9,
                "m_low_confidence": False,
            },
        )
        self.assertEqual(
            item["metrics"],
            {
                "currency": "INR",
                "net_orders": 3,
                "gross_sales": "4500.0000",
                "refunded_amount": "0.0000",
                "net_revenue": "4500.0000",
                "days_since_last_order": 51,
                "avg_days_between_orders": "50.50",
            },
        )

    def test_lifecycle_status_filters(self) -> None:
        expectations = {
            "active": (C7, C1, C3),
            "inactive": (C2, C8, C4),
            "no_net_value": (C5,),
            "no_purchase": (C6,),
        }
        for status, expected in expectations.items():
            with self.subTest(status=status):
                response = self.get(
                    SEGMENTS_URL, params={"lifecycle_status": status}
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    [item["customer_id"] for item in response.json()["items"]],
                    [str(customer) for customer in expected],
                )

    def test_flag_filters(self) -> None:
        expectations = {
            "at_risk": (C7, C2, C3),
            "high_value": (C7,),
            "dormant": (C8,),
            "returning": (C7, C1, C2, C3, C8),
            "new_customer": (),
        }
        for flag, expected in expectations.items():
            with self.subTest(flag=flag):
                response = self.get(SEGMENTS_URL, params={"flag": flag})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    [item["customer_id"] for item in response.json()["items"]],
                    [str(customer) for customer in expected],
                )

    def test_risk_level_filters(self) -> None:
        expectations = {
            "high": (C7,),
            "medium": (C2, C3),
        }
        for level, expected in expectations.items():
            with self.subTest(level=level):
                response = self.get(SEGMENTS_URL, params={"risk_level": level})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    [item["customer_id"] for item in response.json()["items"]],
                    [str(customer) for customer in expected],
                )

    def test_customer_type_filters(self) -> None:
        guest = self.get(SEGMENTS_URL, params={"customer_type": "guest"})
        registered = self.get(
            SEGMENTS_URL, params={"customer_type": "registered"}
        )

        self.assertEqual(guest.status_code, 200)
        self.assertEqual(
            [item["customer_id"] for item in guest.json()["items"]], [str(C6)]
        )
        self.assertEqual(registered.status_code, 200)
        self.assertEqual(registered.json()["total_records"], 7)

    def test_combined_filters_narrow_the_result(self) -> None:
        response = self.get(
            SEGMENTS_URL,
            params={"lifecycle_status": "inactive", "flag": "at_risk"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["customer_id"] for item in response.json()["items"]], [str(C2)]
        )

    def test_invalid_filter_values_are_rejected(self) -> None:
        invalid = (
            {"lifecycle_status": "churned"},
            {"flag": "vip"},
            {"risk_level": "low"},
            {"customer_type": "anonymous"},
            {"sort": "churn_score"},
        )
        for params in invalid:
            with self.subTest(params=params):
                response = self.get(SEGMENTS_URL, params=params)
                self.assertEqual(response.status_code, 422)

    def test_sorting_orders_and_uuid_tiebreak(self) -> None:
        expectations = {
            # Highest net revenue first; C5 and C6 tie on zero and break
            # by customer id.
            "net_revenue": (C7, C1, C2, C3, C8, C4, C5, C6),
            # Highest R+F+M first; C3 and C7 tie on 11 and break by id;
            # unscored customers (C5, C6) sort last.
            "rfm_total": (C1, C3, C7, C2, C8, C4, C5, C6),
            # Fewest days since the last order first; customers without
            # an order (C6) sort last.
            "recency": (C1, C7, C3, C2, C4, C5, C8, C6),
        }
        for sort, expected in expectations.items():
            with self.subTest(sort=sort):
                response = self.get(SEGMENTS_URL, params={"sort": sort})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    [item["customer_id"] for item in response.json()["items"]],
                    [str(customer) for customer in expected],
                )

    def test_pagination_slices_and_envelope_math(self) -> None:
        response = self.get(
            SEGMENTS_URL, params={"page": 2, "page_size": 2}
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        # Sorted list is [C7, C1, C2, C3, C8, C4, C5, C6]; page 2 of
        # size 2 carries the third and fourth items.
        self.assertEqual(
            [item["customer_id"] for item in body["items"]], [str(C2), str(C3)]
        )
        self.assertEqual(body["page"], 2)
        self.assertEqual(body["page_size"], 2)
        self.assertEqual(body["total_records"], 8)
        self.assertEqual(body["total_pages"], 4)

    def test_out_of_range_page_returns_empty_items(self) -> None:
        response = self.get(SEGMENTS_URL, params={"page": 99, "page_size": 2})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["items"], [])
        self.assertEqual(body["page"], 99)
        self.assertEqual(body["total_records"], 8)
        self.assertEqual(body["total_pages"], 4)

    def test_page_size_maximum_is_enforced(self) -> None:
        oversized = self.get(SEGMENTS_URL, params={"page_size": 101})
        zero = self.get(SEGMENTS_URL, params={"page_size": 0})
        boundary = self.get(SEGMENTS_URL, params={"page_size": 100})

        self.assertEqual(oversized.status_code, 422)
        self.assertEqual(zero.status_code, 422)
        self.assertEqual(boundary.status_code, 200)
        self.assertEqual(boundary.json()["page_size"], 100)

    def test_page_number_minimum_is_enforced(self) -> None:
        response = self.get(SEGMENTS_URL, params={"page": 0})

        self.assertEqual(response.status_code, 422)

    def test_decimal_amounts_serialize_as_json_strings(self) -> None:
        response = self.get(SEGMENTS_URL)
        items = {
            item["customer_id"]: item for item in response.json()["items"]
        }

        self.assertEqual(items[str(C7)]["metrics"]["net_revenue"], "6500.0000")
        self.assertEqual(items[str(C7)]["metrics"]["gross_sales"], "10000.0000")
        self.assertEqual(items[str(C7)]["metrics"]["refunded_amount"], "3500.0000")
        self.assertEqual(
            items[str(C7)]["metrics"]["avg_days_between_orders"], "50.00"
        )
        for item in items.values():
            for field in ("gross_sales", "refunded_amount", "net_revenue"):
                if item["metrics"][field] is not None:
                    self.assertIsInstance(item["metrics"][field], str)

    def test_listing_contains_no_email_or_phone(self) -> None:
        response = self.get(SEGMENTS_URL)

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("@", response.text)
        self.assertNotIn("phone", response.text)

        def keys(node: object) -> set[str]:
            if isinstance(node, dict):
                found: set[str] = set()
                for key, value in node.items():
                    found.add(key)
                    found |= keys(value)
                return found
            if isinstance(node, list):
                found = set()
                for value in node:
                    found |= keys(value)
                return found
            return set()

        present = keys(response.json()) - {"email_opt_out"}
        self.assertFalse({key for key in present if "email" in key})
        self.assertFalse({key for key in present if "phone" in key})

    def test_listing_is_deterministic_across_calls(self) -> None:
        first = self.get(SEGMENTS_URL)
        second = self.get(SEGMENTS_URL)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json(), second.json())

    def test_guest_customers_are_never_merged(self) -> None:
        """Guest C6 stays its own customer with ``customer_type`` guest."""
        response = self.get(SEGMENTS_URL)

        items = {
            item["customer_id"]: item for item in response.json()["items"]
        }
        self.assertIn(str(C6), items)
        self.assertEqual(items[str(C6)]["customer_type"], "guest")
        # The cohort loader is called once per request - no per-customer
        # lookups that could re-implement guest linking.
        self.ai_repo.load_customer_metric_rows.assert_awaited_once()

    def test_configured_primary_currency_is_wired_into_phase1_endpoints(
        self,
    ) -> None:
        settings = self.settings.model_copy(
            update={"ai_primary_currency": "INR"},
        )
        app = create_app(settings)

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.db_session

        app.dependency_overrides[get_db] = override_get_db
        client = TestClient(app)
        self.addCleanup(client.close)

        for url in (
            SEGMENTS_URL,
            SUMMARY_URL,
            PROFILE_URL.format(customer_id=C2),
        ):
            with self.subTest(url=url):
                self.ai_repo.resolve_primary_currency.reset_mock()
                response = client.get(url, headers=self.auth())
                self.assertEqual(response.status_code, 200, response.text)
                self.ai_repo.resolve_primary_currency.assert_awaited_once_with(
                    configured_currency="INR",
                )


class TestCustomerProfile(AiApiTestCase):
    """GET /ai/customers/{customer_id}/profile."""

    def test_successful_customer_profile(self) -> None:
        response = self.get(PROFILE_URL.format(customer_id=C2))

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["customer_id"], str(C2))
        self.assertEqual(body["customer_type"], "registered")
        self.assertIsNone(body["first_name"])
        self.assertIsNone(body["last_name"])
        self.assertIsNone(body["country"])
        self.assertIsNone(body["email_opt_out"])
        self.assertEqual(body["lifecycle_status"], "inactive")
        self.assertEqual(body["flags"], ["returning", "at_risk"])
        self.assertEqual(body["at_risk_reasons"], ["lapsing_loyal"])
        self.assertEqual(body["risk_level"], "medium")
        self.assertEqual(body["data_warnings"], [])
        # The injected, timezone-aware calculation instant.
        self.assertEqual(datetime.fromisoformat(body["as_of"]), AS_OF)
        self.assertEqual(
            body["rfm"],
            {
                "r": 3,
                "f": 3,
                "m": 3,
                "score": "R3F3M3",
                "total": 9,
                "m_low_confidence": False,
            },
        )
        self.assertEqual(
            body["metrics"],
            {
                "currency": "INR",
                "net_orders": 3,
                "gross_sales": "4500.0000",
                "refunded_amount": "0.0000",
                "net_revenue": "4500.0000",
                "days_since_last_order": 51,
                "avg_days_between_orders": "50.50",
                "sales_order_count": 3,
                "first_order_at": "2026-07-01T00:00:00Z",
                "last_order_at": "2026-10-10T00:00:00Z",
                "refund_rate": "0.0000",
                "cancelled_order_count": 0,
                "fully_refunded_order_count": 0,
                "partially_refunded_order_count": 0,
            },
        )

    def test_high_risk_profile_carries_the_reasons(self) -> None:
        response = self.get(PROFILE_URL.format(customer_id=C7))

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["lifecycle_status"], "active")
        self.assertEqual(
            body["flags"], ["returning", "high_value", "at_risk"]
        )
        self.assertEqual(body["at_risk_reasons"], ["refund_friction"])
        self.assertEqual(body["risk_level"], "high")
        self.assertEqual(body["metrics"]["refund_rate"], "0.3500")

    def test_guest_profile_is_served_like_any_other(self) -> None:
        response = self.get(PROFILE_URL.format(customer_id=C6))

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["customer_type"], "guest")
        self.assertEqual(body["lifecycle_status"], "no_purchase")
        self.assertEqual(body["flags"], [])
        # The guest has an INR metrics row (cancelled orders only), so the
        # primary-currency figures exist and are zero; no order date exists.
        self.assertEqual(body["metrics"]["net_revenue"], "0.0000")
        self.assertIsNone(body["metrics"]["days_since_last_order"])
        self.assertIsNone(body["rfm"]["r"])

    def test_unknown_customer_returns_404(self) -> None:
        unknown = UUID("00000000-0000-4000-8000-00000000dead")
        self.customer_repo.get = AsyncMock(return_value=None)

        response = self.get(PROFILE_URL.format(customer_id=unknown))

        self.assertEqual(response.status_code, 404)
        self.assertIn("not found", response.json()["detail"])
        # Existence short-circuits before the cohort is loaded.
        self.ai_repo.load_customer_metric_rows.assert_not_awaited()

    def test_malformed_customer_id_returns_422(self) -> None:
        response = self.get(PROFILE_URL.format(customer_id="not-a-uuid"))

        self.assertEqual(response.status_code, 422)

    def test_profile_contains_no_email_or_phone(self) -> None:
        response = self.get(PROFILE_URL.format(customer_id=C2))

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("@", response.text)
        self.assertNotIn("phone", response.text)

    def test_decimal_serialization_remains_consistent(self) -> None:
        response = self.get(PROFILE_URL.format(customer_id=C7))

        self.assertEqual(response.status_code, 200)
        metrics = response.json()["metrics"]
        self.assertEqual(metrics["net_revenue"], "6500.0000")
        self.assertEqual(metrics["refund_rate"], "0.3500")
        self.assertEqual(metrics["avg_days_between_orders"], "50.00")


class TestSegmentSummary(AiApiTestCase):
    """GET /ai/segments/summary."""

    def test_summary_counts_match_the_engine(self) -> None:
        response = self.get(SUMMARY_URL)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(
            body["lifecycle_counts"],
            {"no_purchase": 1, "no_net_value": 1, "active": 3, "inactive": 3},
        )
        self.assertEqual(
            body["flag_counts"],
            {
                "new_customer": 0,
                "returning": 5,
                "high_value": 1,
                "dormant": 1,
                "at_risk": 3,
            },
        )
        self.assertEqual(body["risk_level_counts"], {"high": 1, "medium": 2})
        self.assertEqual(datetime.fromisoformat(body["as_of"]), AS_OF)

    def test_summary_reports_the_engine_cohort_statistics(self) -> None:
        response = self.get(SUMMARY_URL)

        self.assertEqual(response.status_code, 200)
        cohort = response.json()["monetary_cohort"]
        self.assertEqual(cohort["currency"], "INR")
        self.assertEqual(cohort["size"], 6)
        self.assertEqual(cohort["method"], "median_ratio")
        self.assertEqual(cohort["median"], "4250.0000")

    def test_summary_thresholds_come_from_constants(self) -> None:
        response = self.get(SUMMARY_URL)

        self.assertEqual(response.status_code, 200)
        thresholds = response.json()["thresholds"]
        self.assertEqual(
            thresholds["active_max_days_since_last_order"],
            ACTIVE_MAX_DAYS_SINCE_LAST_ORDER,
        )
        self.assertEqual(
            thresholds["dormant_days_since_last_order"],
            DORMANT_DAYS_SINCE_LAST_ORDER,
        )
        self.assertEqual(
            thresholds["monetary_min_cohort_size"], MONETARY_MIN_COHORT_SIZE
        )
        self.assertEqual(
            thresholds["monetary_percentile_min_cohort_size"],
            MONETARY_PERCENTILE_MIN_COHORT_SIZE,
        )
        self.assertEqual(
            thresholds["cadence_overdue_interval_multiplier"],
            str(CADENCE_OVERDUE_INTERVAL_MULTIPLIER),
        )
        self.assertEqual(
            thresholds["refund_friction_min_refund_rate"],
            str(REFUND_FRICTION_MIN_REFUND_RATE),
        )
        self.assertEqual(
            thresholds["high_risk_min_reasons"], HIGH_RISK_MIN_REASONS
        )
        self.assertEqual(
            thresholds["recency_score_bands"],
            [
                {"max_days": 14, "score": 5},
                {"max_days": 30, "score": 4},
                {"max_days": 60, "score": 3},
                {"max_days": 120, "score": 2},
            ],
        )
        self.assertEqual(
            thresholds["frequency_score_bands"],
            [
                {"max_net_orders": 1, "score": 1},
                {"max_net_orders": 2, "score": 2},
                {"max_net_orders": 3, "score": 3},
                {"max_net_orders": 5, "score": 4},
            ],
        )

    def test_summary_includes_guest_link_candidate_count(self) -> None:
        response = self.get(SUMMARY_URL)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["guest_link_candidate_count"], 4)
        # The count is fetched through the existing analytics repository
        # interface; candidates are only counted, never returned.
        self.analytics_repo.list_guest_link_candidates.assert_awaited_once_with(
            page=1, page_size=1,
        )

    def test_summary_reports_latest_sync_runs_regardless_of_status(self) -> None:
        customer_run = make_sync_run(
            entity_type="customers",
            status="partial",
            started_at=at(2026, 11, 28),
            finished_at=at(2026, 11, 28),
        )
        order_run = make_sync_run(
            entity_type="orders",
            status="running",
            started_at=at(2026, 11, 29),
            finished_at=None,
        )

        self.sync_log_repo.list = AsyncMock(
            side_effect=[
                ([customer_run], 5),
                ([order_run], 9),
            ]
        )

        response = self.get(SUMMARY_URL)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(
            body["customer_sync"],
            {
                "status": "partial",
                "started_at": "2026-11-28T00:00:00Z",
                "finished_at": "2026-11-28T00:00:00Z",
            },
        )
        # A still-running latest run is reported as-is, never as a success.
        self.assertEqual(
            body["order_sync"],
            {
                "status": "running",
                "started_at": "2026-11-29T00:00:00Z",
                "finished_at": None,
            },
        )
        # One newest-first lookup per entity, regardless of status.
        self.assertEqual(self.sync_log_repo.list.await_count, 2)
        self.sync_log_repo.list.assert_any_await(
            page=1,
            page_size=1,
            filters=SyncLogFilters(entity_type="customers"),
        )
        self.sync_log_repo.list.assert_any_await(
            page=1,
            page_size=1,
            filters=SyncLogFilters(entity_type="orders"),
        )

    def test_summary_with_succeeded_latest_runs_has_no_warnings(self) -> None:
        self.sync_log_repo.list = AsyncMock(
            side_effect=[
                (
                    [
                        make_sync_run(
                            entity_type="customers",
                            status="succeeded",
                            started_at=at(2026, 11, 28),
                            finished_at=at(2026, 11, 28),
                        )
                    ],
                    3,
                ),
                (
                    [
                        make_sync_run(
                            entity_type="orders",
                            status="succeeded",
                            started_at=at(2026, 11, 29),
                            finished_at=at(2026, 11, 29),
                        )
                    ],
                    7,
                ),
            ]
        )

        response = self.get(SUMMARY_URL)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["warnings"], [])

    def test_summary_warns_once_for_each_problematic_latest_status(
        self,
    ) -> None:
        for status in ("running", "partial", "failed", "abandoned"):
            for entity_type in ("customers", "orders"):
                with self.subTest(status=status, entity_type=entity_type):
                    healthy = make_sync_run(
                        entity_type=(
                            "orders"
                            if entity_type == "customers"
                            else "customers"
                        ),
                        status="succeeded",
                        started_at=at(2026, 11, 28),
                        finished_at=at(2026, 11, 28),
                    )
                    problematic = make_sync_run(
                        entity_type=entity_type,
                        status=status,
                        started_at=at(2026, 11, 29),
                        finished_at=(
                            None if status == "running" else at(2026, 11, 29)
                        ),
                    )
                    # The router looks up the customer run first.
                    runs = (
                        (problematic, healthy)
                        if entity_type == "customers"
                        else (healthy, problematic)
                    )
                    self.sync_log_repo.list = AsyncMock(
                        side_effect=[([runs[0]], 2), ([runs[1]], 5)],
                    )

                    response = self.get(SUMMARY_URL)

                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(
                        response.json()["warnings"],
                        ["data_may_be_incomplete"],
                    )

    def test_summary_with_both_syncs_problematic_warns_only_once(self) -> None:
        self.sync_log_repo.list = AsyncMock(
            side_effect=[
                (
                    [
                        make_sync_run(
                            entity_type="customers",
                            status="failed",
                            started_at=at(2026, 11, 28),
                            finished_at=at(2026, 11, 28),
                        )
                    ],
                    3,
                ),
                (
                    [
                        make_sync_run(
                            entity_type="orders",
                            status="abandoned",
                            started_at=at(2026, 11, 29),
                            finished_at=at(2026, 11, 29),
                        )
                    ],
                    7,
                ),
            ]
        )

        response = self.get(SUMMARY_URL)

        self.assertEqual(response.status_code, 200)
        warnings = response.json()["warnings"]
        self.assertEqual(warnings, ["data_may_be_incomplete"])
        self.assertEqual(len(warnings), 1)

    def test_summary_without_sync_runs_has_no_warnings(self) -> None:
        self.sync_log_repo.list = AsyncMock(return_value=([], 0))

        response = self.get(SUMMARY_URL)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["warnings"], [])

    def test_summary_without_sync_runs_reports_nulls(self) -> None:
        self.sync_log_repo.list = AsyncMock(return_value=([], 0))

        response = self.get(SUMMARY_URL)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(
            body["customer_sync"],
            {"status": None, "started_at": None, "finished_at": None},
        )
        self.assertEqual(
            body["order_sync"],
            {"status": None, "started_at": None, "finished_at": None},
        )

    def test_summary_with_empty_cohort_reports_honest_zeroes(self) -> None:
        self.ai_repo.load_customer_metric_rows = AsyncMock(return_value=[])
        self.ai_repo.resolve_primary_currency = AsyncMock(return_value=None)

        response = self.get(SUMMARY_URL)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(
            body["lifecycle_counts"],
            {"no_purchase": 0, "no_net_value": 0, "active": 0, "inactive": 0},
        )
        self.assertEqual(
            body["flag_counts"],
            {
                "new_customer": 0,
                "returning": 0,
                "high_value": 0,
                "dormant": 0,
                "at_risk": 0,
            },
        )
        self.assertEqual(body["risk_level_counts"], {"high": 0, "medium": 0})
        self.assertEqual(
            body["monetary_cohort"],
            {
                "currency": None,
                "size": 0,
                "method": "insufficient_data",
                "median": None,
            },
        )

    def test_summary_contains_no_email_or_phone(self) -> None:
        response = self.get(SUMMARY_URL)

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("@", response.text)
        self.assertNotIn("phone", response.text)


class FakeGeminiClient:
    """Dependency-override double for the Phase 2 status endpoint."""

    def __init__(self) -> None:
        self.availability = ModelAvailability(
            model="gemini-test-primary",
            available=True,
            checked_at=AS_OF,
            error_code=None,
        )
        self.check_availability = AsyncMock(return_value=self.availability)
        self.calls_used_today = 3
        self.budget_remaining = 97
        self.aclose = AsyncMock()


class AiStatusApiTestCase(unittest.TestCase):
    """GET /ai/status: safe operational payload, auth and fail-closed rules."""

    def build_settings(self, **overrides: object) -> Settings:
        values: dict[str, object] = {
            "_env_file": None,
            "app_name": "NexaCRM AI Test",
            "app_env": "testing",
            "debug": False,
            "cors_origins": ["http://localhost:3000"],
            "database_url": (
                "postgresql://nexa:unit-test-marker@db.example.test/nexacrm"
            ),
            "nexacrm_sync_api_key": SYNC_API_KEY,
            "ai_enabled": True,
            "gemini_api_key": "status-unit-test-key",
            "gemini_model": "gemini-test-primary",
            "gemini_fallback_model": "gemini-test-fallback",
            "ai_daily_call_budget": 100,
        }
        values.update(overrides)
        return Settings(**values)

    def build_client(
        self,
        settings: Settings,
    ) -> tuple[object, TestClient, FakeGeminiClient, MagicMock]:
        app = create_app(settings)
        db_session = MagicMock()
        db_session.execute = AsyncMock()

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield db_session

        fake = FakeGeminiClient()

        async def override_gemini_client() -> FakeGeminiClient:
            return fake

        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_gemini_client] = override_gemini_client
        client = TestClient(app)
        self.addCleanup(client.close)
        self.addCleanup(app.dependency_overrides.clear)
        return app, client, fake, db_session

    def setUp(self) -> None:
        self.settings = self.build_settings()
        (
            self.app,
            self.client,
            self.fake_client,
            self.db_session,
        ) = self.build_client(self.settings)

        self.sync_log_repo_cls = self.enterContext(
            patch("app.api.v1.ai.SyncLogRepository", autospec=True),
        )
        self.sync_log_repo = self.sync_log_repo_cls.return_value
        self.sync_log_repo.list = AsyncMock(return_value=([], 0))

    def auth(self) -> dict[str, str]:
        return {SYNC_API_KEY_HEADER: SYNC_API_KEY}

    def test_status_returns_safe_operational_payload(self) -> None:
        customer_run = make_sync_run(
            entity_type="customers",
            status="succeeded",
            started_at=at(2026, 11, 28),
            finished_at=at(2026, 11, 28),
        )
        order_run = make_sync_run(
            entity_type="orders",
            status="succeeded",
            started_at=at(2026, 11, 29),
            finished_at=at(2026, 11, 29),
        )
        self.sync_log_repo.list = AsyncMock(
            side_effect=[([customer_run], 1), ([order_run], 1)],
        )

        response = self.client.get(STATUS_URL, headers=self.auth())

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["enabled"])
        self.assertTrue(body["configured"])
        self.assertEqual(body["model"], "gemini-test-primary")
        self.assertEqual(body["fallback_model"], "gemini-test-fallback")
        self.assertTrue(body["available"])
        self.assertEqual(
            datetime.fromisoformat(body["availability_checked_at"]),
            AS_OF,
        )
        self.assertEqual(body["calls_used_today"], 3)
        self.assertEqual(body["daily_call_budget"], 100)
        self.assertEqual(body["budget_remaining"], 97)
        self.assertEqual(body["customer_sync"]["status"], "succeeded")
        self.assertEqual(body["order_sync"]["status"], "succeeded")
        self.assertEqual(body["warnings"], [])
        self.fake_client.check_availability.assert_awaited_once()
        # No secret or customer PII in the status payload.
        self.assertNotIn("status-unit-test-key", response.text)
        self.assertNotIn("@", response.text)
        self.assertNotIn("phone", response.text)

    def test_status_reports_freshness_warning(self) -> None:
        customer_run = make_sync_run(
            entity_type="customers",
            status="partial",
            started_at=at(2026, 11, 28),
            finished_at=at(2026, 11, 28),
        )
        order_run = make_sync_run(
            entity_type="orders",
            status="running",
            started_at=at(2026, 11, 29),
            finished_at=None,
        )
        self.sync_log_repo.list = AsyncMock(
            side_effect=[([customer_run], 1), ([order_run], 1)],
        )

        response = self.client.get(STATUS_URL, headers=self.auth())

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json()["warnings"],
            ["data_may_be_incomplete"],
        )

    def test_status_reports_unavailable_model_without_raising(self) -> None:
        self.fake_client.check_availability.return_value = ModelAvailability(
            model="gemini-test-primary",
            available=False,
            checked_at=AS_OF,
            error_code="ai_model_unavailable",
        )

        response = self.client.get(STATUS_URL, headers=self.auth())

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertFalse(body["available"])
        self.assertEqual(
            datetime.fromisoformat(body["availability_checked_at"]),
            AS_OF,
        )

    def test_status_disabled_returns_503_with_ai_disabled_code(self) -> None:
        settings = self.build_settings(ai_enabled=False)
        _app, client, fake, db_session = self.build_client(settings)

        response = client.get(STATUS_URL, headers=self.auth())

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error_code"], "AI_DISABLED")
        self.assertIn("disabled", response.json()["detail"])
        fake.check_availability.assert_not_awaited()
        self.assertEqual(db_session.execute.await_count, 0)

    def test_status_missing_key_returns_503_not_configured(self) -> None:
        settings = self.build_settings(gemini_api_key=None)
        _app, client, fake, _db_session = self.build_client(settings)

        response = client.get(STATUS_URL, headers=self.auth())

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error_code"], "ai_not_configured")
        fake.check_availability.assert_not_awaited()

    def test_status_requires_the_sync_api_key(self) -> None:
        for headers in ({}, {SYNC_API_KEY_HEADER: "wrong-key"}):
            with self.subTest(headers=headers):
                response = self.client.get(STATUS_URL, headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(self.db_session.execute.await_count, 0)
                self.fake_client.check_availability.assert_not_awaited()

    def test_status_fails_closed_when_sync_key_is_unconfigured(self) -> None:
        settings = self.build_settings(nexacrm_sync_api_key=None)
        _app, client, fake, _db_session = self.build_client(settings)

        response = client.get(STATUS_URL)

        self.assertEqual(response.status_code, 503)
        fake.check_availability.assert_not_awaited()

    def test_status_never_exposes_the_gemini_key(self) -> None:
        marker = "status-gemini-secret-marker"
        settings = self.build_settings(gemini_api_key=marker)
        _app, client, _fake, _db_session = self.build_client(settings)

        response = client.get(STATUS_URL, headers=self.auth())

        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(marker, response.text)


class TestAuthentication(AiApiTestCase):
    """Operator-key protection of the whole AI router (approved D1)."""

    def test_unconfigured_key_fails_closed_with_503(self) -> None:
        keyless_settings = Settings(
            _env_file=None,
            app_name="NexaCRM AI Test",
            app_env="testing",
            debug=False,
            cors_origins=["http://localhost:3000"],
            database_url="postgresql://nexa:unit-test-marker@db.example.test/nexacrm",
        )
        keyless_app = create_app(keyless_settings)

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.db_session

        keyless_app.dependency_overrides[get_db] = override_get_db
        keyless_client = TestClient(keyless_app)
        self.addCleanup(keyless_client.close)

        for url in (SEGMENTS_URL, SUMMARY_URL, PROFILE_URL.format(customer_id=C2)):
            with self.subTest(url=url):
                response = keyless_client.get(url)
                self.assertEqual(response.status_code, 503)

    def test_missing_or_invalid_api_key_returns_401(self) -> None:
        for headers in ({}, {SYNC_API_KEY_HEADER: "wrong-key"}):
            with self.subTest(headers=headers):
                response = self.client.get(SEGMENTS_URL, headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(self.db_session.execute.await_count, 0)
                self.ai_repo.load_customer_metric_rows.assert_not_awaited()

    def test_authentication_happens_before_database_access(self) -> None:
        self.client.get(SEGMENTS_URL, headers={SYNC_API_KEY_HEADER: "nope"})

        self.assertEqual(self.db_session.execute.await_count, 0)
        self.ai_repo_cls.assert_not_called()
        self.customer_repo_cls.assert_not_called()
        self.analytics_repo_cls.assert_not_called()
        self.sync_log_repo_cls.assert_not_called()

    def test_correct_api_key_is_accepted(self) -> None:
        for url in (SEGMENTS_URL, SUMMARY_URL, PROFILE_URL.format(customer_id=C2)):
            with self.subTest(url=url):
                response = self.client.get(url, headers=self.auth())
                self.assertEqual(response.status_code, 200)

    def test_endpoints_work_without_gemini_configuration(self) -> None:
        """Phase 1 is deterministic: no Gemini key is needed anywhere."""
        self.assertIsNone(self.settings.gemini_api_key)

        for url in (SEGMENTS_URL, SUMMARY_URL, PROFILE_URL.format(customer_id=C2)):
            with self.subTest(url=url):
                response = self.client.get(url, headers=self.auth())
                self.assertEqual(response.status_code, 200, response.text)


if __name__ == "__main__":
    unittest.main()
