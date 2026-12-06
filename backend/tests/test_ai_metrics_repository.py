"""Read-only AI metrics repository tests (AI Phase 1).

The repository under test only reads the existing analytics views through
the request-scoped ``AsyncSession``, so every test mocks that session
(following the project's ``MagicMock``/``AsyncMock`` conventions) and
programs one canned query result. No database, API, WooCommerce, Gemini,
network or system clock is ever touched.

Async methods run through the ``run_async`` helper used by the project's
existing async tests (see ``tests/test_woocommerce_order_sync_postgres.py``).

Test groups
-----------
* ``TestCustomerMetricRowLoading``  - rows per customer/currency, one query,
  currencies never summed, multiple customers, empty result, Decimal money.
* ``TestStoreWideSalesOrderCounts`` - per-currency totals, numeric sums
  coerced to int, zero totals passed through, empty view.
* ``TestPrimaryCurrencyResolution`` - explicit configuration wins, fallback
  by highest count, alphabetical ties, zero-order exclusion, nothing sold.
* ``TestFallbackSelectionHelper``   - the pure selection function directly.
* ``TestReadOnlySafety``            - only ``execute`` is used, SELECT-only
  statements, deterministic ordering, no personal-data columns, frozen rows.
* ``TestAsyncSessionInteraction``   - session injection, coroutine methods,
  exactly one ``await session.execute(...)`` per call.
* ``TestSegmentationCompatibility`` - rows carry every field
  ``segmentation.py`` needs and convert without currency mixing.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import selectors
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

from sqlalchemy import Select
from sqlalchemy.dialects import postgresql

from app.repositories.ai_metrics import (
    AIMetricsRepository,
    CustomerMetricRow,
    select_fallback_primary_currency,
)
from app.repositories.base import BaseRepository
from app.services.ai.segmentation import (
    CurrencyMetrics,
    CustomerMetrics,
    segment_customers,
)

AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)

# Column keys selected by load_customer_metric_rows(); must match the
# CustomerMetricRow dataclass exactly and contain no personal data.
EXPECTED_ROW_KEYS = frozenset(
    {
        "customer_id",
        "customer_type",
        "currency",
        "sales_order_count",
        "gross_sales",
        "refunded_amount",
        "net_revenue",
        "fully_refunded_order_count",
        "partially_refunded_order_count",
        "avg_net_order_value",
        "first_order_at",
        "last_order_at",
        "cancelled_order_count",
    }
)

# Column names that must never leave the repository (privacy contract).
FORBIDDEN_COLUMN_KEYS = frozenset(
    {
        "email",
        "email_normalized",
        "phone",
        "first_name",
        "last_name",
        "company",
        "country",
        "guest_identity_key",
        "raw_data",
        "notes",
        "billing_email",
        "billing_phone",
    }
)


def run_async(coro):
    """Run one coroutine to completion (project async-test convention)."""
    return asyncio.run(
        coro,
        loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
    )


def make_session() -> MagicMock:
    """A request-scoped AsyncSession stand-in; ``execute`` is awaitable."""
    session = MagicMock(name="AsyncSession")
    session.execute = AsyncMock()
    return session


def make_metric_mapping(**overrides: Any) -> dict[str, Any]:
    """One raw ``v_customer_metrics`` + ``customer_type`` query row.

    Defaults mirror the plan's Section 4.7 loyal-active vector in INR.
    """
    values: dict[str, Any] = dict(
        customer_id=UUID("00000000-0000-4000-8000-000000000101"),
        customer_type="registered",
        currency="INR",
        sales_order_count=6,
        gross_sales=Decimal("6000.0000"),
        refunded_amount=Decimal("0.0000"),
        net_revenue=Decimal("6000.0000"),
        fully_refunded_order_count=0,
        partially_refunded_order_count=0,
        avg_net_order_value=Decimal("1000.0000"),
        first_order_at=datetime(2026, 5, 1, 9, 0, tzinfo=timezone.utc),
        last_order_at=datetime(2026, 11, 25, 9, 0, tzinfo=timezone.utc),
        cancelled_order_count=0,
    )
    values.update(overrides)
    return values


def prime_metric_rows(session: MagicMock, mappings: list[dict[str, Any]]) -> None:
    """Program the session so the next ``execute`` yields metric rows."""
    prime_query_results(session, mappings=mappings)


def prime_currency_counts(session: MagicMock, rows: list[tuple[str, Any]]) -> None:
    """Program the session so the next ``execute`` yields currency totals."""
    prime_query_results(session, counts=rows)


def prime_query_results(
    session: MagicMock,
    *,
    mappings: list[dict[str, Any]] | None = None,
    counts: list[tuple[str, Any]] | None = None,
) -> None:
    """Program one canned ``execute`` result for the repository.

    ``mappings`` primes ``Result.mappings()`` (metric rows) and ``counts``
    primes ``Result.all()`` (currency totals). Both can be set so several
    repository calls share one mock and their interactions accumulate.
    """
    result = MagicMock(name="execute-result")
    if mappings is not None:
        result.mappings.return_value = list(mappings)
    if counts is not None:
        result.all.return_value = list(counts)
    session.execute = AsyncMock(return_value=result)


def executed_statements(session: MagicMock) -> list[Select]:
    """The SELECT statements the repository passed to ``session.execute``."""
    return [call.args[0] for call in session.execute.call_args_list]


def compile_postgresql(statement: Select) -> str:
    """Compile with the PostgreSQL dialect (the project's database)."""
    return str(statement.compile(dialect=postgresql.dialect()))


class TestCustomerMetricRowLoading(unittest.TestCase):
    """``load_customer_metric_rows``: one query, rows per customer/currency."""

    def test_one_customer_with_multiple_currency_rows(self) -> None:
        customer_id = UUID("00000000-0000-4000-8000-000000000201")
        session = make_session()
        prime_metric_rows(
            session,
            [
                make_metric_mapping(
                    customer_id=customer_id,
                    currency="INR",
                    sales_order_count=3,
                    gross_sales=Decimal("4500.0000"),
                    net_revenue=Decimal("4500.0000"),
                    avg_net_order_value=Decimal("1500.0000"),
                    last_order_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
                ),
                make_metric_mapping(
                    customer_id=customer_id,
                    currency="USD",
                    sales_order_count=2,
                    gross_sales=Decimal("120.0000"),
                    refunded_amount=Decimal("20.0000"),
                    net_revenue=Decimal("100.0000"),
                    avg_net_order_value=Decimal("60.0000"),
                    first_order_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 10, 2, tzinfo=timezone.utc),
                ),
            ],
        )
        repository = AIMetricsRepository(session)

        rows = run_async(repository.load_customer_metric_rows())

        self.assertEqual(session.execute.await_count, 1)
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            {(row.currency, row.customer_id) for row in rows},
            {("INR", customer_id), ("USD", customer_id)},
        )
        inr = next(row for row in rows if row.currency == "INR")
        usd = next(row for row in rows if row.currency == "USD")
        self.assertEqual(inr.customer_type, "registered")
        self.assertEqual(inr.sales_order_count, 3)
        self.assertEqual(usd.sales_order_count, 2)
        self.assertIsInstance(inr, CustomerMetricRow)

    def test_currency_values_are_kept_separate_never_summed(self) -> None:
        customer_id = UUID("00000000-0000-4000-8000-000000000202")
        session = make_session()
        prime_metric_rows(
            session,
            [
                make_metric_mapping(
                    customer_id=customer_id,
                    currency="INR",
                    gross_sales=Decimal("4500.0000"),
                    refunded_amount=Decimal("0.0000"),
                    net_revenue=Decimal("4500.0000"),
                ),
                make_metric_mapping(
                    customer_id=customer_id,
                    currency="USD",
                    gross_sales=Decimal("120.0000"),
                    refunded_amount=Decimal("20.0000"),
                    net_revenue=Decimal("100.0000"),
                ),
            ],
        )
        repository = AIMetricsRepository(session)

        rows = run_async(repository.load_customer_metric_rows())
        by_currency = {row.currency: row for row in rows}

        # Each currency keeps its own figures...
        self.assertEqual(by_currency["INR"].gross_sales, Decimal("4500.0000"))
        self.assertEqual(by_currency["INR"].net_revenue, Decimal("4500.0000"))
        self.assertEqual(by_currency["USD"].gross_sales, Decimal("120.0000"))
        self.assertEqual(by_currency["USD"].refunded_amount, Decimal("20.0000"))
        self.assertEqual(by_currency["USD"].net_revenue, Decimal("100.0000"))
        # ...and no row contains a cross-currency sum of gross or net.
        for row in rows:
            self.assertNotIn(
                row.gross_sales, {Decimal("4620.0000"), Decimal("4600.0000")}
            )
            self.assertNotIn(
                row.net_revenue, {Decimal("4620.0000"), Decimal("4600.0000")}
            )

    def test_multiple_customers_in_one_query(self) -> None:
        alice = UUID("00000000-0000-4000-8000-000000000301")
        bob = UUID("00000000-0000-4000-8000-000000000302")
        guest = UUID("00000000-0000-4000-8000-000000000303")
        session = make_session()
        prime_metric_rows(
            session,
            [
                make_metric_mapping(customer_id=alice, currency="INR"),
                make_metric_mapping(customer_id=alice, currency="USD"),
                make_metric_mapping(
                    customer_id=bob,
                    currency="EUR",
                    sales_order_count=1,
                ),
                make_metric_mapping(
                    customer_id=guest,
                    customer_type="guest",
                    currency="INR",
                    sales_order_count=1,
                ),
            ],
        )
        repository = AIMetricsRepository(session)

        rows = run_async(repository.load_customer_metric_rows())

        self.assertEqual(session.execute.await_count, 1)
        self.assertEqual(len(rows), 4)
        rows_per_customer: dict[UUID, int] = {}
        for row in rows:
            rows_per_customer[row.customer_id] = (
                rows_per_customer.get(row.customer_id, 0) + 1
            )
        self.assertEqual(
            rows_per_customer, {alice: 2, bob: 1, guest: 1}
        )
        types = {row.customer_id: row.customer_type for row in rows}
        self.assertEqual(types[alice], "registered")
        self.assertEqual(types[bob], "registered")
        self.assertEqual(types[guest], "guest")

    def test_empty_metrics_returns_empty_list(self) -> None:
        session = make_session()
        prime_metric_rows(session, [])
        repository = AIMetricsRepository(session)

        rows = run_async(repository.load_customer_metric_rows())

        self.assertEqual(rows, [])
        self.assertEqual(session.execute.await_count, 1)

    def test_money_is_decimal_never_float(self) -> None:
        session = make_session()
        prime_metric_rows(
            session,
            [
                make_metric_mapping(
                    currency="EUR",
                    avg_net_order_value=None,
                    first_order_at=None,
                    last_order_at=None,
                ),
            ],
        )
        repository = AIMetricsRepository(session)

        (row,) = run_async(repository.load_customer_metric_rows())

        for field in ("gross_sales", "refunded_amount", "net_revenue"):
            self.assertIsInstance(getattr(row, field), Decimal, field)
        self.assertIsNone(row.avg_net_order_value)
        self.assertIsNone(row.first_order_at)
        self.assertIsNone(row.last_order_at)
        self.assertIsInstance(row.first_order_at, datetime | None)


class TestStoreWideSalesOrderCounts(unittest.TestCase):
    """``get_store_wide_sales_order_counts``: per-currency store totals."""

    def test_totals_per_currency(self) -> None:
        session = make_session()
        prime_currency_counts(session, [("INR", 120), ("USD", 45)])
        repository = AIMetricsRepository(session)

        counts = run_async(repository.get_store_wide_sales_order_counts())

        self.assertEqual(counts, {"INR": 120, "USD": 45})
        self.assertEqual(session.execute.await_count, 1)

    def test_numeric_sums_are_coerced_to_int(self) -> None:
        # PostgreSQL types sum(bigint) as numeric, so totals can arrive as
        # Decimal; the repository must still report plain ints.
        session = make_session()
        prime_currency_counts(
            session, [("INR", Decimal("120")), ("USD", Decimal("45"))]
        )
        repository = AIMetricsRepository(session)

        counts = run_async(repository.get_store_wide_sales_order_counts())

        self.assertEqual(counts, {"INR": 120, "USD": 45})
        for value in counts.values():
            self.assertIsInstance(value, int)

    def test_zero_total_is_returned_not_filtered(self) -> None:
        # Excluding zero-order currencies belongs to fallback selection;
        # the data method reports the store as it is.
        session = make_session()
        prime_currency_counts(session, [("EUR", 0), ("USD", 12)])
        repository = AIMetricsRepository(session)

        counts = run_async(repository.get_store_wide_sales_order_counts())

        self.assertEqual(counts, {"EUR": 0, "USD": 12})

    def test_empty_view_returns_empty_dict(self) -> None:
        session = make_session()
        prime_currency_counts(session, [])
        repository = AIMetricsRepository(session)

        counts = run_async(repository.get_store_wide_sales_order_counts())

        self.assertEqual(counts, {})


class TestPrimaryCurrencyResolution(unittest.TestCase):
    """``resolve_primary_currency``: configuration first, then fallback."""

    def test_explicit_configuration_wins_without_querying(self) -> None:
        session = make_session()
        # No canned result: any query would fail the test loudly.
        repository = AIMetricsRepository(session)

        resolved = run_async(
            repository.resolve_primary_currency(configured_currency="EUR")
        )

        self.assertEqual(resolved, "EUR")
        session.execute.assert_not_awaited()

    def test_explicit_configuration_beats_store_counts(self) -> None:
        session = make_session()
        prime_currency_counts(session, [("INR", 500), ("USD", 10)])
        repository = AIMetricsRepository(session)

        resolved = run_async(
            repository.resolve_primary_currency(configured_currency="EUR")
        )

        self.assertEqual(resolved, "EUR")

    def test_blank_configuration_is_treated_as_unset(self) -> None:
        session = make_session()
        prime_currency_counts(session, [("INR", 500), ("USD", 10)])
        repository = AIMetricsRepository(session)

        resolved = run_async(repository.resolve_primary_currency(configured_currency=" "))

        self.assertEqual(resolved, "INR")

    def test_fallback_picks_highest_sales_order_count(self) -> None:
        session = make_session()
        prime_currency_counts(session, [("USD", 45), ("INR", 120), ("EUR", 3)])
        repository = AIMetricsRepository(session)

        resolved = run_async(repository.resolve_primary_currency())

        self.assertEqual(resolved, "INR")

    def test_fallback_breaks_ties_alphabetically(self) -> None:
        session = make_session()
        prime_currency_counts(session, [("USD", 50), ("INR", 50), ("AUD", 10)])
        repository = AIMetricsRepository(session)

        resolved = run_async(repository.resolve_primary_currency())

        self.assertEqual(resolved, "INR")

    def test_fallback_tie_between_first_two_alphabetic_currencies(self) -> None:
        session = make_session()
        prime_currency_counts(session, [("USD", 10), ("AUD", 10), ("ZAR", 10)])
        repository = AIMetricsRepository(session)

        resolved = run_async(repository.resolve_primary_currency())

        self.assertEqual(resolved, "AUD")

    def test_fallback_ignores_zero_order_currencies(self) -> None:
        session = make_session()
        prime_currency_counts(session, [("EUR", 0), ("USD", 12), ("GBP", 0)])
        repository = AIMetricsRepository(session)

        resolved = run_async(repository.resolve_primary_currency())

        self.assertEqual(resolved, "USD")

    def test_no_primary_currency_when_nothing_sold(self) -> None:
        session = make_session()
        prime_currency_counts(session, [("EUR", 0)])
        repository = AIMetricsRepository(session)

        self.assertIsNone(
            run_async(repository.resolve_primary_currency())
        )

    def test_no_primary_currency_when_view_is_empty(self) -> None:
        session = make_session()
        prime_currency_counts(session, [])
        repository = AIMetricsRepository(session)

        self.assertIsNone(
            run_async(repository.resolve_primary_currency())
        )

    def test_fallback_uses_exactly_one_query(self) -> None:
        session = make_session()
        prime_currency_counts(session, [("INR", 120)])
        repository = AIMetricsRepository(session)

        run_async(repository.resolve_primary_currency())

        self.assertEqual(session.execute.await_count, 1)


class TestFallbackSelectionHelper(unittest.TestCase):
    """``select_fallback_primary_currency``: pure, deterministic selection."""

    def test_highest_count_wins(self) -> None:
        self.assertEqual(
            select_fallback_primary_currency({"USD": 45, "INR": 120, "EUR": 3}),
            "INR",
        )

    def test_ties_break_alphabetically(self) -> None:
        self.assertEqual(
            select_fallback_primary_currency({"USD": 50, "INR": 50}),
            "INR",
        )
        self.assertEqual(
            select_fallback_primary_currency({"ZAR": 7, "AUD": 7, "MXN": 7}),
            "AUD",
        )

    def test_zero_order_currencies_are_ignored(self) -> None:
        self.assertEqual(
            select_fallback_primary_currency({"EUR": 0, "USD": 12}),
            "USD",
        )
        self.assertIsNone(
            select_fallback_primary_currency({"EUR": 0, "USD": 0})
        )

    def test_empty_counts_return_none(self) -> None:
        self.assertIsNone(select_fallback_primary_currency({}))

    def test_result_is_independent_of_dict_insertion_order(self) -> None:
        self.assertEqual(
            select_fallback_primary_currency({"USD": 50, "INR": 50}),
            select_fallback_primary_currency({"INR": 50, "USD": 50}),
        )


class TestReadOnlySafety(unittest.TestCase):
    """The repository must never write, mutate, or expose personal data."""

    def test_only_execute_is_ever_called_on_the_session(self) -> None:
        session = make_session()
        prime_query_results(
            session,
            mappings=[make_metric_mapping(), make_metric_mapping(currency="USD")],
            counts=[("INR", 120), ("USD", 45)],
        )
        repository = AIMetricsRepository(session)

        run_async(repository.load_customer_metric_rows())
        run_async(repository.get_store_wide_sales_order_counts())
        run_async(repository.resolve_primary_currency())

        called_methods = {
            name for name, _args, _kwargs in session.method_calls
        }
        self.assertEqual(called_methods, {"execute"})
        for forbidden in ("add", "add_all", "delete", "merge", "commit",
                          "flush", "rollback", "begin", "refresh"):
            self.assertNotIn(forbidden, called_methods)

    def test_statements_are_selects_over_the_customer_metrics_view(self) -> None:
        session = make_session()
        prime_query_results(
            session, mappings=[make_metric_mapping()], counts=[("INR", 5)]
        )
        repository = AIMetricsRepository(session)
        run_async(repository.load_customer_metric_rows())
        run_async(repository.get_store_wide_sales_order_counts())

        statements = executed_statements(session)
        self.assertEqual(len(statements), 2)
        for statement in statements:
            self.assertIsInstance(statement, Select)
            sql = compile_postgresql(statement)
            self.assertTrue(sql.strip().upper().startswith("SELECT"), sql)
            self.assertIn("FROM v_customer_metrics", sql)

    def test_metric_row_statement_selects_exactly_the_expected_columns(self) -> None:
        session = make_session()
        prime_metric_rows(session, [make_metric_mapping()])
        repository = AIMetricsRepository(session)

        run_async(repository.load_customer_metric_rows())

        (statement,) = executed_statements(session)
        self.assertEqual(set(statement.selected_columns.keys()), set(EXPECTED_ROW_KEYS))
        self.assertEqual(
            set(statement.selected_columns.keys()) & FORBIDDEN_COLUMN_KEYS,
            set(),
        )

    def test_only_customer_type_is_selected_from_the_customers_table(self) -> None:
        session = make_session()
        prime_metric_rows(session, [make_metric_mapping()])
        repository = AIMetricsRepository(session)

        run_async(repository.load_customer_metric_rows())

        (statement,) = executed_statements(session)
        customer_columns = {
            column.key
            for column in statement.selected_columns
            if column.table.name == "customers"
        }
        self.assertEqual(customer_columns, {"customer_type"})

    def test_metric_rows_are_ordered_deterministically(self) -> None:
        session = make_session()
        prime_metric_rows(session, [make_metric_mapping()])
        repository = AIMetricsRepository(session)

        run_async(repository.load_customer_metric_rows())

        (statement,) = executed_statements(session)
        sql = compile_postgresql(statement)
        self.assertIn("ORDER BY v_customer_metrics.customer_id ASC", sql)
        self.assertIn("v_customer_metrics.currency ASC", sql)

    def test_rows_are_immutable(self) -> None:
        row = CustomerMetricRow(**make_metric_mapping())

        with self.assertRaises(dataclasses.FrozenInstanceError):
            row.currency = "USD"  # type: ignore[misc]


class TestAsyncSessionInteraction(unittest.TestCase):
    """The repository follows the project's async session architecture."""

    def test_is_a_base_repository_holding_the_request_session(self) -> None:
        session = make_session()

        repository = AIMetricsRepository(session)

        self.assertIsInstance(repository, BaseRepository)
        self.assertIs(repository.session, session)

    def test_methods_are_coroutine_functions(self) -> None:
        for method in (
            AIMetricsRepository.load_customer_metric_rows,
            AIMetricsRepository.get_store_wide_sales_order_counts,
            AIMetricsRepository.resolve_primary_currency,
        ):
            self.assertTrue(inspect.iscoroutinefunction(method), method.__name__)

    def test_execute_is_awaited_once_per_repository_call(self) -> None:
        session = make_session()
        prime_query_results(
            session, mappings=[make_metric_mapping()], counts=[("INR", 5)]
        )
        repository = AIMetricsRepository(session)

        run_async(repository.load_customer_metric_rows())
        self.assertEqual(session.execute.await_count, 1)
        run_async(repository.get_store_wide_sales_order_counts())
        self.assertEqual(session.execute.await_count, 2)
        # Fallback resolution reuses the counts query exactly once more.
        run_async(repository.resolve_primary_currency())
        self.assertEqual(session.execute.await_count, 3)

    def test_repository_shares_the_injected_session(self) -> None:
        session = make_session()
        prime_metric_rows(session, [make_metric_mapping()])
        repository = AIMetricsRepository(session)

        run_async(repository.load_customer_metric_rows())

        self.assertIs(repository.session, session)


class TestSegmentationCompatibility(unittest.TestCase):
    """Repository output must feed ``segmentation.py`` without coupling."""

    def test_rows_expose_every_field_segmentation_inputs_need(self) -> None:
        row_fields = {field.name for field in dataclasses.fields(CustomerMetricRow)}

        currency_metrics_fields = {
            field.name for field in dataclasses.fields(CurrencyMetrics)
        }
        customer_metrics_fields = {
            field.name for field in dataclasses.fields(CustomerMetrics)
        } - {"rows"}

        self.assertTrue(currency_metrics_fields <= row_fields)
        self.assertTrue(customer_metrics_fields <= row_fields)

    def test_rows_convert_to_segmentation_inputs_without_currency_mixing(self) -> None:
        alice = UUID("00000000-0000-4000-8000-000000000401")
        guest = UUID("00000000-0000-4000-8000-000000000402")
        session = make_session()
        prime_metric_rows(
            session,
            [
                make_metric_mapping(
                    customer_id=alice,
                    customer_type="registered",
                    currency="INR",
                    sales_order_count=3,
                    gross_sales=Decimal("4500.0000"),
                    refunded_amount=Decimal("0.0000"),
                    net_revenue=Decimal("4500.0000"),
                    first_order_at=datetime(2026, 5, 1, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
                ),
                make_metric_mapping(
                    customer_id=alice,
                    customer_type="registered",
                    currency="USD",
                    sales_order_count=2,
                    gross_sales=Decimal("120.0000"),
                    refunded_amount=Decimal("20.0000"),
                    net_revenue=Decimal("100.0000"),
                    first_order_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 10, 2, tzinfo=timezone.utc),
                ),
                make_metric_mapping(
                    customer_id=guest,
                    customer_type="guest",
                    currency="EUR",
                    sales_order_count=1,
                    gross_sales=Decimal("90.0000"),
                    refunded_amount=Decimal("0.0000"),
                    net_revenue=Decimal("90.0000"),
                    first_order_at=datetime(2026, 11, 28, tzinfo=timezone.utc),
                    last_order_at=datetime(2026, 11, 28, tzinfo=timezone.utc),
                ),
            ],
        )
        repository = AIMetricsRepository(session)
        rows = run_async(repository.load_customer_metric_rows())

        # Pivot by customer in Python - the service layer's (metrics.py) job.
        by_customer: dict[UUID, list[CustomerMetricRow]] = {}
        for row in rows:
            by_customer.setdefault(row.customer_id, []).append(row)
        customers = [
            CustomerMetrics(
                customer_id=customer_id,
                customer_type=customer_rows[0].customer_type,
                rows=tuple(
                    CurrencyMetrics(
                        currency=row.currency,
                        sales_order_count=row.sales_order_count,
                        gross_sales=row.gross_sales,
                        refunded_amount=row.refunded_amount,
                        net_revenue=row.net_revenue,
                        fully_refunded_order_count=row.fully_refunded_order_count,
                        partially_refunded_order_count=(
                            row.partially_refunded_order_count
                        ),
                        cancelled_order_count=row.cancelled_order_count,
                        first_order_at=row.first_order_at,
                        last_order_at=row.last_order_at,
                    )
                    for row in customer_rows
                ),
            )
            for customer_id, customer_rows in by_customer.items()
        ]

        segments = segment_customers(
            customers, as_of=AS_OF, primary_currency="INR"
        )

        self.assertEqual([segment.customer_id for segment in segments], [alice, guest])
        alice_segment, guest_segment = segments

        # Alice: order counts and dates combine across currencies...
        self.assertEqual(alice_segment.customer_type, "registered")
        self.assertEqual(alice_segment.sales_order_count, 5)
        self.assertEqual(alice_segment.net_orders, 5)
        self.assertEqual(
            alice_segment.last_order_at, datetime(2026, 11, 25, tzinfo=timezone.utc)
        )
        # ...but money stays in the primary currency only (never INR+USD).
        self.assertEqual(alice_segment.net_revenue, Decimal("4500.0000"))
        self.assertEqual(alice_segment.gross_sales, Decimal("4500.0000"))
        self.assertEqual(alice_segment.refunded_amount, Decimal("0.0000"))
        self.assertNotEqual(alice_segment.net_revenue, Decimal("4600.0000"))
        self.assertIsNotNone(alice_segment.rfm.score)

        # Guest profile passes through and, having no primary-currency row,
        # reports no primary-currency money (no cross-currency substitution).
        self.assertEqual(guest_segment.customer_type, "guest")
        self.assertIsNone(guest_segment.net_revenue)


if __name__ == "__main__":
    unittest.main()
