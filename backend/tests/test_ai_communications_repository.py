"""Communications repository tests (AI Phase 3, M2-M7).

Every test mocks the request-scoped ``AsyncSession`` (the project's
``MagicMock``/``AsyncMock`` convention), programs one canned result and
inspects the SELECT statement the repository built. No database, Gemini
client, network or system clock is touched.

Test groups
-----------
* ``TestOpenDraftLookup``        - request identity, open statuses, email
  channel, deterministic newest-first ordering, null-order matching.
* ``TestOpenDraftListing``       - all open email drafts of a customer.
* ``TestWinBackCooldownLookup``  - D15 purpose/status/time bounds, max
  aggregate, channel-agnostic counting.
* ``TestReviewQueueReads``       - M7 list filters, detail lookup and the
  ``FOR UPDATE`` row-locking read.
* ``TestDraftManagementWrites``  - M7 human-edit, approve, discard and
  mark-sent writes, including audit-field handling.
* ``TestReadOnlySafety``         - SELECT-only statements, no session writes.
* ``TestRepositorySurface``      - session injection, async methods and the
  public surface, including the M6/M7 write and lock methods.
"""

from __future__ import annotations

import asyncio
import inspect
import selectors
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

from sqlalchemy import Select
from sqlalchemy.dialects import postgresql

from app.repositories.communications import CommunicationsRepository
from app.services.ai.communication_rules import (
    PURPOSE_ORDER_FOLLOW_UP,
    PURPOSE_WIN_BACK,
)

AS_OF = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
CUSTOMER_ID = UUID("00000000-0000-4000-8000-000000000301")
ORDER_ID = UUID("00000000-0000-4000-8000-000000000401")


def run_async(coro):
    """Run one coroutine to completion (project async-test convention)."""
    return asyncio.run(
        coro,
        loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
    )


def make_session() -> MagicMock:
    """A request-scoped AsyncSession stand-in with awaitable lookups."""
    session = MagicMock(name="AsyncSession")
    session.execute = AsyncMock()
    session.scalar = AsyncMock()
    return session


def compile_sql(statement: Select) -> str:
    """Compile a statement with literal binds for assertion purposes."""
    return str(
        statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )


def assert_select_only(test: unittest.TestCase, sql: str) -> None:
    """The repository must never emit a mutating statement."""
    normalized = sql.lstrip().upper()
    test.assertTrue(normalized.startswith("SELECT"), normalized)
    for keyword in ("INSERT ", "UPDATE ", "DELETE ", "TRUNCATE "):
        test.assertNotIn(keyword, normalized)


def compile_where(statement: Select) -> str:
    """Compile only the WHERE clause, ignoring projected ORM columns."""
    whereclause = statement.whereclause
    if whereclause is None:
        return ""
    return str(
        whereclause.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )


class TestOpenDraftLookup(unittest.TestCase):
    """The idempotent open-draft lookup for one exact request."""

    def test_returns_the_programmed_draft(self) -> None:
        session = make_session()
        communication = MagicMock(name="Communication")
        session.scalar = AsyncMock(return_value=communication)
        repository = CommunicationsRepository(session)

        result = run_async(
            repository.get_open_draft(
                customer_id=CUSTOMER_ID,
                purpose=PURPOSE_ORDER_FOLLOW_UP,
                order_id=ORDER_ID,
            )
        )

        self.assertIs(result, communication)
        session.scalar.assert_awaited_once()
        statement = session.scalar.call_args.args[0]
        self.assertIsInstance(statement, Select)

    def test_filters_by_request_identity_and_open_email_statuses(self) -> None:
        session = make_session()
        repository = CommunicationsRepository(session)
        run_async(
            repository.get_open_draft(
                customer_id=CUSTOMER_ID,
                purpose=PURPOSE_ORDER_FOLLOW_UP,
                order_id=ORDER_ID,
            )
        )
        sql = compile_sql(session.scalar.call_args.args[0])

        self.assertIn("communications.customer_id", sql)
        self.assertIn("communications.purpose", sql)
        self.assertIn("'order_follow_up'", sql)
        self.assertIn("communications.channel", sql)
        self.assertIn("'email'", sql)
        self.assertIn("communications.status IN", sql)
        self.assertIn("'draft'", sql)
        self.assertIn("'approved'", sql)
        self.assertNotIn("'discarded'", sql)
        self.assertNotIn("'sent'", sql)
        self.assertIn("communications.order_id", sql)
        self.assertIn(str(ORDER_ID), sql)
        assert_select_only(self, sql)

    def test_matches_a_null_order_for_win_back(self) -> None:
        session = make_session()
        repository = CommunicationsRepository(session)
        run_async(
            repository.get_open_draft(
                customer_id=CUSTOMER_ID,
                purpose=PURPOSE_WIN_BACK,
                order_id=None,
            )
        )
        sql = compile_sql(session.scalar.call_args.args[0])

        self.assertIn("communications.order_id IS NULL", sql)
        self.assertIn("'win_back'", sql)
        assert_select_only(self, sql)

    def test_orders_newest_first_with_a_uuid_tiebreak_and_limit(self) -> None:
        session = make_session()
        repository = CommunicationsRepository(session)
        run_async(
            repository.get_open_draft(
                customer_id=CUSTOMER_ID,
                purpose=PURPOSE_ORDER_FOLLOW_UP,
                order_id=ORDER_ID,
            )
        )
        sql = compile_sql(session.scalar.call_args.args[0])

        self.assertIn("ORDER BY communications.created_at DESC", sql)
        self.assertIn("communications.id DESC", sql)
        self.assertIn("LIMIT", sql)

    def test_no_row_returns_none(self) -> None:
        session = make_session()
        session.scalar = AsyncMock(return_value=None)
        repository = CommunicationsRepository(session)

        result = run_async(
            repository.get_open_draft(
                customer_id=CUSTOMER_ID,
                purpose=PURPOSE_WIN_BACK,
                order_id=None,
            )
        )

        self.assertIsNone(result)


class TestOpenDraftListing(unittest.TestCase):
    """The options view needs every open email draft of the customer."""

    def test_returns_all_programmed_open_drafts(self) -> None:
        session = make_session()
        first = MagicMock(name="Communication")
        second = MagicMock(name="Communication")
        result_mock = MagicMock(name="execute-result")
        result_mock.scalars.return_value.all.return_value = [first, second]
        session.execute = AsyncMock(return_value=result_mock)
        repository = CommunicationsRepository(session)

        rows = run_async(
            repository.list_open_drafts(customer_id=CUSTOMER_ID)
        )

        self.assertEqual(list(rows), [first, second])
        statement = session.execute.call_args.args[0]
        sql = compile_sql(statement)
        self.assertIn("communications.customer_id", sql)
        self.assertIn("communications.channel", sql)
        self.assertIn("'email'", sql)
        self.assertIn("communications.status IN", sql)
        self.assertIn("'draft'", sql)
        self.assertIn("'approved'", sql)
        self.assertIn("ORDER BY communications.created_at DESC", sql)
        self.assertIn("communications.id DESC", sql)
        self.assertNotIn("communications.order_id =", sql)
        self.assertNotIn("communications.order_id IS", sql)
        assert_select_only(self, sql)

    def test_empty_result_is_an_empty_sequence(self) -> None:
        session = make_session()
        result_mock = MagicMock(name="execute-result")
        result_mock.scalars.return_value.all.return_value = []
        session.execute = AsyncMock(return_value=result_mock)
        repository = CommunicationsRepository(session)

        rows = run_async(
            repository.list_open_drafts(customer_id=CUSTOMER_ID)
        )

        self.assertEqual(list(rows), [])


class TestWinBackCooldownLookup(unittest.TestCase):
    """D15: counted win-back communications inside the supplied window."""

    def test_returns_the_programmed_timestamp(self) -> None:
        session = make_session()
        timestamp = AS_OF - timedelta(days=1)
        session.scalar = AsyncMock(return_value=timestamp)
        repository = CommunicationsRepository(session)

        result = run_async(
            repository.get_latest_counted_win_back_created_at(
                customer_id=CUSTOMER_ID,
                since=AS_OF - timedelta(days=7),
                until=AS_OF,
            )
        )

        self.assertIs(result, timestamp)
        session.scalar.assert_awaited_once()
        self.assertIsInstance(session.scalar.call_args.args[0], Select)

    def test_filters_purpose_statuses_and_the_supplied_window(self) -> None:
        session = make_session()
        repository = CommunicationsRepository(session)
        since = AS_OF - timedelta(days=7)
        run_async(
            repository.get_latest_counted_win_back_created_at(
                customer_id=CUSTOMER_ID,
                since=since,
                until=AS_OF,
            )
        )
        sql = compile_sql(session.scalar.call_args.args[0])

        self.assertIn("max(communications.created_at)", sql)
        self.assertIn("communications.customer_id", sql)
        self.assertIn("communications.purpose", sql)
        self.assertIn("'win_back'", sql)
        self.assertIn("communications.status IN", sql)
        self.assertIn("'draft'", sql)
        self.assertIn("'approved'", sql)
        self.assertIn("'sent'", sql)
        self.assertNotIn("'discarded'", sql)
        self.assertIn("communications.created_at >=", sql)
        self.assertIn("communications.created_at <=", sql)
        assert_select_only(self, sql)

    def test_cooldown_counting_is_channel_agnostic_per_d15(self) -> None:
        # D15 counts win-back communications, not only email rows; Phase 3
        # creates email drafts, but the cooldown rule itself is not limited
        # to a channel.
        session = make_session()
        repository = CommunicationsRepository(session)
        run_async(
            repository.get_latest_counted_win_back_created_at(
                customer_id=CUSTOMER_ID,
                since=AS_OF - timedelta(days=7),
                until=AS_OF,
            )
        )
        sql = compile_sql(session.scalar.call_args.args[0])

        self.assertNotIn("communications.channel", sql)

    def test_no_counted_row_returns_none(self) -> None:
        session = make_session()
        session.scalar = AsyncMock(return_value=None)
        repository = CommunicationsRepository(session)

        result = run_async(
            repository.get_latest_counted_win_back_created_at(
                customer_id=CUSTOMER_ID,
                since=AS_OF - timedelta(days=7),
                until=AS_OF,
            )
        )

        self.assertIsNone(result)

    def test_inverted_window_fails_closed_before_querying(self) -> None:
        session = make_session()
        repository = CommunicationsRepository(session)

        with self.assertRaises(ValueError):
            run_async(
                repository.get_latest_counted_win_back_created_at(
                    customer_id=CUSTOMER_ID,
                    since=AS_OF,
                    until=AS_OF - timedelta(days=7),
                )
            )

        session.scalar.assert_not_awaited()


class TestReviewQueueReads(unittest.TestCase):
    """M7 review-queue list, single read and row-locking read."""

    def _program_page(
        self,
        session: MagicMock,
        *,
        rows: list[object],
        total: int,
    ) -> None:
        count_result = MagicMock(name="count-result")
        count_result.scalar_one.return_value = total
        rows_result = MagicMock(name="rows-result")
        rows_result.scalars.return_value.all.return_value = rows
        session.execute = AsyncMock(
            side_effect=[count_result, rows_result],
        )

    def test_list_filters_and_paginates_email_rows(self) -> None:
        session = make_session()
        first = MagicMock(name="Communication")
        self._program_page(session, rows=[first], total=11)
        repository = CommunicationsRepository(session)

        rows, total = run_async(
            repository.list(
                page=2,
                page_size=10,
                status="draft",
                customer_id=CUSTOMER_ID,
                purpose=PURPOSE_WIN_BACK,
            )
        )

        self.assertEqual(list(rows), [first])
        self.assertEqual(total, 11)
        self.assertEqual(session.execute.await_count, 2)

        count_sql = compile_sql(session.execute.call_args_list[0].args[0])
        rows_sql = compile_sql(session.execute.call_args_list[1].args[0])
        for sql in (count_sql, rows_sql):
            self.assertIn("communications.channel", sql)
            self.assertIn("'email'", sql)
            self.assertIn("communications.status", sql)
            self.assertIn("'draft'", sql)
            self.assertIn("communications.customer_id", sql)
            self.assertIn(str(CUSTOMER_ID), sql)
            self.assertIn("communications.purpose", sql)
            self.assertIn("'win_back'", sql)
            assert_select_only(self, sql)
        self.assertIn("ORDER BY communications.created_at DESC", rows_sql)
        self.assertIn("communications.id DESC", rows_sql)
        self.assertIn("LIMIT", rows_sql)
        self.assertIn("OFFSET", rows_sql)

    def test_list_without_filters_still_limits_to_email(self) -> None:
        session = make_session()
        self._program_page(session, rows=[], total=0)
        repository = CommunicationsRepository(session)

        rows, total = run_async(
            repository.list(page=1, page_size=20)
        )

        self.assertEqual(list(rows), [])
        self.assertEqual(total, 0)
        rows_statement = session.execute.call_args_list[1].args[0]
        rows_sql = compile_sql(rows_statement)
        where_sql = compile_where(rows_statement)
        self.assertIn("communications.channel", rows_sql)
        self.assertIn("'email'", rows_sql)
        self.assertIn("communications.channel", where_sql)
        self.assertIn("'email'", where_sql)
        self.assertNotIn("communications.status", where_sql)
        self.assertNotIn("communications.customer_id", where_sql)
        self.assertNotIn("communications.purpose", where_sql)

    def test_get_filters_by_id_and_email(self) -> None:
        session = make_session()
        communication = MagicMock(name="Communication")
        session.scalar = AsyncMock(return_value=communication)
        repository = CommunicationsRepository(session)

        result = run_async(
            repository.get(UUID("00000000-0000-4000-8000-000000000777"))
        )

        self.assertIs(result, communication)
        sql = compile_sql(session.scalar.call_args.args[0])
        self.assertIn("communications.id", sql)
        self.assertIn(
            "00000000-0000-4000-8000-000000000777",
            sql,
        )
        self.assertIn("communications.channel", sql)
        self.assertIn("'email'", sql)
        assert_select_only(self, sql)

    def test_get_for_update_uses_a_row_lock(self) -> None:
        session = make_session()
        session.scalar = AsyncMock(return_value=None)
        repository = CommunicationsRepository(session)

        result = run_async(
            repository.get_for_update(
                UUID("00000000-0000-4000-8000-000000000778"),
            )
        )

        self.assertIsNone(result)
        sql = compile_sql(session.scalar.call_args.args[0])
        self.assertIn("FOR UPDATE", sql)
        self.assertIn("communications.channel", sql)
        self.assertIn("'email'", sql)
        assert_select_only(self, sql)


def make_communication_row(
    *,
    status: str = "draft",
    reviewed_by: UUID | None = None,
    reviewed_at: datetime | None = None,
    sent_at: datetime | None = None,
) -> SimpleNamespace:
    """A mutable row accepted by the M7 write methods."""

    return SimpleNamespace(
        id=UUID("00000000-0000-4000-8000-000000000779"),
        customer_id=CUSTOMER_ID,
        status=status,
        subject="Old subject",
        body="Old body",
        reviewed_by=reviewed_by,
        reviewed_at=reviewed_at,
        sent_at=sent_at,
        updated_at=AS_OF,
    )


class TestDraftManagementWrites(unittest.TestCase):
    """M7 write methods flush/refresh but never commit or roll back."""

    def setUp(self) -> None:
        self.session = make_session()
        self.session.flush = AsyncMock()
        self.session.refresh = AsyncMock()
        self.repository = CommunicationsRepository(self.session)

    def test_update_content_returns_row_to_draft_and_clears_review(self) -> None:
        reviewer = UUID("00000000-0000-4000-8000-000000000780")
        row = make_communication_row(
            status="approved",
            reviewed_by=reviewer,
            reviewed_at=AS_OF,
        )

        result = run_async(
            self.repository.update_draft_content(
                row,
                subject=" New subject ",
                body="New body",
                updated_at=AS_OF + timedelta(minutes=1),
            )
        )

        self.assertIs(result, row)
        self.assertEqual(row.status, "draft")
        self.assertEqual(row.subject, " New subject ")
        self.assertEqual(row.body, "New body")
        self.assertIsNone(row.reviewed_by)
        self.assertIsNone(row.reviewed_at)
        self.assertIsNone(row.sent_at)
        self.assertEqual(row.updated_at, AS_OF + timedelta(minutes=1))
        self.session.flush.assert_awaited_once()
        self.session.refresh.assert_awaited_once_with(row)
        self.session.commit.assert_not_called()
        self.session.rollback.assert_not_called()

    def test_approve_sets_reviewer_and_keeps_sent_at_null(self) -> None:
        reviewer = UUID("00000000-0000-4000-8000-000000000781")
        row = make_communication_row()

        result = run_async(
            self.repository.approve_draft(
                row,
                reviewed_by=reviewer,
                reviewed_at=AS_OF,
                updated_at=AS_OF + timedelta(minutes=1),
            )
        )

        self.assertIs(result, row)
        self.assertEqual(row.status, "approved")
        self.assertEqual(row.reviewed_by, reviewer)
        self.assertEqual(row.reviewed_at, AS_OF)
        self.assertIsNone(row.sent_at)
        self.assertEqual(row.updated_at, AS_OF + timedelta(minutes=1))
        self.session.flush.assert_awaited_once()
        self.session.refresh.assert_awaited_once_with(row)

    def test_discard_preserves_reviewer_audit_fields(self) -> None:
        reviewer = UUID("00000000-0000-4000-8000-000000000782")
        row = make_communication_row(
            status="approved",
            reviewed_by=reviewer,
            reviewed_at=AS_OF,
        )

        result = run_async(
            self.repository.discard_draft(
                row,
                updated_at=AS_OF + timedelta(minutes=1),
            )
        )

        self.assertIs(result, row)
        self.assertEqual(row.status, "discarded")
        self.assertEqual(row.reviewed_by, reviewer)
        self.assertEqual(row.reviewed_at, AS_OF)
        self.assertEqual(row.updated_at, AS_OF + timedelta(minutes=1))
        self.session.flush.assert_awaited_once()
        self.session.refresh.assert_awaited_once_with(row)

    def test_mark_sent_records_sent_at_and_preserves_reviewer(self) -> None:
        reviewer = UUID("00000000-0000-4000-8000-000000000783")
        row = make_communication_row(
            status="approved",
            reviewed_by=reviewer,
            reviewed_at=AS_OF,
        )

        result = run_async(
            self.repository.mark_draft_sent(
                row,
                sent_at=AS_OF + timedelta(hours=1),
                updated_at=AS_OF + timedelta(hours=1),
            )
        )

        self.assertIs(result, row)
        self.assertEqual(row.status, "sent")
        self.assertEqual(row.sent_at, AS_OF + timedelta(hours=1))
        self.assertEqual(row.reviewed_by, reviewer)
        self.assertEqual(row.reviewed_at, AS_OF)
        self.assertEqual(row.updated_at, AS_OF + timedelta(hours=1))
        self.session.flush.assert_awaited_once()
        self.session.refresh.assert_awaited_once_with(row)


class TestReadOnlySafety(unittest.TestCase):
    """The read methods use no session writes and no mutating SQL."""

    def _run_all_lookups(self, session: MagicMock) -> None:
        result_mock = MagicMock(name="execute-result")
        result_mock.scalars.return_value.all.return_value = []
        session.execute = AsyncMock(return_value=result_mock)
        session.scalar = AsyncMock(return_value=None)
        repository = CommunicationsRepository(session)
        run_async(
            repository.get_open_draft(
                customer_id=CUSTOMER_ID,
                purpose=PURPOSE_ORDER_FOLLOW_UP,
                order_id=ORDER_ID,
            )
        )
        run_async(repository.list_open_drafts(customer_id=CUSTOMER_ID))
        run_async(
            repository.get_latest_counted_win_back_created_at(
                customer_id=CUSTOMER_ID,
                since=AS_OF - timedelta(days=7),
                until=AS_OF,
            )
        )

    def test_no_session_write_methods_are_called(self) -> None:
        session = make_session()
        self._run_all_lookups(session)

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
            getattr(session, name).assert_not_called()

    def test_every_statement_is_a_select(self) -> None:
        session = make_session()
        self._run_all_lookups(session)

        statements = [
            call.args[0] for call in session.execute.call_args_list
        ] + [call.args[0] for call in session.scalar.call_args_list]
        self.assertTrue(statements)
        for statement in statements:
            self.assertIsInstance(statement, Select)
            assert_select_only(self, compile_sql(statement))

    def test_public_surface_includes_m6_and_m7_methods(self) -> None:
        public = {
            name
            for name in dir(CommunicationsRepository)
            if not name.startswith("_")
        }
        self.assertEqual(
            public,
            {
                "get_open_draft",
                "list_open_drafts",
                "list",
                "get",
                "get_for_update",
                "get_latest_counted_win_back_created_at",
                "list_purchased_items",
                "get_insight",
                "acquire_request_lock",
                "create_ai_draft",
                "update_draft_content",
                "approve_draft",
                "discard_draft",
                "mark_draft_sent",
            },
        )


class TestRepositorySurface(unittest.TestCase):
    """Construction and async-method conventions match the repository layer."""

    def test_session_is_injected_not_created(self) -> None:
        session = make_session()
        repository = CommunicationsRepository(session)
        self.assertIs(repository.session, session)

    def test_public_methods_are_coroutines(self) -> None:
        for name in (
            "get_open_draft",
            "list_open_drafts",
            "list",
            "get",
            "get_for_update",
            "get_latest_counted_win_back_created_at",
            "list_purchased_items",
            "get_insight",
            "acquire_request_lock",
            "create_ai_draft",
            "update_draft_content",
            "approve_draft",
            "discard_draft",
            "mark_draft_sent",
        ):
            self.assertTrue(
                inspect.iscoroutinefunction(
                    getattr(CommunicationsRepository, name)
                ),
                name,
            )


if __name__ == "__main__":
    unittest.main()
