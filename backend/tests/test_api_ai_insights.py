"""Customer-insight API tests (AI Phase 3, M8).

These are unittest-style ``TestClient`` tests through the full FastAPI
application. Repositories and the Phase 1 profile service are faked at the
M8 service import site, and the Gemini dependency is deterministic. No
database, network or real Gemini call occurs.
"""

from __future__ import annotations

import unittest
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.session import get_db
from app.main import create_app
from app.services.ai.errors import AITimeout
from app.services.ai.gemini_client import (
    GeminiResult,
    GeminiUsage,
    get_gemini_client,
)
from app.services.ai.insights import get_insight_cache
from app.services.ai.validation import (
    InsightObservation,
    InsightOutput,
    InsightRecommendedAction,
)

PREFIX = "/api/v1"
INSIGHT_URL = f"{PREFIX}/ai/customers/{{customer_id}}/insight"
SYNC_API_KEY = "m8-unit-test-key"
SYNC_API_KEY_HEADER = "X-Sync-API-Key"
AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)
CUSTOMER_ID = UUID("00000000-0000-4000-8000-000000000701")


def make_customer(
    *,
    customer_type: str = "registered",
    email_opt_out: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=CUSTOMER_ID,
        customer_type=customer_type,
        email_opt_out=email_opt_out,
        first_name="Asha",
        last_name="Rao",
        email="asha@example.com",
        phone="+919876543210",
    )


def make_segment(**overrides: Any) -> SimpleNamespace:
    data: dict[str, Any] = {
        "customer_id": CUSTOMER_ID,
        "customer_type": "registered",
        "as_of": AS_OF,
        "lifecycle_status": "inactive",
        "flags": ("dormant",),
        "at_risk_reasons": (),
        "risk_level": None,
        "rfm": None,
        "primary_currency": "USD",
        "net_orders": 2,
        "sales_order_count": 3,
        "days_since_last_order": 40,
        "first_order_at": AS_OF - timedelta(days=200),
        "last_order_at": AS_OF - timedelta(days=40),
        "avg_days_between_orders": Decimal("30.00"),
        "gross_sales": Decimal("300.00"),
        "refunded_amount": Decimal("20.00"),
        "net_revenue": Decimal("280.00"),
        "refund_rate": Decimal("0.0667"),
        "cancelled_order_count": 0,
        "fully_refunded_order_count": 0,
        "partially_refunded_order_count": 1,
        "data_warnings": (),
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def make_output(
    *,
    action: str = "draft_win_back",
    summary: str = "The customer has not ordered for 40 days.",
) -> InsightOutput:
    return InsightOutput(
        headline="Customer needs attention",
        summary=summary,
        observations=(
            InsightObservation(
                text="Lifecycle status: inactive.",
                supporting_facts=("lifecycle_status",),
            ),
            InsightObservation(
                text="Net orders: 2.",
                supporting_facts=("net_orders",),
            ),
        ),
        recommended_actions=(
            InsightRecommendedAction(
                action=action,
                rationale="The customer is inactive.",
            ),
        ),
    )


class FakeGeminiClient:
    """Deterministic stand-in for the Phase 2 structured client."""

    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []

    async def generate_structured(self, **kwargs: Any) -> GeminiResult:
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return GeminiResult(
            parsed=outcome,
            model_used="gemini-test-primary",
            usage=GeminiUsage(),
            latency_ms=1.0,
            attempts=1,
        )


class InsightApiTestCase(unittest.TestCase):
    """Keyed app with faked M8 repositories, segment and Gemini client."""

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
            ai_enabled=True,
            gemini_api_key="m8-unit-test-gemini-key",
            ai_primary_currency="USD",
        )
        self.app = create_app(self.settings)
        self.db_session = MagicMock()
        self.db_session.execute = AsyncMock()
        self.db_session.rollback = AsyncMock()
        self.db_session.commit = AsyncMock()

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.db_session

        self.app.dependency_overrides[get_db] = override_get_db
        self.addCleanup(self.app.dependency_overrides.clear)

        get_insight_cache().clear()
        self.addCleanup(get_insight_cache().clear)

        self.customer = make_customer()
        self.segment = make_segment()

        self.customer_repo_cls = self.enterContext(
            patch(
                "app.services.ai.insights.CustomerRepository",
                autospec=True,
            ),
        )
        self.customer_repo = self.customer_repo_cls.return_value
        self.customer_repo.get = AsyncMock(return_value=self.customer)

        self.segment_cls = self.enterContext(
            patch(
                "app.services.ai.insights.AIMetricsService",
                autospec=True,
            ),
        )
        self.segment_service = self.segment_cls.return_value
        self.segment_service.get_customer_profile = AsyncMock(
            return_value=self.segment,
        )

        self.communications_cls = self.enterContext(
            patch(
                "app.services.ai.insights.CommunicationsRepository",
                autospec=True,
            ),
        )
        self.communications = self.communications_cls.return_value
        self.communications.get_open_draft = AsyncMock(return_value=None)
        self.communications.get_latest_counted_win_back_created_at = (
            AsyncMock(return_value=None)
        )

        self.clock = self.enterContext(
            patch("app.api.v1.ai._utc_now", return_value=AS_OF),
        )

    def build_client(self, gemini: FakeGeminiClient) -> TestClient:
        async def override_gemini_client() -> FakeGeminiClient:
            return gemini

        self.app.dependency_overrides[get_gemini_client] = (
            override_gemini_client
        )
        client = TestClient(self.app)
        self.addCleanup(client.close)
        return client

    def auth(self) -> dict[str, str]:
        return {SYNC_API_KEY_HEADER: SYNC_API_KEY}

    def url(self, customer_id: UUID = CUSTOMER_ID) -> str:
        return INSIGHT_URL.format(customer_id=customer_id)

    def post(
        self,
        client: TestClient,
        *,
        body: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ):
        return client.post(
            self.url(),
            headers=headers if headers is not None else self.auth(),
            **({"json": body} if body is not None else {}),
        )


class TestInsightSuccess(InsightApiTestCase):
    """Happy paths, cache behaviour and the response contract."""

    def test_first_call_returns_a_gemini_insight(self) -> None:
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["customer_id"], str(CUSTOMER_ID))
        self.assertEqual(body["source"], "gemini")
        self.assertEqual(body["model_name"], "gemini-test-primary")
        self.assertFalse(body["cache_hit"])
        self.assertEqual(body["headline"], "Customer needs attention")
        self.assertEqual(len(body["observations"]), 2)
        self.assertEqual(len(body["recommended_actions"]), 1)
        self.assertTrue(body["recommended_actions"][0]["allowed"])
        self.assertIsNone(body["recommended_actions"][0]["reason_code"])
        self.assertEqual(body["warnings"], [])
        self.assertIn(
            "lifecycle_status",
            {fact["key"] for fact in body["facts_used"]},
        )
        self.assertEqual(
            datetime.fromisoformat(body["as_of"].replace("Z", "+00:00")),
            AS_OF,
        )
        self.assertEqual(len(gemini.calls), 1)

    def test_gemini_receives_the_approved_purpose_and_prompt(self) -> None:
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        self.post(client)

        call = gemini.calls[0]
        self.assertEqual(call["purpose"], "insight")
        self.assertEqual(call["prompt_version"], "insight_v1")
        self.assertIs(call["response_model"], InsightOutput)
        self.assertIn("lifecycle_status", call["contents"])

    def test_cache_hit_makes_zero_gemini_calls(self) -> None:
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        first = self.post(client)
        second = self.post(client)

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertFalse(first.json()["cache_hit"])
        self.assertTrue(second.json()["cache_hit"])
        self.assertEqual(first.json()["as_of"], second.json()["as_of"])
        self.assertEqual(len(gemini.calls), 1)

    def test_force_refresh_bypasses_the_cache(self) -> None:
        gemini = FakeGeminiClient([make_output(), make_output()])
        client = self.build_client(gemini)

        self.post(client)
        refreshed = self.post(client, body={"force_refresh": True})

        self.assertEqual(refreshed.status_code, 200, refreshed.text)
        self.assertFalse(refreshed.json()["cache_hit"])
        self.assertEqual(len(gemini.calls), 2)

    def test_cache_hit_recomputes_live_action_eligibility(self) -> None:
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        first = self.post(client)
        self.assertTrue(first.json()["recommended_actions"][0]["allowed"])

        # The opt-out flag changes after the narrative was cached.
        self.customer_repo.get.return_value = make_customer(
            email_opt_out=True
        )
        second = self.post(client)

        self.assertTrue(second.json()["cache_hit"])
        action = second.json()["recommended_actions"][0]
        self.assertFalse(action["allowed"])
        self.assertEqual(action["reason_code"], "customer_opted_out")
        self.assertEqual(len(gemini.calls), 1)

    def test_monitor_action_is_allowed_without_a_reason(self) -> None:
        gemini = FakeGeminiClient([make_output(action="monitor")])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 200, response.text)
        action = response.json()["recommended_actions"][0]
        self.assertEqual(action["action"], "monitor")
        self.assertTrue(action["allowed"])
        self.assertIsNone(action["reason_code"])

    def test_guest_win_back_is_blocked(self) -> None:
        self.customer_repo.get.return_value = make_customer(
            customer_type="guest"
        )
        self.segment_service.get_customer_profile.return_value = make_segment(
            customer_type="guest"
        )
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 200, response.text)
        action = response.json()["recommended_actions"][0]
        self.assertFalse(action["allowed"])
        self.assertEqual(action["reason_code"], "guest_purpose_not_allowed")


class TestInsightValidationAndFallback(InsightApiTestCase):
    """Content failures repair once and then fall back deterministically."""

    def test_invalid_output_after_repair_returns_the_fallback(self) -> None:
        invented = make_output(
            summary="The customer has not ordered for 41 days."
        )
        gemini = FakeGeminiClient([invented, invented])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["source"], "deterministic_fallback")
        self.assertEqual(body["model_name"], "deterministic")
        self.assertEqual(len(gemini.calls), 2)
        self.assertIn(
            "The customer has not ordered for 40 days.",
            body["summary"],
        )

    def test_repair_uses_stable_codes_only(self) -> None:
        invented = make_output(
            summary="The customer has not ordered for 41 days."
        )
        gemini = FakeGeminiClient([invented, invented])
        client = self.build_client(gemini)

        self.post(client)

        repair = gemini.calls[1]["contents"]
        self.assertIn("number_not_allowed", repair)
        self.assertNotIn("41 days", repair)

    def test_valid_repair_is_returned_as_gemini(self) -> None:
        invented = make_output(
            summary="The customer has not ordered for 41 days."
        )
        gemini = FakeGeminiClient([invented, make_output()])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["source"], "gemini")
        self.assertEqual(len(gemini.calls), 2)


class TestInsightErrors(InsightApiTestCase):
    """Unknown customers, provider errors and authentication."""

    def test_unknown_customer_returns_404(self) -> None:
        self.customer_repo.get.return_value = None
        gemini = FakeGeminiClient([])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error_code"], "customer_not_found")
        self.assertEqual(gemini.calls, [])

    def test_provider_timeout_keeps_its_mapped_error(self) -> None:
        gemini = FakeGeminiClient([AITimeout()])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 504)
        self.assertEqual(response.json()["error_code"], "ai_timeout")

    def test_unknown_body_field_is_rejected(self) -> None:
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        response = self.post(
            client,
            body={"force_refresh": False, "unexpected": True},
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(gemini.calls, [])

    def test_missing_api_key_is_rejected(self) -> None:
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        response = self.post(client, headers={})

        self.assertEqual(response.status_code, 401)
        self.assertEqual(gemini.calls, [])

    def test_wrong_api_key_is_rejected(self) -> None:
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        response = self.post(
            client,
            headers={SYNC_API_KEY_HEADER: "wrong-key"},
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(gemini.calls, [])


class TestInsightPrivacyAndReadOnly(InsightApiTestCase):
    """No identity in the provider payload and no database writes."""

    def test_provider_payload_excludes_identity(self) -> None:
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        self.post(client)

        contents = gemini.calls[0]["contents"]
        self.assertNotIn("Asha", contents)
        self.assertNotIn("Rao", contents)
        self.assertNotIn("asha@example.com", contents)
        self.assertNotIn("+919876543210", contents)
        self.assertNotIn(str(CUSTOMER_ID), contents)
        self.assertNotIn("first_order_at", contents)

    def test_response_excludes_contact_data(self) -> None:
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        text = self.post(client).text

        self.assertNotIn("asha@example.com", text)
        self.assertNotIn("+919876543210", text)

    def test_endpoint_never_commits(self) -> None:
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        self.post(client)

        self.db_session.commit.assert_not_called()
        self.assertGreaterEqual(self.db_session.rollback.await_count, 1)

    def test_endpoint_does_not_depend_on_order_repository(self) -> None:
        gemini = FakeGeminiClient([make_output()])
        client = self.build_client(gemini)

        self.post(client)

        self.segment_service.get_customer_profile.assert_awaited()
        self.customer_repo.get.assert_awaited()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
