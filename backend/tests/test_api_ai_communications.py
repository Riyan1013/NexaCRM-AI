"""Communication options API tests (AI Phase 3, M3).

End-to-end tests of ``GET /api/v1/ai/customers/{customer_id}/
communication-options`` through the full FastAPI application. Every
repository is faked at the router import site, so the real M2 eligibility
service and the real Phase 1 segmentation engine run against in-memory
rows: no database, no WooCommerce, no Gemini and no network.

The Phase 1 cohort mirrors the known deterministic vectors from the Phase 1
API tests (``as_of`` = 2026-11-30T00:00:00Z):

* C1 active loyal (6 orders, last order 5 days ago);
* C2 inactive at risk (3 orders, 51 days, lapsing_loyal);
* C3 active at risk (4 orders, 20 days, cadence_overdue);
* C4 inactive plain (1 order, 76 days);
* C6 guest with no purchase history.

Test groups
-----------
* ``CommunicationOptionsApiTestCase`` - shared keyed app, fake repositories
  and the single patched router clock.
* ``TestCommunicationOptionsSuccess`` - registered/guest responses, the
  approved response contract and purpose ordering.
* ``TestEligibilityOutcomes``         - opt-out (D14), inactive/at-risk
  win-back, active-without-at-risk, order-related eligibility and the
  non-draftable order path.
* ``TestOpenDrafts``                 - existing drafts are returned and
  reported as ``open_draft_exists``.
* ``TestNotFound``                   - unknown customer, missing order and
  foreign-owned order.
* ``TestOptionalOrderId``            - the query parameter is genuinely
  optional.
* ``TestAuthentication``             - 401 missing/wrong key, 503
  unconfigured key, and authentication before repository access.
* ``TestNoSideEffects``              - no Gemini call and no session writes.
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
from app.services.ai.communication_rules import (
    CATEGORY_ORDER_RELATED,
    CATEGORY_RETENTION,
    PURPOSE_ORDER_FOLLOW_UP,
    PURPOSE_ORDER_ISSUE_SUPPORT,
    PURPOSE_WIN_BACK,
    PURPOSES,
    REASON_CUSTOMER_OPTED_OUT,
    REASON_GUEST_PURPOSE_NOT_ALLOWED,
    REASON_NOT_INACTIVE_OR_AT_RISK,
    REASON_OPEN_DRAFT_EXISTS,
    REASON_ORDER_NOT_DRAFTABLE,
    REASON_ORDER_REQUIRED,
)

PREFIX = "/api/v1"
OPTIONS_URL = f"{PREFIX}/ai/customers/{{customer_id}}/communication-options"
SYNC_API_KEY_HEADER = "X-Sync-API-Key"
SYNC_API_KEY = "m3-unit-test-key"

AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)

CUSTOMER_ID = UUID("00000000-0000-4000-8000-000000000101")
OTHER_CUSTOMER_ID = UUID("00000000-0000-4000-8000-000000000102")
MISSING_CUSTOMER_ID = UUID("00000000-0000-4000-8000-00000000dead")

ACTIVE_LOYAL_ID = UUID("00000000-0000-4000-8000-000000000201")
INACTIVE_AT_RISK_ID = UUID("00000000-0000-4000-8000-000000000202")
ACTIVE_AT_RISK_ID = UUID("00000000-0000-4000-8000-000000000203")
INACTIVE_PLAIN_ID = UUID("00000000-0000-4000-8000-000000000204")
GUEST_ID = UUID("00000000-0000-4000-8000-000000000205")

ORDER_ID = UUID("00000000-0000-4000-8000-000000000301")
DRAFT_ID = UUID("00000000-0000-4000-8000-000000000401")


def at(year: int, month: int, day: int) -> datetime:
    """Midnight UTC on the given date."""
    return datetime(year, month, day, tzinfo=timezone.utc)


def metric_row(
    customer_id: UUID,
    *,
    customer_type: str = "registered",
    sales_order_count: int = 3,
    gross_sales: Decimal = Decimal("3000.0000"),
    refunded_amount: Decimal = Decimal("0.0000"),
    first_order_at: datetime | None = None,
    last_order_at: datetime | None = None,
    cancelled_order_count: int = 0,
) -> CustomerMetricRow:
    """A ``v_customer_metrics`` row for the real Phase 1 engine."""
    net_revenue = gross_sales - refunded_amount
    return CustomerMetricRow(
        customer_id=customer_id,
        customer_type=customer_type,
        currency="USD",
        sales_order_count=sales_order_count,
        gross_sales=gross_sales,
        refunded_amount=refunded_amount,
        net_revenue=net_revenue,
        fully_refunded_order_count=0,
        partially_refunded_order_count=0,
        avg_net_order_value=(
            gross_sales / sales_order_count if sales_order_count else None
        ),
        first_order_at=first_order_at,
        last_order_at=last_order_at,
        cancelled_order_count=cancelled_order_count,
    )


def cohort_rows() -> list[CustomerMetricRow]:
    """The deterministic Phase 1 cohort used by every test."""
    return [
        metric_row(
            ACTIVE_LOYAL_ID,
            sales_order_count=6,
            gross_sales=Decimal("6000.0000"),
            first_order_at=at(2026, 5, 1),
            last_order_at=at(2026, 11, 25),
        ),
        metric_row(
            INACTIVE_AT_RISK_ID,
            sales_order_count=3,
            gross_sales=Decimal("4500.0000"),
            first_order_at=at(2026, 7, 1),
            last_order_at=at(2026, 10, 10),
        ),
        metric_row(
            ACTIVE_AT_RISK_ID,
            sales_order_count=4,
            gross_sales=Decimal("4000.0000"),
            first_order_at=at(2026, 10, 25),
            last_order_at=at(2026, 11, 10),
        ),
        metric_row(
            INACTIVE_PLAIN_ID,
            sales_order_count=1,
            gross_sales=Decimal("1000.0000"),
            first_order_at=at(2026, 9, 15),
            last_order_at=at(2026, 9, 15),
        ),
        metric_row(
            GUEST_ID,
            customer_type="guest",
            sales_order_count=0,
            gross_sales=Decimal("0.0000"),
            first_order_at=None,
            last_order_at=None,
            cancelled_order_count=2,
        ),
    ]


def make_customer(
    customer_id: UUID,
    *,
    customer_type: str = "registered",
    email_opt_out: bool = False,
) -> SimpleNamespace:
    """The persisted-customer fields the endpoint is allowed to read."""
    return SimpleNamespace(
        id=customer_id,
        customer_type=customer_type,
        email_opt_out=email_opt_out,
    )


def make_order(
    order_id: UUID,
    *,
    customer_id: UUID,
    status: str = "processing",
) -> SimpleNamespace:
    """The persisted-order fields the endpoint is allowed to read."""
    return SimpleNamespace(
        id=order_id,
        customer_id=customer_id,
        status=status,
    )


def purposes_by_name(body: dict[str, object]) -> dict[str, dict[str, object]]:
    """Index the response purposes by their stable purpose name."""
    return {
        item["purpose"]: item
        for item in body["purposes"]  # type: ignore[index]
    }


class CommunicationOptionsApiTestCase(unittest.TestCase):
    """Keyed app, fake repositories, stub session and a fixed router clock."""

    def setUp(self) -> None:
        self.settings = Settings(
            _env_file=None,
            app_name="NexaCRM AI Test",
            app_env="testing",
            debug=False,
            cors_origins=["http://localhost:3000"],
            database_url=(
                "postgresql://nexa:unit-test-marker@db.example.test/nexacrm"
            ),
            nexacrm_sync_api_key=SYNC_API_KEY,
            ai_primary_currency="USD",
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

        self.customer_repo_cls = self.enterContext(
            patch("app.api.v1.ai.CustomerRepository", autospec=True),
        )
        self.order_repo_cls = self.enterContext(
            patch("app.api.v1.ai.OrderRepository", autospec=True),
        )
        self.ai_repo_cls = self.enterContext(
            patch("app.api.v1.ai.AIMetricsRepository", autospec=True),
        )
        self.communications_repo_cls = self.enterContext(
            patch("app.api.v1.ai.CommunicationsRepository", autospec=True),
        )
        self.clock = self.enterContext(
            patch("app.api.v1.ai._utc_now", return_value=AS_OF),
        )
        self.gemini_client_factory = self.enterContext(
            patch("app.api.v1.ai.get_gemini_client"),
        )

        self.customer_repo = self.customer_repo_cls.return_value
        self.customer_repo.get = AsyncMock(
            return_value=make_customer(INACTIVE_PLAIN_ID),
        )

        self.order_repo = self.order_repo_cls.return_value
        self.order_repo.get = AsyncMock(return_value=None)

        self.ai_repo = self.ai_repo_cls.return_value
        self.ai_repo.load_customer_metric_rows = AsyncMock(
            return_value=cohort_rows(),
        )
        self.ai_repo.resolve_primary_currency = AsyncMock(return_value="USD")

        self.communications_repo = self.communications_repo_cls.return_value
        self.communications_repo.get_open_draft = AsyncMock(return_value=None)
        self.communications_repo.get_latest_counted_win_back_created_at = (
            AsyncMock(return_value=None)
        )
        self.communications_repo.list_open_drafts = AsyncMock(return_value=[])

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def auth(self) -> dict[str, str]:
        return {SYNC_API_KEY_HEADER: SYNC_API_KEY}

    def url(self, customer_id: UUID) -> str:
        return OPTIONS_URL.format(customer_id=customer_id)

    def get(
        self,
        customer_id: UUID,
        *,
        headers: dict[str, str] | None = None,
        **params: object,
    ) -> object:
        return self.client.get(
            self.url(customer_id),
            headers=self.auth() if headers is None else headers,
            params=params or None,
        )

    def use_customer(
        self,
        customer_id: UUID,
        *,
        customer_type: str = "registered",
        email_opt_out: bool = False,
    ) -> SimpleNamespace:
        customer = make_customer(
            customer_id,
            customer_type=customer_type,
            email_opt_out=email_opt_out,
        )
        self.customer_repo.get = AsyncMock(return_value=customer)
        return customer

    def use_order(
        self,
        *,
        customer_id: UUID,
        status: str = "processing",
        order_id: UUID = ORDER_ID,
    ) -> SimpleNamespace:
        order = make_order(order_id, customer_id=customer_id, status=status)
        self.order_repo.get = AsyncMock(return_value=order)
        return order

    def assert_no_writes(self) -> None:
        """The endpoint must never mutate the session."""
        self.db_session.execute.assert_not_awaited()
        self.db_session.scalar.assert_not_called()
        for name in (
            "add",
            "add_all",
            "delete",
            "flush",
            "commit",
            "rollback",
            "merge",
            "refresh",
        ):
            getattr(self.db_session, name).assert_not_called()


class TestCommunicationOptionsSuccess(CommunicationOptionsApiTestCase):
    """The approved D.1 response contract."""

    def test_successful_registered_customer_response(self) -> None:
        self.use_customer(INACTIVE_PLAIN_ID)

        response = self.get(INACTIVE_PLAIN_ID)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(
            set(body),
            {
                "customer_id",
                "customer_type",
                "email_opt_out",
                "as_of",
                "purposes",
                "open_drafts",
                "warnings",
            },
        )
        self.assertEqual(body["customer_id"], str(INACTIVE_PLAIN_ID))
        self.assertEqual(body["customer_type"], "registered")
        self.assertFalse(body["email_opt_out"])
        self.assertEqual(datetime.fromisoformat(body["as_of"]), AS_OF)
        self.assertEqual(body["open_drafts"], [])
        self.assertEqual(body["warnings"], [])

        # M1 order: order_follow_up, order_issue_support, win_back.
        self.assertEqual(
            [item["purpose"] for item in body["purposes"]],
            list(PURPOSES),
        )
        by_purpose = purposes_by_name(body)
        self.assertEqual(
            by_purpose[PURPOSE_ORDER_FOLLOW_UP],
            {
                "purpose": PURPOSE_ORDER_FOLLOW_UP,
                "category": CATEGORY_ORDER_RELATED,
                "allowed": False,
                "reason_code": REASON_ORDER_REQUIRED,
            },
        )
        self.assertEqual(
            by_purpose[PURPOSE_ORDER_ISSUE_SUPPORT],
            {
                "purpose": PURPOSE_ORDER_ISSUE_SUPPORT,
                "category": CATEGORY_ORDER_RELATED,
                "allowed": False,
                "reason_code": REASON_ORDER_REQUIRED,
            },
        )
        self.assertEqual(
            by_purpose[PURPOSE_WIN_BACK],
            {
                "purpose": PURPOSE_WIN_BACK,
                "category": CATEGORY_RETENTION,
                "allowed": True,
                "reason_code": None,
            },
        )

        self.customer_repo.get.assert_awaited_once_with(INACTIVE_PLAIN_ID)
        self.order_repo.get.assert_not_awaited()
        self.ai_repo.load_customer_metric_rows.assert_awaited_once()
        self.communications_repo.list_open_drafts.assert_awaited_once_with(
            customer_id=INACTIVE_PLAIN_ID,
        )

    def test_guest_customer_response(self) -> None:
        self.use_customer(GUEST_ID, customer_type="guest")

        response = self.get(GUEST_ID)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["customer_type"], "guest")
        by_purpose = purposes_by_name(body)
        self.assertEqual(
            by_purpose[PURPOSE_ORDER_FOLLOW_UP]["reason_code"],
            REASON_ORDER_REQUIRED,
        )
        self.assertEqual(
            by_purpose[PURPOSE_ORDER_ISSUE_SUPPORT]["reason_code"],
            REASON_ORDER_REQUIRED,
        )
        self.assertEqual(
            by_purpose[PURPOSE_WIN_BACK]["reason_code"],
            REASON_GUEST_PURPOSE_NOT_ALLOWED,
        )
        # The guest gate runs before any communication lookup.
        self.communications_repo.get_open_draft.assert_not_awaited()
        self.communications_repo.list_open_drafts.assert_awaited_once()

    def test_response_contains_no_email_or_phone(self) -> None:
        self.use_customer(INACTIVE_PLAIN_ID)

        response = self.get(INACTIVE_PLAIN_ID)

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("@", response.text)
        self.assertNotIn("phone", response.text)
        self.assertNotIn(str(INACTIVE_PLAIN_ID) + "@", response.text)


class TestEligibilityOutcomes(CommunicationOptionsApiTestCase):
    """Deterministic eligibility rules exercised through the API."""

    def test_opted_out_customer_blocks_every_purpose(self) -> None:
        self.use_customer(INACTIVE_AT_RISK_ID, email_opt_out=True)
        self.use_order(customer_id=INACTIVE_AT_RISK_ID, status="completed")

        response = self.get(
            INACTIVE_AT_RISK_ID,
            order_id=str(ORDER_ID),
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["email_opt_out"])
        for item in body["purposes"]:
            with self.subTest(purpose=item["purpose"]):
                self.assertFalse(item["allowed"])
                self.assertEqual(
                    item["reason_code"],
                    REASON_CUSTOMER_OPTED_OUT,
                )
        # D14 is decided before any communication fact is read, even
        # though a valid order was supplied.
        self.order_repo.get.assert_awaited_once_with(ORDER_ID)
        self.communications_repo.get_open_draft.assert_not_awaited()
        cooldown_lookup = (
            self.communications_repo.get_latest_counted_win_back_created_at
        )
        cooldown_lookup.assert_not_awaited()
        self.communications_repo.list_open_drafts.assert_awaited_once()

    def test_inactive_customer_allows_win_back(self) -> None:
        self.use_customer(INACTIVE_AT_RISK_ID)

        response = self.get(INACTIVE_AT_RISK_ID)

        self.assertEqual(response.status_code, 200, response.text)
        win_back = purposes_by_name(response.json())[PURPOSE_WIN_BACK]
        self.assertTrue(win_back["allowed"])
        self.assertIsNone(win_back["reason_code"])

    def test_at_risk_active_customer_allows_win_back(self) -> None:
        self.use_customer(ACTIVE_AT_RISK_ID)

        response = self.get(ACTIVE_AT_RISK_ID)

        self.assertEqual(response.status_code, 200, response.text)
        win_back = purposes_by_name(response.json())[PURPOSE_WIN_BACK]
        self.assertTrue(win_back["allowed"])
        self.assertIsNone(win_back["reason_code"])

    def test_active_customer_without_at_risk_is_blocked_for_win_back(self) -> None:
        self.use_customer(ACTIVE_LOYAL_ID)

        response = self.get(ACTIVE_LOYAL_ID)

        self.assertEqual(response.status_code, 200, response.text)
        win_back = purposes_by_name(response.json())[PURPOSE_WIN_BACK]
        self.assertFalse(win_back["allowed"])
        self.assertEqual(
            win_back["reason_code"],
            REASON_NOT_INACTIVE_OR_AT_RISK,
        )

    def test_order_related_eligibility_with_valid_order(self) -> None:
        self.use_customer(ACTIVE_LOYAL_ID)
        self.use_order(customer_id=ACTIVE_LOYAL_ID, status="processing")

        response = self.get(
            ACTIVE_LOYAL_ID,
            order_id=str(ORDER_ID),
        )

        self.assertEqual(response.status_code, 200, response.text)
        by_purpose = purposes_by_name(response.json())
        for purpose in (
            PURPOSE_ORDER_FOLLOW_UP,
            PURPOSE_ORDER_ISSUE_SUPPORT,
        ):
            with self.subTest(purpose=purpose):
                self.assertTrue(by_purpose[purpose]["allowed"])
                self.assertIsNone(by_purpose[purpose]["reason_code"])
        self.assertEqual(
            by_purpose[PURPOSE_WIN_BACK]["reason_code"],
            REASON_NOT_INACTIVE_OR_AT_RISK,
        )
        self.order_repo.get.assert_awaited_once_with(ORDER_ID)
        draft_calls = [
            call.kwargs
            for call in self.communications_repo.get_open_draft.await_args_list
        ]
        self.assertEqual(
            draft_calls,
            [
                {
                    "customer_id": ACTIVE_LOYAL_ID,
                    "purpose": PURPOSE_ORDER_FOLLOW_UP,
                    "order_id": ORDER_ID,
                },
                {
                    "customer_id": ACTIVE_LOYAL_ID,
                    "purpose": PURPOSE_ORDER_ISSUE_SUPPORT,
                    "order_id": ORDER_ID,
                },
            ],
        )

    def test_non_draftable_order_is_reported(self) -> None:
        self.use_customer(ACTIVE_LOYAL_ID)
        self.use_order(customer_id=ACTIVE_LOYAL_ID, status="refunded")

        response = self.get(
            ACTIVE_LOYAL_ID,
            order_id=str(ORDER_ID),
        )

        self.assertEqual(response.status_code, 200, response.text)
        by_purpose = purposes_by_name(response.json())
        for purpose in (
            PURPOSE_ORDER_FOLLOW_UP,
            PURPOSE_ORDER_ISSUE_SUPPORT,
        ):
            with self.subTest(purpose=purpose):
                self.assertFalse(by_purpose[purpose]["allowed"])
                self.assertEqual(
                    by_purpose[purpose]["reason_code"],
                    REASON_ORDER_NOT_DRAFTABLE,
                )
        # Blocked order purposes need no communication lookup.
        self.communications_repo.get_open_draft.assert_not_awaited()


class TestOpenDrafts(CommunicationOptionsApiTestCase):
    """Existing drafts are returned and block duplicate generation."""

    def test_open_draft_is_returned_and_blocks_the_matching_purpose(self) -> None:
        self.use_customer(INACTIVE_PLAIN_ID)
        draft = SimpleNamespace(
            id=DRAFT_ID,
            purpose=PURPOSE_WIN_BACK,
            status="draft",
        )
        self.communications_repo.get_open_draft = AsyncMock(
            return_value=draft,
        )
        self.communications_repo.list_open_drafts = AsyncMock(
            return_value=[draft],
        )

        response = self.get(INACTIVE_PLAIN_ID)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        win_back = purposes_by_name(body)[PURPOSE_WIN_BACK]
        self.assertFalse(win_back["allowed"])
        self.assertEqual(
            win_back["reason_code"],
            REASON_OPEN_DRAFT_EXISTS,
        )
        self.assertEqual(
            body["open_drafts"],
            [
                {
                    "id": str(DRAFT_ID),
                    "purpose": PURPOSE_WIN_BACK,
                    "status": "draft",
                }
            ],
        )
        # The open draft takes precedence over the cooldown lookup.
        cooldown_lookup = (
            self.communications_repo.get_latest_counted_win_back_created_at
        )
        cooldown_lookup.assert_not_awaited()


class TestNotFound(CommunicationOptionsApiTestCase):
    """404 bodies carry the stable Phase 3 error codes."""

    def test_missing_customer_returns_404(self) -> None:
        self.customer_repo.get = AsyncMock(return_value=None)

        response = self.get(MISSING_CUSTOMER_ID)

        self.assertEqual(response.status_code, 404, response.text)
        body = response.json()
        self.assertEqual(body["error_code"], "customer_not_found")
        self.assertIn("not found", body["detail"])
        self.order_repo_cls.assert_not_called()
        self.ai_repo_cls.assert_not_called()
        self.communications_repo_cls.assert_not_called()
        self.assert_no_writes()

    def test_missing_order_returns_404(self) -> None:
        self.use_customer(ACTIVE_LOYAL_ID)
        self.order_repo.get = AsyncMock(return_value=None)

        response = self.get(
            ACTIVE_LOYAL_ID,
            order_id=str(ORDER_ID),
        )

        self.assertEqual(response.status_code, 404, response.text)
        body = response.json()
        self.assertEqual(body["error_code"], "order_not_found")
        self.assertIn("not found", body["detail"])
        self.ai_repo_cls.assert_not_called()
        self.communications_repo_cls.assert_not_called()
        self.assert_no_writes()

    def test_foreign_owned_order_returns_404(self) -> None:
        self.use_customer(ACTIVE_LOYAL_ID)
        self.use_order(customer_id=OTHER_CUSTOMER_ID)

        response = self.get(
            ACTIVE_LOYAL_ID,
            order_id=str(ORDER_ID),
        )

        self.assertEqual(response.status_code, 404, response.text)
        body = response.json()
        self.assertEqual(body["error_code"], "order_not_found")
        self.assertIn("not found", body["detail"])
        self.ai_repo_cls.assert_not_called()
        self.communications_repo_cls.assert_not_called()
        self.assert_no_writes()

    def test_malformed_order_id_returns_422(self) -> None:
        self.use_customer(ACTIVE_LOYAL_ID)

        response = self.get(
            ACTIVE_LOYAL_ID,
            order_id="not-a-uuid",
        )

        self.assertEqual(response.status_code, 422)


class TestOptionalOrderId(CommunicationOptionsApiTestCase):
    """The ``order_id`` query parameter is genuinely optional."""

    def test_without_order_id_order_purposes_are_order_required(self) -> None:
        self.use_customer(ACTIVE_LOYAL_ID)

        response = self.get(ACTIVE_LOYAL_ID)

        self.assertEqual(response.status_code, 200, response.text)
        by_purpose = purposes_by_name(response.json())
        for purpose in (
            PURPOSE_ORDER_FOLLOW_UP,
            PURPOSE_ORDER_ISSUE_SUPPORT,
        ):
            with self.subTest(purpose=purpose):
                self.assertEqual(
                    by_purpose[purpose]["reason_code"],
                    REASON_ORDER_REQUIRED,
                )
        self.order_repo.get.assert_not_awaited()
        self.communications_repo.get_open_draft.assert_not_awaited()

    def test_with_order_id_order_purposes_are_evaluated(self) -> None:
        self.use_customer(ACTIVE_LOYAL_ID)
        self.use_order(customer_id=ACTIVE_LOYAL_ID)

        response = self.get(
            ACTIVE_LOYAL_ID,
            order_id=str(ORDER_ID),
        )

        self.assertEqual(response.status_code, 200, response.text)
        by_purpose = purposes_by_name(response.json())
        self.assertTrue(by_purpose[PURPOSE_ORDER_FOLLOW_UP]["allowed"])
        self.assertTrue(by_purpose[PURPOSE_ORDER_ISSUE_SUPPORT]["allowed"])
        self.order_repo.get.assert_awaited_once_with(ORDER_ID)


class TestAuthentication(CommunicationOptionsApiTestCase):
    """Operator-key protection inherited from the AI router (D1)."""

    def test_missing_api_key_returns_401(self) -> None:
        response = self.client.get(self.url(INACTIVE_PLAIN_ID))

        self.assertEqual(response.status_code, 401, response.text)
        self.customer_repo_cls.assert_not_called()
        self.order_repo_cls.assert_not_called()
        self.ai_repo_cls.assert_not_called()
        self.communications_repo_cls.assert_not_called()
        self.db_session.execute.assert_not_awaited()

    def test_incorrect_api_key_returns_401(self) -> None:
        response = self.get(
            INACTIVE_PLAIN_ID,
            headers={SYNC_API_KEY_HEADER: "wrong-key"},
        )

        self.assertEqual(response.status_code, 401, response.text)
        self.customer_repo_cls.assert_not_called()
        self.ai_repo_cls.assert_not_called()
        self.communications_repo_cls.assert_not_called()
        self.db_session.execute.assert_not_awaited()

    def test_unconfigured_api_key_returns_503(self) -> None:
        settings = Settings(
            _env_file=None,
            app_name="NexaCRM AI Test",
            app_env="testing",
            debug=False,
            cors_origins=["http://localhost:3000"],
            database_url=(
                "postgresql://nexa:unit-test-marker@db.example.test/nexacrm"
            ),
            nexacrm_sync_api_key=None,
        )
        app = create_app(settings)

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.db_session

        app.dependency_overrides[get_db] = override_get_db
        client = TestClient(app)
        self.addCleanup(client.close)
        self.addCleanup(app.dependency_overrides.clear)

        response = client.get(self.url(INACTIVE_PLAIN_ID))

        self.assertEqual(response.status_code, 503, response.text)
        self.customer_repo_cls.assert_not_called()
        self.ai_repo_cls.assert_not_called()
        self.communications_repo_cls.assert_not_called()
        self.db_session.execute.assert_not_awaited()


class TestNoSideEffects(CommunicationOptionsApiTestCase):
    """The options endpoint makes no Gemini call and writes nothing."""

    def test_successful_request_has_no_gemini_call_or_database_write(
        self,
    ) -> None:
        self.use_customer(INACTIVE_PLAIN_ID)

        response = self.get(INACTIVE_PLAIN_ID)

        self.assertEqual(response.status_code, 200, response.text)
        self.gemini_client_factory.assert_not_called()
        self.assert_no_writes()
        # Only the read-only repository surface was used.
        self.communications_repo.list_open_drafts.assert_awaited_once()
        self.customer_repo.get.assert_awaited_once()

    def test_latest_counted_win_back_lookup_uses_the_single_as_of(
        self,
    ) -> None:
        self.use_customer(INACTIVE_PLAIN_ID)

        response = self.get(INACTIVE_PLAIN_ID)

        self.assertEqual(response.status_code, 200, response.text)
        self.clock.assert_called_once()
        call = (
            self.communications_repo
            .get_latest_counted_win_back_created_at.await_args
        )
        self.assertIsNotNone(call)
        self.assertEqual(call.kwargs["customer_id"], INACTIVE_PLAIN_ID)
        self.assertEqual(call.kwargs["until"], AS_OF)


if __name__ == "__main__":
    unittest.main()
