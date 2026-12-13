"""Draft-generation API tests (AI Phase 3, M6).

These are unittest-style ``TestClient`` tests through the full FastAPI
application. Repositories are faked at the M6 service import site, the Phase 1
profile service is replaced by a fixed segment, and the Gemini dependency is
a deterministic fake. No database, no network and no real Gemini call occurs.

Covered outcomes: new draft, idempotent existing draft (including the
under-lock race), one repair, deterministic fallback, opt-out and guest
rejections before Gemini, provider timeout mapping, win-back cooldown
re-checked under the lock, a lifecycle change re-checked under the lock,
real name/order-number substitution, provenance payload, and the privacy of
the exact content sent to Gemini.
"""

from __future__ import annotations

import unittest
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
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
from app.services.ai.validation import DraftOutput

PREFIX = "/api/v1"
DRAFT_URL = f"{PREFIX}/ai/communications/drafts"
SYNC_API_KEY = "m6-unit-test-key"
SYNC_API_KEY_HEADER = "X-Sync-API-Key"
AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)
CUSTOMER_ID = UUID("00000000-0000-4000-8000-000000000501")
ORDER_ID = UUID("00000000-0000-4000-8000-000000000502")
DRAFT_ID = UUID("00000000-0000-4000-8000-000000000503")
INSIGHT_ID = UUID("00000000-0000-4000-8000-000000000504")

VALID_SUBJECT = "We would love to see you again"
VALID_BODY = (
    "Hi {{first_name}},\n\nWe have missed you and wanted to check in. "
    "If you need anything from us, just reply and we will be glad to help."
    "\n\nWarm regards,\nThe team"
)
ORDER_BODY = (
    "Hi {{first_name}},\n\nThank you for your order {{order_number}}. "
    "We wanted to check that everything arrived as expected. If you need "
    "anything, simply reply to this message and we will help."
    "\n\nWarm regards,\nThe team"
)
INVALID_BODY = (
    "Hi {{first_name}},\n\nAct now for 50% off and free delivery today "
    "only. This is an unmissable offer, so do not wait.\n\nThe team"
)


def make_customer(
    *,
    customer_type: str = "registered",
    email_opt_out: bool = False,
) -> SimpleNamespace:
    """Persisted customer fields used by eligibility and redaction."""

    return SimpleNamespace(
        id=CUSTOMER_ID,
        customer_type=customer_type,
        email_opt_out=email_opt_out,
        first_name="Asha",
        last_name="Rao",
        email="asha@example.com",
        phone="+919876543210",
    )


def make_order() -> SimpleNamespace:
    """Persisted order fields used by order facts."""

    return SimpleNamespace(
        id=ORDER_ID,
        customer_id=CUSTOMER_ID,
        status="processing",
        woo_order_id=1042,
        woo_created_at=AS_OF - timedelta(days=5),
        items=[],
    )


def make_segment() -> SimpleNamespace:
    """The Phase 1 fields relied on by eligibility and win-back facts."""

    return SimpleNamespace(
        customer_id=CUSTOMER_ID,
        lifecycle_status="inactive",
        flags=(),
        at_risk_reasons=(),
        net_orders=2,
        days_since_last_order=40,
        rfm=None,
        primary_currency="USD",
    )


def make_draft_row(
    *,
    purpose: str,
    body: str,
    order_id: UUID | None = None,
    subject: str = VALID_SUBJECT,
) -> SimpleNamespace:
    """A persisted communication row as the service would return it."""

    return SimpleNamespace(
        id=DRAFT_ID,
        customer_id=CUSTOMER_ID,
        order_id=order_id,
        insight_id=INSIGHT_ID,
        channel="email",
        purpose=purpose,
        subject=subject,
        body=body,
        status="draft",
        generated_by="ai",
        reviewed_by=None,
        reviewed_at=None,
        sent_at=None,
        created_at=AS_OF,
        updated_at=AS_OF,
    )


def make_insight(
    *,
    source: str,
    model_name: str,
) -> SimpleNamespace:
    """A persisted provenance row used by the existing-draft path."""

    return SimpleNamespace(
        id=INSIGHT_ID,
        model_name=model_name,
        metrics_snapshot={"source": source},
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


def draft_output(body: str, *, rationale: str = "Re-engage the customer"):
    return DraftOutput(subject=VALID_SUBJECT, body=body, rationale=rationale)


class DraftApiTestCase(unittest.TestCase):
    """Keyed app with faked M6 repositories, segment and Gemini client."""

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
            gemini_api_key="m6-unit-test-gemini-key",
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

        self.customer = make_customer()
        self.order = make_order()
        self.segment = make_segment()
        self.create_calls: list[dict[str, Any]] = []

        self.customer_repo_cls = self.enterContext(
            patch(
                "app.services.ai.communications.CustomerRepository",
                autospec=True,
            ),
        )
        self.customer_repo = self.customer_repo_cls.return_value
        self.customer_repo.get = AsyncMock(return_value=self.customer)

        self.order_repo_cls = self.enterContext(
            patch(
                "app.services.ai.communications.OrderRepository",
                autospec=True,
            ),
        )
        self.order_repo = self.order_repo_cls.return_value
        self.order_repo.get = AsyncMock(return_value=self.order)

        self.segment_cls = self.enterContext(
            patch(
                "app.services.ai.communications.AIMetricsService",
                autospec=True,
            ),
        )
        self.segment_service = self.segment_cls.return_value
        self.segment_service.get_customer_profile = AsyncMock(
            return_value=self.segment,
        )

        self.communications_cls = self.enterContext(
            patch(
                "app.services.ai.communications.CommunicationsRepository",
                autospec=True,
            ),
        )
        self.communications = self.communications_cls.return_value
        self.communications.get_open_draft = AsyncMock(return_value=None)
        self.communications.get_latest_counted_win_back_created_at = (
            AsyncMock(return_value=None)
        )
        self.communications.list_purchased_items = AsyncMock(return_value=[])
        self.communications.acquire_request_lock = AsyncMock()
        self.communications.get_insight = AsyncMock(return_value=None)
        self.communications.create_ai_draft = AsyncMock(
            side_effect=self.create_ai_draft,
        )

        self.clock = self.enterContext(
            patch("app.api.v1.ai._utc_now", return_value=AS_OF),
        )

    async def create_ai_draft(self, **kwargs: Any):
        self.create_calls.append(kwargs)
        draft = make_draft_row(
            purpose=kwargs["purpose"],
            subject=kwargs["subject"],
            body=kwargs["body"],
            order_id=kwargs["order_id"],
        )
        insight = make_insight(
            source=kwargs["source"],
            model_name=kwargs["model_name"],
        )
        return draft, insight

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

    def post(
        self,
        client: TestClient,
        *,
        purpose: str = "win_back",
        order_id: UUID | None = None,
        issue_type: str | None = None,
    ):
        body: dict[str, object] = {
            "customer_id": str(CUSTOMER_ID),
            "purpose": purpose,
            "channel": "email",
            "tone": "friendly",
        }
        if order_id is not None:
            body["order_id"] = str(order_id)
        if issue_type is not None:
            body["issue_type"] = issue_type
        return client.post(DRAFT_URL, headers=self.auth(), json=body)


class TestDraftSuccess(DraftApiTestCase):
    """New drafts, substitution and provenance."""

    def test_new_win_back_returns_201_and_real_name(self) -> None:
        gemini = FakeGeminiClient([draft_output(VALID_BODY)])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertFalse(body["existing"])
        self.assertEqual(body["source"], "gemini")
        self.assertEqual(body["model_name"], "gemini-test-primary")
        self.assertEqual(body["draft"]["purpose"], "win_back")
        self.assertEqual(body["draft"]["status"], "draft")
        self.assertEqual(body["draft"]["generated_by"], "ai")
        self.assertEqual(body["draft"]["allowed_actions"], [
            "edit",
            "approve",
            "discard",
        ])
        self.assertIn("Hi Asha,", body["draft"]["body"])
        self.assertNotIn("{{", body["draft"]["body"])
        self.assertEqual(len(gemini.calls), 1)

        self.assertEqual(len(self.create_calls), 1)
        call = self.create_calls[0]
        self.assertEqual(call["source"], "gemini")
        self.assertEqual(call["model_name"], "gemini-test-primary")
        self.assertEqual(call["prompt_version"], "draft_v1")
        self.assertEqual(call["facts_snapshot"]["purpose"], "win_back")
        self.assertEqual(call["lint_snapshot"]["calls"], 1)
        self.assertFalse(call["lint_snapshot"]["fallback"])
        self.db_session.commit.assert_awaited_once()

    def test_order_follow_up_substitutes_order_number(self) -> None:
        gemini = FakeGeminiClient([draft_output(ORDER_BODY)])
        client = self.build_client(gemini)

        response = self.post(
            client,
            purpose="order_follow_up",
            order_id=ORDER_ID,
        )

        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertIn("Hi Asha,", body["draft"]["body"])
        self.assertIn("1042", body["draft"]["body"])
        self.assertNotIn("{{", body["draft"]["body"])
        self.assertEqual(body["draft"]["order_id"], str(ORDER_ID))
        self.assertEqual(
            self.communications.list_purchased_items.await_count,
            0,
        )


class TestExistingDraft(DraftApiTestCase):
    """The idempotent path and the under-lock race."""

    def test_existing_open_draft_returns_200_without_gemini(self) -> None:
        existing = make_draft_row(purpose="win_back", body="Hi Asha, hello.")
        self.communications.get_open_draft = AsyncMock(
            return_value=existing,
        )
        self.communications.get_insight = AsyncMock(
            return_value=make_insight(
                source="gemini",
                model_name="gemini-test-primary",
            ),
        )
        gemini = FakeGeminiClient([])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["existing"])
        self.assertEqual(body["source"], "gemini")
        self.assertEqual(body["draft"]["id"], str(DRAFT_ID))
        self.assertEqual(len(gemini.calls), 0)
        self.communications.acquire_request_lock.assert_not_awaited()
        self.db_session.commit.assert_not_awaited()

    def test_concurrent_request_finds_draft_under_lock(self) -> None:
        existing = make_draft_row(purpose="win_back", body="Hi Asha, hello.")
        self.communications.get_open_draft = AsyncMock(
            side_effect=[None, existing],
        )
        gemini = FakeGeminiClient([draft_output(VALID_BODY)])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["existing"])
        self.assertEqual(len(gemini.calls), 1)
        self.communications.acquire_request_lock.assert_awaited_once()
        self.assertEqual(self.create_calls, [])
        self.db_session.commit.assert_not_awaited()


class TestRepairAndFallback(DraftApiTestCase):
    """One content repair, then the deterministic template."""

    def test_invalid_output_is_repaired_with_codes_only(self) -> None:
        gemini = FakeGeminiClient([
            draft_output(INVALID_BODY),
            draft_output(VALID_BODY),
        ])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["source"], "gemini")
        self.assertEqual(len(gemini.calls), 2)
        repair_contents = gemini.calls[1]["contents"]
        self.assertIn("forbidden_commercial_term", repair_contents)
        self.assertNotIn("50% off", repair_contents)
        self.assertEqual(
            self.create_calls[0]["lint_snapshot"]["errors"],
            [
                "number_percentage",
                "forbidden_commercial_term",
            ],
        )
        self.assertTrue(self.create_calls[0]["lint_snapshot"]["repaired"])

    def test_second_invalid_output_uses_deterministic_fallback(self) -> None:
        gemini = FakeGeminiClient([
            draft_output(INVALID_BODY),
            draft_output(INVALID_BODY),
        ])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["source"], "deterministic_fallback")
        self.assertEqual(body["model_name"], "deterministic")
        self.assertEqual(len(gemini.calls), 2)
        self.assertIn("Hi Asha,", body["draft"]["body"])
        self.assertNotIn("{{", body["draft"]["body"])
        lint = self.create_calls[0]["lint_snapshot"]
        self.assertTrue(lint["fallback"])
        self.assertTrue(lint["errors"])

    def test_order_fallback_uses_integer_order_number(self) -> None:
        # ``woo_order_id`` is an integer, but the substitution contract is
        # textual; the service must render it before validation and fallback.
        gemini = FakeGeminiClient([
            draft_output(INVALID_BODY),
            draft_output(INVALID_BODY),
        ])
        client = self.build_client(gemini)

        response = self.post(
            client,
            purpose="order_follow_up",
            order_id=ORDER_ID,
        )

        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["source"], "deterministic_fallback")
        self.assertEqual(body["draft"]["purpose"], "order_follow_up")
        self.assertEqual(
            self.create_calls[0]["subject"],
            "Checking in on your order 1042",
        )
        self.assertIn("Hi Asha,", body["draft"]["body"])
        self.assertIn("1042", body["draft"]["subject"])
        self.assertNotIn("{{", body["draft"]["subject"])
        self.assertNotIn("{{", body["draft"]["body"])


class TestBlockedBeforeGemini(DraftApiTestCase):
    """Opt-out, guest and cooldown gates."""

    def test_opted_out_customer_is_blocked_before_gemini(self) -> None:
        self.customer = make_customer(email_opt_out=True)
        self.customer_repo.get = AsyncMock(return_value=self.customer)
        gemini = FakeGeminiClient([])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["error_code"], "customer_opted_out")
        self.assertEqual(len(gemini.calls), 0)
        self.create_calls.clear()

    def test_guest_win_back_is_blocked_before_gemini(self) -> None:
        self.customer = make_customer(customer_type="guest")
        self.customer_repo.get = AsyncMock(return_value=self.customer)
        gemini = FakeGeminiClient([])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "guest_purpose_not_allowed",
        )
        self.assertEqual(len(gemini.calls), 0)

    def test_cooldown_is_rechecked_under_the_lock(self) -> None:
        self.communications.get_latest_counted_win_back_created_at = (
            AsyncMock(side_effect=[None, AS_OF])
        )
        gemini = FakeGeminiClient([draft_output(VALID_BODY)])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["error_code"], "cooldown_active")
        self.assertEqual(len(gemini.calls), 1)
        self.communications.acquire_request_lock.assert_awaited_once()
        self.assertEqual(self.create_calls, [])
        self.db_session.commit.assert_not_awaited()


class TestRequestValidation(DraftApiTestCase):
    """D.3 request-shape and order-context failures."""

    def test_order_purpose_without_order_id_is_422(self) -> None:
        gemini = FakeGeminiClient([])
        client = self.build_client(gemini)

        response = self.post(client, purpose="order_follow_up")

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error_code"], "order_required")
        self.assertEqual(len(gemini.calls), 0)

    def test_win_back_with_order_context_is_422(self) -> None:
        gemini = FakeGeminiClient([])
        client = self.build_client(gemini)

        response = self.post(client, order_id=ORDER_ID)

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "order_context_not_allowed",
        )
        self.assertEqual(len(gemini.calls), 0)

    def test_issue_support_requires_issue_type(self) -> None:
        gemini = FakeGeminiClient([])
        client = self.build_client(gemini)

        response = self.post(
            client,
            purpose="order_issue_support",
            order_id=ORDER_ID,
        )

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error_code"], "issue_type_required")
        self.assertEqual(len(gemini.calls), 0)

    def test_missing_order_returns_404(self) -> None:
        self.order_repo.get = AsyncMock(return_value=None)
        gemini = FakeGeminiClient([])
        client = self.build_client(gemini)

        response = self.post(
            client,
            purpose="order_follow_up",
            order_id=ORDER_ID,
        )

        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["error_code"], "order_not_found")
        self.assertEqual(len(gemini.calls), 0)


class TestLockedRecheck(DraftApiTestCase):
    """Full eligibility is re-run inside the locked transaction."""

    def test_lifecycle_change_under_lock_blocks_persist(self) -> None:
        ineligible = make_segment()
        ineligible.lifecycle_status = "active"
        self.segment_service.get_customer_profile = AsyncMock(
            side_effect=[self.segment, ineligible],
        )
        gemini = FakeGeminiClient([draft_output(VALID_BODY)])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "not_inactive_or_at_risk",
        )
        self.assertEqual(len(gemini.calls), 1)
        self.communications.acquire_request_lock.assert_awaited_once()
        self.assertEqual(self.create_calls, [])
        self.db_session.commit.assert_not_awaited()


class TestGeminiErrorsAndPrivacy(DraftApiTestCase):
    """Provider failures surface; Gemini content contains no PII."""

    def test_timeout_maps_to_504_without_fallback(self) -> None:
        gemini = FakeGeminiClient([AITimeout()])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 504, response.text)
        self.assertEqual(response.json()["error_code"], "ai_timeout")
        self.assertEqual(self.create_calls, [])
        self.db_session.commit.assert_not_awaited()

    def test_gemini_content_excludes_identity_and_identifiers(self) -> None:
        gemini = FakeGeminiClient([draft_output(VALID_BODY)])
        client = self.build_client(gemini)

        response = self.post(client)

        self.assertEqual(response.status_code, 201, response.text)
        contents = gemini.calls[0]["contents"]
        for forbidden in (
            "Asha",
            "Rao",
            "asha@example.com",
            "+919876543210",
            str(CUSTOMER_ID),
        ):
            with self.subTest(value=forbidden):
                self.assertNotIn(forbidden, contents)


if __name__ == "__main__":
    unittest.main()
