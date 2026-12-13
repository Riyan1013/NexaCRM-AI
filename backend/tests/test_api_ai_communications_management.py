"""Draft-management API tests (AI Phase 3, M7).

Unittest-style ``TestClient`` tests through the full FastAPI application.
The M7 ``CommunicationsRepository`` and ``CustomerRepository`` are faked at
the service import site, so the real management service and state machine run
without a database, network or Gemini call.

Covered outcomes: review-queue filtering and pagination, detail 404s, human
edits (including edit-after-approve and light lint), every valid and invalid
transition, reviewer configuration, opt-out and guest rechecks, reviewer
audit fields, row-lock usage and rollback on rejection.
"""

from __future__ import annotations

import unittest
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.session import get_db
from app.main import create_app

PREFIX = "/api/v1"
COMMUNICATIONS_URL = f"{PREFIX}/ai/communications"
SYNC_API_KEY = "m7-unit-test-key"
SYNC_API_KEY_HEADER = "X-Sync-API-Key"
AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)
CUSTOMER_ID = UUID("00000000-0000-4000-8000-000000000601")
COMMUNICATION_ID = UUID("00000000-0000-4000-8000-000000000602")
REVIEWER_ID = UUID("00000000-0000-4000-8000-000000000603")

VALID_SUBJECT = "We would love to see you again"
VALID_BODY = (
    "Hi Asha,\n\nWe have missed you and wanted to check in. "
    "If you need anything from us, just reply and we will be glad to help."
    "\n\nWarm regards,\nThe team"
)


def make_settings(
    *,
    reviewer_id: UUID | None = REVIEWER_ID,
    api_key: str | None = SYNC_API_KEY,
) -> Settings:
    return Settings(
        _env_file=None,
        app_name="NexaCRM AI Test",
        app_env="testing",
        debug=False,
        cors_origins=["http://localhost:3000"],
        database_url=(
            "postgresql://nexa:unit-test-marker@db.example.test/nexacrm"
        ),
        nexacrm_sync_api_key=api_key,
        ai_reviewer_id=reviewer_id,
        ai_primary_currency="USD",
    )


def make_customer(
    *,
    customer_type: str = "registered",
    email_opt_out: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=CUSTOMER_ID,
        customer_type=customer_type,
        email_opt_out=email_opt_out,
    )


def make_communication(
    *,
    status: str = "draft",
    purpose: str = "win_back",
    subject: str | None = VALID_SUBJECT,
    body: str = VALID_BODY,
    reviewed_by: UUID | None = None,
    reviewed_at: datetime | None = None,
    sent_at: datetime | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=COMMUNICATION_ID,
        customer_id=CUSTOMER_ID,
        order_id=None,
        insight_id=None,
        channel="email",
        purpose=purpose,
        subject=subject,
        body=body,
        status=status,
        generated_by="ai",
        reviewed_by=reviewed_by,
        reviewed_at=reviewed_at,
        sent_at=sent_at,
        created_at=AS_OF,
        updated_at=AS_OF,
    )


class FakeCommunicationsRepository:
    """In-memory M7 repository fake; records every call."""

    def __init__(self) -> None:
        self.rows: dict[UUID, SimpleNamespace] = {}
        self.list_result: tuple[list[SimpleNamespace], int] = ([], 0)
        self.list_calls: list[dict[str, Any]] = []
        self.get_calls: list[UUID] = []
        self.lock_calls: list[UUID] = []
        self.update_calls: list[dict[str, Any]] = []
        self.approve_calls: list[dict[str, Any]] = []
        self.discard_calls: list[dict[str, Any]] = []
        self.mark_sent_calls: list[dict[str, Any]] = []

    async def list(self, **kwargs: Any) -> tuple[list[SimpleNamespace], int]:
        self.list_calls.append(kwargs)
        return self.list_result

    async def get(self, communication_id: UUID) -> SimpleNamespace | None:
        self.get_calls.append(communication_id)
        return self.rows.get(communication_id)

    async def get_for_update(
        self,
        communication_id: UUID,
    ) -> SimpleNamespace | None:
        self.lock_calls.append(communication_id)
        return self.rows.get(communication_id)

    async def update_draft_content(
        self,
        draft: SimpleNamespace,
        **kwargs: Any,
    ) -> SimpleNamespace:
        self.update_calls.append(kwargs)
        draft.subject = kwargs["subject"]
        draft.body = kwargs["body"]
        draft.status = "draft"
        draft.reviewed_by = None
        draft.reviewed_at = None
        draft.sent_at = None
        draft.updated_at = kwargs["updated_at"]
        return draft

    async def approve_draft(
        self,
        draft: SimpleNamespace,
        **kwargs: Any,
    ) -> SimpleNamespace:
        self.approve_calls.append(kwargs)
        draft.status = "approved"
        draft.reviewed_by = kwargs["reviewed_by"]
        draft.reviewed_at = kwargs["reviewed_at"]
        draft.sent_at = None
        draft.updated_at = kwargs["updated_at"]
        return draft

    async def discard_draft(
        self,
        draft: SimpleNamespace,
        **kwargs: Any,
    ) -> SimpleNamespace:
        self.discard_calls.append(kwargs)
        draft.status = "discarded"
        draft.updated_at = kwargs["updated_at"]
        return draft

    async def mark_draft_sent(
        self,
        draft: SimpleNamespace,
        **kwargs: Any,
    ) -> SimpleNamespace:
        self.mark_sent_calls.append(kwargs)
        draft.status = "sent"
        draft.sent_at = kwargs["sent_at"]
        draft.updated_at = kwargs["updated_at"]
        return draft


class ManagementApiTestCase(unittest.TestCase):
    """Keyed app with faked M7 repositories and a single patched clock."""

    def setUp(self) -> None:
        self.settings = make_settings()
        self.app = create_app(self.settings)
        self.session = MagicMock(name="AsyncSession")
        self.session.commit = AsyncMock()
        self.session.rollback = AsyncMock()

        async def override_get_db() -> AsyncIterator[MagicMock]:
            yield self.session

        self.app.dependency_overrides[get_db] = override_get_db
        self.addCleanup(self.app.dependency_overrides.clear)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

        self.repository = FakeCommunicationsRepository()
        repository_cls = self.enterContext(
            patch(
                "app.services.ai.communications.CommunicationsRepository",
                autospec=True,
            ),
        )
        repository_cls.return_value = self.repository

        self.customer = make_customer()
        customer_cls = self.enterContext(
            patch(
                "app.services.ai.communications.CustomerRepository",
                autospec=True,
            ),
        )
        self.customer_repo = customer_cls.return_value
        self.customer_repo.get = AsyncMock(return_value=self.customer)

        self.clock = self.enterContext(
            patch("app.api.v1.ai._utc_now", return_value=AS_OF),
        )

    def auth(self) -> dict[str, str]:
        return {SYNC_API_KEY_HEADER: SYNC_API_KEY}

    def client_for(self, settings: Settings) -> TestClient:
        """Build a second app sharing the same fake session and patches."""
        app = create_app(settings)
        app.dependency_overrides[get_db] = self.app.dependency_overrides[
            get_db
        ]
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def add_row(self, row: SimpleNamespace) -> SimpleNamespace:
        self.repository.rows[row.id] = row
        return row

    def get(self, url: str, *, headers: dict[str, str] | None = None):
        return self.client.get(url, headers=headers or self.auth())

    def patch_communication(
        self,
        *,
        json: dict[str, Any],
        communication_id: UUID = COMMUNICATION_ID,
    ):
        return self.client.patch(
            f"{COMMUNICATIONS_URL}/{communication_id}",
            headers=self.auth(),
            json=json,
        )

    def transition(
        self,
        action: str,
        *,
        communication_id: UUID = COMMUNICATION_ID,
    ):
        return self.client.post(
            f"{COMMUNICATIONS_URL}/{communication_id}/transition",
            headers=self.auth(),
            json={"action": action},
        )


class TestReviewQueue(ManagementApiTestCase):
    """D.4 list and D.5 detail."""

    def test_list_returns_page_metadata_and_filters_forwarded(self) -> None:
        draft = self.add_row(make_communication())
        approved = self.add_row(
            make_communication(
                status="approved",
                reviewed_by=REVIEWER_ID,
                reviewed_at=AS_OF,
            )
        )
        self.repository.list_result = ([draft, approved], 42)

        response = self.get(
            f"{COMMUNICATIONS_URL}"
            "?status=draft&customer_id="
            f"{CUSTOMER_ID}&purpose=win_back&page=2&page_size=5"
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["page"], 2)
        self.assertEqual(body["page_size"], 5)
        self.assertEqual(body["total_records"], 42)
        self.assertEqual(body["total_pages"], 9)
        self.assertEqual(len(body["items"]), 2)
        self.assertEqual(
            body["items"][0]["allowed_actions"],
            ["edit", "approve", "discard"],
        )
        self.assertEqual(
            body["items"][1]["allowed_actions"],
            ["edit", "discard", "mark_sent"],
        )
        self.assertEqual(
            self.repository.list_calls,
            [
                {
                    "status": "draft",
                    "customer_id": CUSTOMER_ID,
                    "purpose": "win_back",
                    "page": 2,
                    "page_size": 5,
                }
            ],
        )

    def test_list_without_filters_uses_defaults(self) -> None:
        self.repository.list_result = ([], 0)

        response = self.get(COMMUNICATIONS_URL)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["items"], [])
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(body["total_pages"], 0)
        self.assertEqual(
            self.repository.list_calls[0],
            {
                "status": None,
                "customer_id": None,
                "purpose": None,
                "page": 1,
                "page_size": 20,
            },
        )

    def test_list_rejects_invalid_filters_and_pagination(self) -> None:
        invalid_queries = (
            "?status=bogus",
            "?purpose=bogus",
            "?page=0",
            "?page_size=0",
            "?page_size=101",
            "?customer_id=not-a-uuid",
        )
        for query in invalid_queries:
            with self.subTest(query=query):
                response = self.get(f"{COMMUNICATIONS_URL}{query}")
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.repository.list_calls, [])

    def test_detail_returns_the_draft_object(self) -> None:
        self.add_row(make_communication())

        response = self.get(
            f"{COMMUNICATIONS_URL}/{COMMUNICATION_ID}"
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["id"], str(COMMUNICATION_ID))
        self.assertEqual(body["status"], "draft")
        self.assertEqual(body["generated_by"], "ai")
        self.assertEqual(
            self.repository.get_calls,
            [COMMUNICATION_ID],
        )

    def test_detail_unknown_is_stable_404(self) -> None:
        response = self.get(
            f"{COMMUNICATIONS_URL}/"
            "00000000-0000-4000-8000-000000000699"
        )

        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "communication_not_found",
        )

    def test_detail_rejects_malformed_uuid(self) -> None:
        response = self.get(f"{COMMUNICATIONS_URL}/not-a-uuid")

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.repository.get_calls, [])


class TestEditCommunication(ManagementApiTestCase):
    """D.6 human edit and light lint."""

    def test_edit_subject_only_keeps_body(self) -> None:
        row = self.add_row(make_communication())

        response = self.patch_communication(
            json={"subject": "  A newly edited subject  "},
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["subject"], "A newly edited subject")
        self.assertEqual(body["body"], VALID_BODY)
        self.assertEqual(body["status"], "draft")
        self.assertEqual(row.subject, "A newly edited subject")
        self.assertEqual(self.repository.lock_calls, [COMMUNICATION_ID])
        self.assertEqual(self.repository.get_calls, [])
        self.session.commit.assert_awaited_once()
        self.session.rollback.assert_not_awaited()

    def test_edit_body_only_keeps_subject(self) -> None:
        self.add_row(make_communication())
        new_body = "A short human-written body."

        response = self.patch_communication(json={"body": new_body})

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["subject"], VALID_SUBJECT)
        self.assertEqual(response.json()["body"], new_body)

    def test_edit_approved_returns_to_draft_and_clears_review(self) -> None:
        self.add_row(
            make_communication(
                status="approved",
                reviewed_by=REVIEWER_ID,
                reviewed_at=AS_OF,
            )
        )

        response = self.patch_communication(
            json={"subject": "Revised subject"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "draft")
        self.assertIsNone(body["reviewed_by"])
        self.assertIsNone(body["reviewed_at"])
        self.assertEqual(
            body["allowed_actions"],
            ["edit", "approve", "discard"],
        )
        self.session.commit.assert_awaited_once()

    def test_edit_rejects_sent_discarded_and_failed(self) -> None:
        for status in ("sent", "discarded", "failed"):
            with self.subTest(status=status):
                self.repository.rows.clear()
                self.add_row(make_communication(status=status))
                self.session.rollback.reset_mock()

                response = self.patch_communication(
                    json={"subject": "Cannot edit"},
                )

                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(
                    response.json()["error_code"],
                    "communication_not_editable",
                )
                self.session.rollback.assert_awaited_once()

    def test_edit_unknown_is_404(self) -> None:
        response = self.patch_communication(
            json={"subject": "No row"},
        )

        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "communication_not_found",
        )
        self.session.rollback.assert_awaited_once()

    def test_edit_light_lint_rejections(self) -> None:
        cases = (
            {"subject": ""},
            {"subject": "   "},
            {"subject": "x" * 101},
            {"subject": "Leftover {{first_name}}"},
            {"body": ""},
            {"body": "x" * 1201},
            {"body": "Leftover }} braces"},
        )
        for payload in cases:
            with self.subTest(payload=payload):
                self.repository.rows.clear()
                self.add_row(make_communication())

                response = self.patch_communication(json=payload)

                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(
                    response.json()["error_code"],
                    "draft_failed_validation",
                )
                self.session.rollback.assert_awaited_once()
                self.session.commit.reset_mock()
                self.session.rollback.reset_mock()

    def test_edit_body_minimum_m5_length_is_not_enforced(self) -> None:
        self.add_row(make_communication())

        response = self.patch_communication(json={"body": "Short."})

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["body"], "Short.")

    def test_edit_rejects_missing_or_extra_fields(self) -> None:
        for payload in ({}, {"subject": None, "body": None}, {"tone": "friendly"}):
            with self.subTest(payload=payload):
                response = self.patch_communication(json=payload)
                self.assertEqual(response.status_code, 422, response.text)

    def test_edit_generated_by_is_unchanged(self) -> None:
        self.add_row(make_communication())

        response = self.patch_communication(json={"body": "Human text."})

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["generated_by"], "ai")


class TestApproveTransition(ManagementApiTestCase):
    """D.7 approve rules, reviewer configuration and rechecks."""

    def test_approve_sets_reviewer_and_time(self) -> None:
        self.add_row(make_communication())

        response = self.transition("approve")

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "approved")
        self.assertEqual(body["reviewed_by"], str(REVIEWER_ID))
        self.assertEqual(
            datetime.fromisoformat(body["reviewed_at"]),
            AS_OF,
        )
        self.assertIsNone(body["sent_at"])
        self.assertEqual(
            body["allowed_actions"],
            ["edit", "discard", "mark_sent"],
        )
        self.assertEqual(
            self.repository.approve_calls,
            [
                {
                    "reviewed_by": REVIEWER_ID,
                    "reviewed_at": AS_OF,
                    "updated_at": AS_OF,
                }
            ],
        )
        self.session.commit.assert_awaited_once()

    def test_approve_without_reviewer_is_503(self) -> None:
        client = self.client_for(make_settings(reviewer_id=None))
        self.add_row(make_communication())

        response = client.post(
            f"{COMMUNICATIONS_URL}/{COMMUNICATION_ID}/transition",
            headers=self.auth(),
            json={"action": "approve"},
        )

        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "ai_reviewer_not_configured",
        )
        self.customer_repo.get.assert_not_awaited()
        self.assertEqual(self.repository.approve_calls, [])
        self.session.rollback.assert_awaited_once()

    def test_invalid_status_precedes_missing_reviewer_config(self) -> None:
        client = self.client_for(make_settings(reviewer_id=None))
        self.add_row(
            make_communication(
                status="approved",
                reviewed_by=REVIEWER_ID,
                reviewed_at=AS_OF,
            )
        )

        response = client.post(
            f"{COMMUNICATIONS_URL}/{COMMUNICATION_ID}/transition",
            headers=self.auth(),
            json={"action": "approve"},
        )

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "invalid_transition",
        )
        self.assertEqual(self.repository.approve_calls, [])
        self.session.rollback.assert_awaited_once()

    def test_discard_does_not_require_reviewer_config(self) -> None:
        client = self.client_for(make_settings(reviewer_id=None))
        self.add_row(make_communication())

        response = client.post(
            f"{COMMUNICATIONS_URL}/{COMMUNICATION_ID}/transition",
            headers=self.auth(),
            json={"action": "discard"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "discarded")
        self.session.commit.assert_awaited_once()

    def test_approve_rechecks_opt_out_inside_the_locked_transaction(self) -> None:
        self.customer_repo.get = AsyncMock(
            return_value=make_customer(email_opt_out=True),
        )
        self.add_row(make_communication())

        response = self.transition("approve")

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "customer_opted_out",
        )
        self.assertEqual(self.repository.lock_calls, [COMMUNICATION_ID])
        self.customer_repo.get.assert_awaited_once_with(CUSTOMER_ID)
        self.assertEqual(self.repository.approve_calls, [])
        self.session.rollback.assert_awaited_once()
        self.session.commit.assert_not_awaited()

    def test_approve_rechecks_guest_retention_restriction(self) -> None:
        self.customer_repo.get = AsyncMock(
            return_value=make_customer(customer_type="guest"),
        )
        self.add_row(make_communication(purpose="win_back"))

        response = self.transition("approve")

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "guest_purpose_not_allowed",
        )
        self.session.rollback.assert_awaited_once()

    def test_approve_allows_a_guest_order_purpose(self) -> None:
        self.customer_repo.get = AsyncMock(
            return_value=make_customer(customer_type="guest"),
        )
        self.add_row(make_communication(purpose="order_follow_up"))

        response = self.transition("approve")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "approved")

    def test_approve_rejects_a_non_draft_source_status(self) -> None:
        for status in ("approved", "sent", "discarded", "failed"):
            with self.subTest(status=status):
                self.repository.rows.clear()
                self.add_row(make_communication(status=status))

                response = self.transition("approve")

                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(
                    response.json()["error_code"],
                    "invalid_transition",
                )
                self.assertEqual(self.repository.approve_calls, [])
                self.session.rollback.assert_awaited_once()
                self.session.rollback.reset_mock()

    def test_approve_rechecks_light_lint(self) -> None:
        cases = (
            {"subject": "   "},
            {"subject": None},
            {"body": "Leftover {{first_name}}"},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                self.repository.rows.clear()
                self.add_row(make_communication(**overrides))

                response = self.transition("approve")

                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(
                    response.json()["error_code"],
                    "draft_failed_validation",
                )
                self.session.rollback.assert_awaited_once()
                self.session.rollback.reset_mock()


class TestDiscardTransition(ManagementApiTestCase):
    """D.7 discard: no reviewer or opt-out requirements."""

    def test_discard_a_draft(self) -> None:
        self.add_row(make_communication())

        response = self.transition("discard")

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "discarded")
        self.assertEqual(body["allowed_actions"], [])
        self.assertEqual(
            self.repository.discard_calls,
            [{"updated_at": AS_OF}],
        )
        self.customer_repo.get.assert_not_awaited()
        self.session.commit.assert_awaited_once()

    def test_discard_approved_preserves_reviewer_audit_fields(self) -> None:
        self.add_row(
            make_communication(
                status="approved",
                reviewed_by=REVIEWER_ID,
                reviewed_at=AS_OF,
            )
        )

        response = self.transition("discard")

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "discarded")
        self.assertEqual(body["reviewed_by"], str(REVIEWER_ID))
        self.assertEqual(
            datetime.fromisoformat(body["reviewed_at"]),
            AS_OF,
        )

    def test_discard_works_after_opt_out_without_a_reviewer(self) -> None:
        self.customer_repo.get = AsyncMock(
            return_value=make_customer(email_opt_out=True, customer_type="guest"),
        )
        self.add_row(make_communication(purpose="win_back"))

        response = self.transition("discard")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "discarded")
        self.customer_repo.get.assert_not_awaited()

    def test_discard_rejects_sent_discarded_and_failed(self) -> None:
        for status in ("sent", "discarded", "failed"):
            with self.subTest(status=status):
                self.repository.rows.clear()
                self.add_row(make_communication(status=status))

                response = self.transition("discard")

                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(
                    response.json()["error_code"],
                    "invalid_transition",
                )
                self.session.rollback.assert_awaited_once()
                self.session.rollback.reset_mock()


class TestMarkSentTransition(ManagementApiTestCase):
    """D.7 mark_sent records an external human send only."""

    def test_mark_sent_sets_sent_at_and_preserves_reviewer(self) -> None:
        self.add_row(
            make_communication(
                status="approved",
                reviewed_by=REVIEWER_ID,
                reviewed_at=AS_OF,
            )
        )

        response = self.transition("mark_sent")

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "sent")
        self.assertEqual(datetime.fromisoformat(body["sent_at"]), AS_OF)
        self.assertEqual(body["reviewed_by"], str(REVIEWER_ID))
        self.assertEqual(
            datetime.fromisoformat(body["reviewed_at"]),
            AS_OF,
        )
        self.assertEqual(
            body["allowed_actions"],
            [],
        )
        self.assertEqual(
            self.repository.mark_sent_calls,
            [{"sent_at": AS_OF, "updated_at": AS_OF}],
        )
        self.session.commit.assert_awaited_once()

    def test_mark_sent_rechecks_opt_out(self) -> None:
        self.customer_repo.get = AsyncMock(
            return_value=make_customer(email_opt_out=True),
        )
        self.add_row(
            make_communication(
                status="approved",
                reviewed_by=REVIEWER_ID,
                reviewed_at=AS_OF,
            )
        )

        response = self.transition("mark_sent")

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "customer_opted_out",
        )
        self.assertEqual(self.repository.mark_sent_calls, [])
        self.session.rollback.assert_awaited_once()

    def test_mark_sent_rechecks_guest_restriction(self) -> None:
        self.customer_repo.get = AsyncMock(
            return_value=make_customer(customer_type="guest"),
        )
        self.add_row(
            make_communication(
                status="approved",
                purpose="win_back",
                reviewed_by=REVIEWER_ID,
                reviewed_at=AS_OF,
            )
        )

        response = self.transition("mark_sent")

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "guest_purpose_not_allowed",
        )
        self.session.rollback.assert_awaited_once()

    def test_mark_sent_rejects_non_approved_statuses(self) -> None:
        for status in ("draft", "sent", "discarded", "failed"):
            with self.subTest(status=status):
                self.repository.rows.clear()
                self.add_row(make_communication(status=status))

                response = self.transition("mark_sent")

                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(
                    response.json()["error_code"],
                    "invalid_transition",
                )
                self.assertEqual(self.repository.mark_sent_calls, [])
                self.session.rollback.assert_awaited_once()
                self.session.rollback.reset_mock()


class TestRepeatedAndUnknownTransitions(ManagementApiTestCase):
    """A second click cannot succeed; unknown rows and actions fail stable."""

    def test_repeated_approve_is_a_409(self) -> None:
        self.add_row(make_communication())

        first = self.transition("approve")
        second = self.transition("approve")

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 409, second.text)
        self.assertEqual(
            second.json()["error_code"],
            "invalid_transition",
        )
        self.assertEqual(len(self.repository.approve_calls), 1)

    def test_repeated_mark_sent_is_a_409(self) -> None:
        self.add_row(
            make_communication(
                status="approved",
                reviewed_by=REVIEWER_ID,
                reviewed_at=AS_OF,
            )
        )

        first = self.transition("mark_sent")
        second = self.transition("mark_sent")

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 409, second.text)
        self.assertEqual(len(self.repository.mark_sent_calls), 1)

    def test_unknown_communication_is_404(self) -> None:
        response = self.transition("discard")

        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(
            response.json()["error_code"],
            "communication_not_found",
        )

    def test_unknown_action_is_422(self) -> None:
        response = self.transition("send_now")

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.repository.lock_calls, [])


class TestManagementAuthentication(ManagementApiTestCase):
    """The M7 routes inherit the router-level operator-key guard."""

    def test_missing_key_is_401(self) -> None:
        response = self.client.get(COMMUNICATIONS_URL)

        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(self.repository.list_calls, [])

    def test_unconfigured_key_is_503(self) -> None:
        client = self.client_for(make_settings(api_key=None))

        response = client.get(COMMUNICATIONS_URL)

        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(self.repository.list_calls, [])


if __name__ == "__main__":
    unittest.main()
