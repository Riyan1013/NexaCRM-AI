"""Unit tests for the WooCommerce order synchronization service.

All data is synthetic. The database is replaced by ``FakeSession``, an in-memory
stand-in that understands exactly the statements the service issues (it reads the
real compiled SQLAlchemy statements), so tests can assert on what was written,
which columns were touched and which tables were never modified.
"""

from __future__ import annotations

import asyncio
import re
import unittest
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.dml import Delete, Insert, Update
from sqlalchemy.sql.selectable import Select

from app.integrations.woocommerce.schemas import (
    WooAddress,
    WooInvalidRecord,
    WooOrder,
    WooOrderLineItem,
    WooOrderRefund,
    WooPage,
)
from app.services.woocommerce.orders import (
    _MAX_MONEY,
    _ORDER_SYNC_LOCK_KEY,
    OrderSyncConcurrencyError,
    OrderSyncService,
    _has_guest_email,
    _money_in_range,
)
from app.services.woocommerce import orders as orders_module

GENERATED_ORDER_COLUMNS = (
    "net_total",
    "refund_state",
    "billing_email_normalized",
    "billing_guest_key",
)
GENERATED_CUSTOMER_COLUMNS = ("email_normalized", "guest_identity_key")
CRM_OWNED_CUSTOMER_COLUMNS = (
    "notes",
    "tags",
    "email_opt_out",
    "email_opt_out_at",
)


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


def make_line_item(item_id: int = 1, **overrides) -> WooOrderLineItem:
    values = {
        "id": item_id,
        "name": "Synthetic Widget",
        "product_id": 501,
        "variation_id": 0,
        "quantity": 2,
        "sku": "SKU-1",
        "price": Decimal("50.00"),
        "subtotal": Decimal("100.00"),
        "total": Decimal("90.00"),
        "total_tax": Decimal("9.00"),
    }
    values.update(overrides)
    return WooOrderLineItem(**values)


def make_order(
    order_id: int = 1000,
    customer_id: int = 0,
    email: str | None = "guest@example.com",
    first_name: str = "Gina",
    last_name: str = "Guest",
    **overrides,
) -> WooOrder:
    values = {
        "id": order_id,
        "number": str(order_id),
        "status": "processing",
        "currency": "USD",
        "customer_id": customer_id,
        "total": Decimal("99.00"),
        "total_tax": Decimal("9.00"),
        "shipping_total": Decimal("5.00"),
        "discount_total": Decimal("10.00"),
        "payment_method": "stripe",
        "payment_method_title": "Card",
        "billing": WooAddress(
            first_name=first_name,
            last_name=last_name,
            company="Example Co",
            address_1="1 Test Street",
            city="Testville",
            state="TS",
            postcode="00001",
            country="US",
            email=email,
            phone="+10000000000",
        ),
        "shipping": WooAddress(
            first_name=first_name,
            last_name=last_name,
            address_1="2 Ship Road",
            city="Testville",
            country="US",
        ),
        "line_items": [make_line_item(1)],
        "refunds": [],
        "date_created_gmt": datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc),
        "date_modified_gmt": datetime(2026, 3, 2, 10, 0, tzinfo=timezone.utc),
        "date_paid_gmt": datetime(2026, 3, 1, 10, 5, tzinfo=timezone.utc),
        "date_completed_gmt": None,
    }
    values.update(overrides)
    return WooOrder(**values)


def make_page(orders=None, invalid=None, page=1, total_pages=1) -> WooPage:
    orders = orders or []
    return WooPage(
        items=orders,
        invalid_records=invalid or [],
        page=page,
        per_page=100,
        total=len(orders),
        total_pages=total_pages,
        raw_count=len(orders) + len(invalid or []),
    )


def make_client(*pages):
    """A client whose ``iter_order_pages`` yields ``pages`` and records its kwargs."""

    client = MagicMock()

    async def generator(**kwargs):
        client.iter_kwargs = kwargs
        for page in pages:
            yield page

    client.iter_order_pages = MagicMock(side_effect=generator)
    return client


def make_failing_client(first_page, error):
    client = MagicMock()

    async def generator(**kwargs):
        yield first_page
        raise error

    client.iter_order_pages = MagicMock(side_effect=generator)
    return client


# --------------------------------------------------------------------------- #
# In-memory database stand-in
# --------------------------------------------------------------------------- #


def _compiled_params(statement) -> dict:
    return statement.compile(dialect=postgresql.dialect()).params


def _from_name(statement) -> str | None:
    froms = statement.get_final_froms()
    return froms[0].name if froms else None


def _sql(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def _split_multi_params(params: dict) -> list[dict]:
    """Turn ``col_m0 / col_m1`` multi-row parameters back into row dicts."""

    rows: dict[int, dict] = {}
    for key, value in params.items():
        match = re.match(r"^(.*)_m(\d+)$", key)
        if match:
            rows.setdefault(int(match.group(2)), {})[match.group(1)] = value
        else:
            rows.setdefault(0, {})[key] = value
    return [rows[index] for index in sorted(rows)]


_ASCII_UPPER_TO_LOWER = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"
)


def default_sql_lower(value: str) -> str:
    """Stand-in for PostgreSQL ``lower()`` under a locale-neutral collation."""

    return value.translate(_ASCII_UPPER_TO_LOWER)


def turkish_sql_lower(value: str) -> str:
    """Stand-in for ``lower()`` under a Turkish/Azeri collation (I -> dotless i)."""

    return value.replace("I", "\u0131").replace("\u0130", "i").translate(_ASCII_UPPER_TO_LOWER)


def sql_guest_identity_key(email, first, last, lower=default_sql_lower):
    """Independent model of the SQL ``make_guest_identity_key`` function.

    lower(btrim(email)) || chr(31) || lower(regexp_replace(btrim(first), '\\s+', ' ', 'g'))
    || chr(31) || lower(regexp_replace(btrim(last), ...)); NULL for a blank email.
    ``btrim`` removes spaces only. This lives in the test double, not in the service.
    """

    def name(value):
        return lower(re.sub(r"[ \t\n\r\f\v]+", " ", (value or "").strip(" ")))

    cleaned_email = (email or "").strip(" ")
    if not cleaned_email:
        return None
    return lower(cleaned_email) + "\x1f" + name(first) + "\x1f" + name(last)


class FakeSession:
    """Async session double backed by dictionaries."""

    def __init__(self) -> None:
        self.sql_lower = default_sql_lower
        self.orders: dict[int, dict] = {}
        self.items: dict[tuple, dict] = {}
        self.customers: list[dict] = []
        self.products: dict[int, uuid.UUID] = {}
        self.statements: list = []
        self.sync_logs: list[dict] = []
        self.fail_when = None
        self.isolation = "read committed"
        self.lock_error: Exception | None = None
        self.commit = AsyncMock()
        self.rollback = AsyncMock()

    # --- seeding ------------------------------------------------------- #

    def add_registered(self, woo_customer_id: int, **extra) -> dict:
        customer = {
            "id": uuid.uuid4(),
            "customer_type": "registered",
            "woo_customer_id": woo_customer_id,
            "email": f"registered{woo_customer_id}@example.com",
            "first_name": "Rita",
            "last_name": "Registered",
            "notes": "CRM private note",
            "tags": ["vip"],
            "email_opt_out": True,
        }
        customer.update(extra)
        self.customers.append(customer)
        return customer

    def add_guest(self, email: str, first_name: str, last_name: str, **extra) -> dict:
        customer = {
            "id": uuid.uuid4(),
            "customer_type": "guest",
            "woo_customer_id": None,
            "email": email,
            "first_name": first_name,
            "last_name": last_name,
            "notes": "guest CRM note",
            "tags": ["watch"],
            "email_opt_out": True,
        }
        customer.update(extra)
        self.customers.append(customer)
        return customer

    def add_order(self, woo_order_id: int, **extra) -> dict:
        order = {
            "id": uuid.uuid4(),
            "woo_order_id": woo_order_id,
            "customer_id": None,
            "woo_customer_id": None,
        }
        order.update(extra)
        self.orders[woo_order_id] = order
        return order

    def add_item(self, order: dict, woo_item_id: int, **extra) -> dict:
        item = {"order_id": order["id"], "woo_item_id": woo_item_id, "quantity": 1}
        item.update(extra)
        self.items[(order["id"], woo_item_id)] = item
        return item

    # --- helpers ------------------------------------------------------- #

    @staticmethod
    def _result(rows=None, rowcount=0):
        rows = rows or []
        result = MagicMock()
        result.all.return_value = rows
        result.scalars.return_value.all.return_value = [row[0] for row in rows]
        result.scalar_one.return_value = rows[0][0] if rows else None
        result.rowcount = rowcount
        return result

    def writes(self, table: str, kind=None) -> list:
        found = []
        for statement in self.statements:
            if isinstance(statement, (Insert, Update, Delete)):
                if statement.table.name == table and (
                    kind is None or isinstance(statement, kind)
                ):
                    found.append(statement)
        return found

    def sql_of_writes(self) -> str:
        return "\n".join(
            str(statement.compile(dialect=postgresql.dialect()))
            for statement in self.statements
            if isinstance(statement, (Insert, Update))
        )

    # --- execute ------------------------------------------------------- #

    def _control(self, statement):
        """Table-less SELECTs: the advisory lock, lock_timeout and isolation check."""

        sql = str(statement.compile(dialect=postgresql.dialect()))
        if "pg_advisory_xact_lock" in sql and self.lock_error is not None:
            raise self.lock_error
        if "current_setting" in sql:
            return self._result([(self.isolation,)])
        return self._result([(None,)])

    async def execute(self, statement):
        self.statements.append(statement)

        if isinstance(statement, Select) and not statement.get_final_froms():
            return self._control(statement)

        if isinstance(statement, Select):
            table = statement.get_final_froms()[0].name
            if self.fail_when and self.fail_when("select", table):
                raise RuntimeError("database failure for secret@example.com")
            return self._select(statement, table)

        table = statement.table.name
        kind = type(statement).__name__.lower()
        if self.fail_when and self.fail_when(kind, table):
            raise RuntimeError("database failure for secret@example.com")

        if isinstance(statement, Insert):
            return self._insert(statement, table)
        if isinstance(statement, Delete):
            return self._delete(statement)
        if isinstance(statement, Update):
            return self._update(statement)
        raise AssertionError(f"unexpected statement {statement!r}")

    def _select(self, statement, table):
        params = _compiled_params(statement)
        columns = [column.key for column in statement.selected_columns]

        if table == "orders":
            ids = params["woo_order_id_1"]
            return self._result(
                [
                    (o["id"], o["woo_order_id"], o["customer_id"], o["woo_customer_id"])
                    for o in self.orders.values()
                    if o["woo_order_id"] in ids
                ]
            )

        if table == "customers" and params.get("customer_type_1") == "registered":
            ids = params["woo_customer_id_1"]
            return self._result(
                [
                    (c["woo_customer_id"], c["id"])
                    for c in self.customers
                    if c["customer_type"] == "registered" and c["woo_customer_id"] in ids
                ]
            )

        if table == "customers" and params.get("customer_type_1") == "guest":
            wanted = sql_guest_identity_key(
                params["make_guest_identity_key_1"],
                params["make_guest_identity_key_2"],
                params["make_guest_identity_key_3"],
                self.sql_lower,
            )
            return self._result(
                [
                    (c["id"],)
                    for c in self.customers
                    if c["customer_type"] == "guest"
                    and wanted is not None
                    and sql_guest_identity_key(
                        c["email"], c["first_name"], c["last_name"], self.sql_lower
                    )
                    == wanted
                ]
            )

        if table == "products":
            ids = params["woo_product_id_1"]
            return self._result(
                [(pid, pk) for pid, pk in self.products.items() if pid in ids]
            )

        if table == "order_items":
            pks = params["order_id_1"]
            return self._result(
                [(i["order_id"], i["woo_item_id"]) for i in self.items.values() if i["order_id"] in pks]
            )

        raise AssertionError(f"unexpected select on {table} {columns}")

    def _insert(self, statement, table):
        rows = _split_multi_params(_compiled_params(statement))

        if table == "customers":
            customer = {"id": uuid.uuid4(), "notes": None, "tags": [], "email_opt_out": False}
            customer.update(rows[0])
            self.customers.append(customer)
            return self._result([(customer["id"],)])

        if table == "orders":
            returned = []
            for row in rows:
                current = self.orders.get(row["woo_order_id"])
                if current is None:
                    current = {"id": uuid.uuid4()}
                    self.orders[row["woo_order_id"]] = current
                current.update(row)
                returned.append((current["id"], current["woo_order_id"]))
            return self._result(returned)

        if table == "order_items":
            for row in rows:
                key = (row["order_id"], row["woo_item_id"])
                self.items.setdefault(key, {}).update(row)
            return self._result()

        if table == "sync_logs":
            self.sync_logs.extend(rows)
            return self._result()

        raise AssertionError(f"unexpected insert into {table}")

    def _delete(self, statement):
        params = _compiled_params(statement)
        order_pk = params["order_id_1"]
        removed = 0
        for woo_item_id in params["woo_item_id_1"]:
            if self.items.pop((order_pk, woo_item_id), None) is not None:
                removed += 1
        return self._result(rowcount=removed)

    def _update(self, statement):
        registered = {
            c["woo_customer_id"]: c["id"]
            for c in self.customers
            if c["customer_type"] == "registered"
        }
        # Step 2 of the relink (re-point preserved links) is the statement that
        # requires an existing, different customer; step 1 requires NULL.
        stale_only = "orders.customer_id IS NOT NULL" in str(
            statement.compile(dialect=postgresql.dialect())
        )
        linked = 0
        for order in self.orders.values():
            target = registered.get(order["woo_customer_id"])
            if target is None:
                continue
            current = order["customer_id"]
            if stale_only:
                match = current is not None and current != target
            else:
                match = current is None
            if match:
                order["customer_id"] = target
                linked += 1
        return self._result(rowcount=linked)


def build(*pages, session: FakeSession | None = None):
    session = session or FakeSession()
    client = make_client(*pages)
    return OrderSyncService(session=session, client=client), session, client


# --------------------------------------------------------------------------- #
# Mapping
# --------------------------------------------------------------------------- #


class OrderMappingTests(unittest.TestCase):
    def test_maps_order_fields(self) -> None:
        order = make_order(
            customer_id=77,
            refunds=[WooOrderRefund(id=1, total=Decimal("-15.50"))],
            date_completed_gmt=datetime(2026, 3, 3, tzinfo=timezone.utc),
        )
        customer_pk = uuid.uuid4()

        mapped = OrderSyncService._map_order(order, customer_pk)

        self.assertEqual(mapped["woo_order_id"], 1000)
        self.assertEqual(mapped["order_number"], "1000")
        self.assertEqual(mapped["customer_id"], customer_pk)
        self.assertEqual(mapped["woo_customer_id"], 77)
        self.assertEqual(mapped["status"], "processing")
        self.assertEqual(mapped["currency"], "USD")
        self.assertEqual(mapped["total"], Decimal("99.00"))
        self.assertEqual(mapped["total_tax"], Decimal("9.00"))
        self.assertEqual(mapped["shipping_total"], Decimal("5.00"))
        self.assertEqual(mapped["discount_total"], Decimal("10.00"))
        self.assertEqual(mapped["refunded_total"], Decimal("15.50"))
        self.assertEqual(mapped["payment_method"], "stripe")
        self.assertEqual(mapped["billing_email"], "guest@example.com")
        self.assertEqual(mapped["billing_city"], "Testville")
        self.assertEqual(mapped["billing_country"], "US")
        self.assertEqual(mapped["shipping_address"]["address_1"], "2 Ship Road")
        self.assertEqual(mapped["woo_created_at"].year, 2026)
        self.assertIsNotNone(mapped["paid_at"])
        self.assertIsNotNone(mapped["completed_at"])
        self.assertEqual(mapped["raw_data"]["id"], 1000)
        self.assertIsNotNone(mapped["synced_at"].tzinfo)

    def test_guest_order_has_no_woo_customer_id(self) -> None:
        mapped = OrderSyncService._map_order(make_order(customer_id=0), None)

        self.assertIsNone(mapped["woo_customer_id"])
        self.assertIsNone(mapped["customer_id"])

    def test_order_number_falls_back_to_id(self) -> None:
        mapped = OrderSyncService._map_order(make_order(number=None), None)

        self.assertEqual(mapped["order_number"], "1000")

    def test_never_maps_generated_or_managed_columns(self) -> None:
        mapped = OrderSyncService._map_order(make_order(), None)

        for column in (*GENERATED_ORDER_COLUMNS, "id", "created_at", "updated_at"):
            self.assertNotIn(column, mapped)

    def test_maps_line_item_fields(self) -> None:
        order_pk, product_pk = uuid.uuid4(), uuid.uuid4()
        item = make_line_item(7, product_id=501, variation_id=9)

        mapped = OrderSyncService._map_item(item, order_pk, product_pk)

        self.assertEqual(mapped["order_id"], order_pk)
        self.assertEqual(mapped["woo_item_id"], 7)
        self.assertEqual(mapped["product_id"], product_pk)
        self.assertEqual(mapped["woo_product_id"], 501)
        self.assertEqual(mapped["woo_variation_id"], 9)
        self.assertEqual(mapped["sku"], "SKU-1")
        self.assertEqual(mapped["name"], "Synthetic Widget")
        self.assertEqual(mapped["quantity"], 2)
        self.assertEqual(mapped["unit_price"], Decimal("50.00"))
        self.assertEqual(mapped["line_subtotal"], Decimal("100.00"))
        self.assertEqual(mapped["line_total"], Decimal("90.00"))
        self.assertEqual(mapped["line_tax"], Decimal("9.00"))

    def test_zero_product_and_variation_become_null(self) -> None:
        item = make_line_item(product_id=0, variation_id=0)

        mapped = OrderSyncService._map_item(item, uuid.uuid4(), None)

        self.assertIsNone(mapped["woo_product_id"])
        self.assertIsNone(mapped["woo_variation_id"])
        self.assertIsNone(mapped["product_id"])

    def test_guest_mapping_uses_billing_and_no_crm_fields(self) -> None:
        mapped = OrderSyncService._map_guest(make_order())

        self.assertEqual(mapped["customer_type"], "guest")
        self.assertEqual(mapped["email"], "guest@example.com")
        self.assertEqual(mapped["first_name"], "Gina")
        self.assertEqual(mapped["billing_address"]["city"], "Testville")
        self.assertNotIn("woo_customer_id", mapped)
        for column in (*CRM_OWNED_CUSTOMER_COLUMNS, *GENERATED_CUSTOMER_COLUMNS):
            self.assertNotIn(column, mapped)


class OrderValidationTests(unittest.TestCase):
    def test_valid_order_passes(self) -> None:
        self.assertIsNone(OrderSyncService._validate_order(make_order()))

    def test_rejects_database_rule_violations(self) -> None:
        cases = {
            "missing_created_date": make_order(date_created_gmt=None),
            "invalid_currency": make_order(currency="usd"),
            "negative_amount": make_order(total=Decimal("-1")),
            "amount_out_of_range": make_order(total=Decimal("99999999999")),
            "refund_exceeds_total": make_order(
                refunds=[WooOrderRefund(id=1, total=Decimal("-500"))]
            ),
            "refunded_status_mismatch": make_order(
                status="refunded",
                refunds=[WooOrderRefund(id=1, total=Decimal("-10"))],
            ),
            "invalid_item_quantity": make_order(
                line_items=[make_line_item(1, quantity=0)]
            ),
            "negative_item_amount": make_order(
                line_items=[make_line_item(1, price=Decimal("-1"))]
            ),
            "duplicate_line_item": make_order(
                line_items=[make_line_item(1), make_line_item(1)]
            ),
        }
        for expected, order in cases.items():
            with self.subTest(expected):
                self.assertEqual(OrderSyncService._validate_order(order), expected)

    def test_fully_refunded_order_is_valid(self) -> None:
        order = make_order(
            status="refunded",
            refunds=[WooOrderRefund(id=1, total=Decimal("-99.00"))],
        )

        self.assertIsNone(OrderSyncService._validate_order(order))


# --------------------------------------------------------------------------- #
# Synchronization behaviour
# --------------------------------------------------------------------------- #


class OrderCreationTests(unittest.IsolatedAsyncioTestCase):
    async def test_creates_order_and_items(self) -> None:
        order = make_order(
            line_items=[make_line_item(1), make_line_item(2, quantity=3)]
        )
        service, session, _ = build(make_page([order]))

        result = await service.sync_orders()

        self.assertEqual(result.orders_created, 1)
        self.assertEqual(result.orders_updated, 0)
        self.assertEqual(result.items_created, 2)
        self.assertEqual(result.orders_fetched, 1)
        self.assertEqual(result.pages_processed, 1)
        self.assertTrue(result.successful)
        self.assertIsNotNone(result.completed_at)
        stored = session.orders[1000]
        self.assertEqual(stored["total"], Decimal("99.00"))
        order_items = [i for i in session.items.values() if i["order_id"] == stored["id"]]
        self.assertEqual(sorted(i["woo_item_id"] for i in order_items), [1, 2])
        session.commit.assert_awaited_once()
        session.rollback.assert_not_awaited()
        self.assertEqual(len(session.sync_logs), 1)
        log = session.sync_logs[0]
        self.assertEqual(log["entity_type"], "orders")
        self.assertEqual(log["sync_mode"], "full")
        self.assertEqual(log["triggered_by"], "manual")
        self.assertEqual(log["status"], "succeeded")
        self.assertEqual(log["pages_fetched"], 1)
        self.assertEqual(log["records_fetched"], 1)
        self.assertEqual(log["records_created"], 1)
        self.assertEqual(log["records_updated"], 0)
        self.assertEqual(log["records_skipped"], 0)
        self.assertEqual(log["records_failed"], 0)
        self.assertIsNone(log["error_message"])
        self.assertIsNone(log["error_details"])

    async def test_links_item_to_known_product_only(self) -> None:
        session = FakeSession()
        product_pk = uuid.uuid4()
        session.products[501] = product_pk
        order = make_order(
            line_items=[
                make_line_item(1, product_id=501),
                make_line_item(2, product_id=999),
                make_line_item(3, product_id=0),
            ]
        )
        service, session, _ = build(make_page([order]), session=session)

        await service.sync_orders()

        by_item = {i["woo_item_id"]: i for i in session.items.values()}
        self.assertEqual(by_item[1]["product_id"], product_pk)
        self.assertIsNone(by_item[2]["product_id"])
        self.assertEqual(by_item[2]["woo_product_id"], 999)
        self.assertIsNone(by_item[3]["product_id"])
        self.assertIsNone(by_item[3]["woo_product_id"])

    async def test_never_writes_generated_columns(self) -> None:
        service, session, _ = build(
            make_page([make_order(), make_order(1001, email="other@example.com")])
        )

        await service.sync_orders()

        sql = session.sql_of_writes()
        for column in (*GENERATED_ORDER_COLUMNS, *GENERATED_CUSTOMER_COLUMNS):
            self.assertNotIn(column, sql)

    async def test_requests_stable_ordering_and_passes_filters(self) -> None:
        since = datetime(2026, 1, 1, tzinfo=timezone.utc)
        service, _, client = build(make_page([]))

        await service.sync_orders(
            per_page=50, max_pages=7, status=["processing"], modified_after=since
        )

        self.assertEqual(client.iter_kwargs["per_page"], 50)
        self.assertEqual(client.iter_kwargs["max_pages"], 7)
        self.assertEqual(client.iter_kwargs["status"], ["processing"])
        self.assertEqual(client.iter_kwargs["modified_after"], since)
        self.assertEqual(client.iter_kwargs["orderby"], "id")
        self.assertEqual(client.iter_kwargs["order"], "asc")

    async def test_empty_run_commits_cleanly(self) -> None:
        service, session, _ = build(make_page([]))

        result = await service.sync_orders()

        self.assertEqual(result.orders_fetched, 0)
        self.assertTrue(result.successful)
        session.commit.assert_awaited_once()
        self.assertEqual(session.sync_logs[0]["status"], "succeeded")
        self.assertEqual(session.sync_logs[0]["records_fetched"], 0)


class RegisteredCustomerTests(unittest.IsolatedAsyncioTestCase):
    async def test_links_order_to_registered_customer(self) -> None:
        session = FakeSession()
        customer = session.add_registered(77)
        service, session, _ = build(
            make_page([make_order(customer_id=77)]), session=session
        )

        result = await service.sync_orders()

        self.assertEqual(session.orders[1000]["customer_id"], customer["id"])
        self.assertEqual(session.orders[1000]["woo_customer_id"], 77)
        self.assertEqual(result.orders_unlinked, 0)
        self.assertEqual(result.guests_created, 0)

    async def test_unsynced_registered_customer_leaves_order_unlinked(self) -> None:
        service, session, _ = build(make_page([make_order(customer_id=88)]))

        result = await service.sync_orders()

        self.assertIsNone(session.orders[1000]["customer_id"])
        self.assertEqual(session.orders[1000]["woo_customer_id"], 88)
        self.assertEqual(result.orders_unlinked, 1)
        self.assertEqual(result.guests_created, 0)
        self.assertEqual(session.writes("customers"), [])

    async def test_relinks_orphan_orders_at_end_of_run(self) -> None:
        session = FakeSession()
        customer = session.add_registered(55)
        orphan = session.add_order(2000, woo_customer_id=55, customer_id=None)
        guest_order = session.add_order(2001, woo_customer_id=None, customer_id=None)
        service, session, _ = build(make_page([]), session=session)

        result = await service.sync_orders()

        self.assertEqual(result.orders_relinked, 1)
        self.assertEqual(orphan["customer_id"], customer["id"])
        self.assertIsNone(guest_order["customer_id"])

    async def test_relink_statement_only_targets_registered_customers(self) -> None:
        service, session, _ = build(make_page([]))

        await service.sync_orders()

        update = session.writes("orders", Update)[0]
        sql = str(update.compile(dialect=postgresql.dialect()))
        self.assertIn("orders.customer_id IS NULL", sql)
        self.assertIn("woo_customer_id", sql)
        self.assertIn("customer_type", sql)
        self.assertIn("registered", str(_compiled_params(update)))

    async def test_registered_order_keeps_existing_link_when_customer_missing(self) -> None:
        session = FakeSession()
        linked_to = uuid.uuid4()
        session.add_order(1000, customer_id=linked_to, woo_customer_id=77)
        service, session, _ = build(
            make_page([make_order(customer_id=77)]), session=session
        )

        await service.sync_orders()

        self.assertEqual(session.orders[1000]["customer_id"], linked_to)


class GuestCustomerTests(unittest.IsolatedAsyncioTestCase):
    async def test_creates_guest_from_billing(self) -> None:
        service, session, _ = build(make_page([make_order()]))

        result = await service.sync_orders()

        self.assertEqual(result.guests_created, 1)
        guest = session.customers[0]
        self.assertEqual(guest["customer_type"], "guest")
        self.assertEqual(guest["email"], "guest@example.com")
        self.assertEqual(guest["first_name"], "Gina")
        self.assertEqual(guest["last_name"], "Guest")
        self.assertEqual(session.orders[1000]["customer_id"], guest["id"])
        self.assertIsNone(session.orders[1000]["woo_customer_id"])
        self.assertEqual(result.orders_unlinked, 0)

    async def test_deduplicates_guests_within_a_page(self) -> None:
        orders = [
            make_order(1000, email="Guest@Example.com"),
            make_order(1001, email="guest@example.com "),
        ]
        service, session, _ = build(make_page(orders))

        result = await service.sync_orders()

        self.assertEqual(result.guests_created, 1)
        self.assertEqual(result.guests_reused, 1)
        self.assertEqual(len(session.customers), 1)
        self.assertEqual(
            session.orders[1000]["customer_id"], session.orders[1001]["customer_id"]
        )

    async def test_deduplicates_guests_across_pages(self) -> None:
        pages = [
            make_page([make_order(1000)], page=1, total_pages=2),
            make_page([make_order(1001)], page=2, total_pages=2),
        ]
        service, session, _ = build(*pages)

        result = await service.sync_orders()

        self.assertEqual(result.guests_created, 1)
        self.assertEqual(result.guests_reused, 1)
        self.assertEqual(len(session.customers), 1)

    async def test_reuses_existing_guest_without_modifying_it(self) -> None:
        session = FakeSession()
        guest = session.add_guest("guest@example.com", "Gina", "Guest")
        snapshot = dict(guest)
        service, session, _ = build(make_page([make_order()]), session=session)

        result = await service.sync_orders()

        self.assertEqual(result.guests_created, 0)
        self.assertEqual(result.guests_reused, 1)
        self.assertEqual(session.orders[1000]["customer_id"], guest["id"])
        self.assertEqual(guest, snapshot)
        self.assertEqual(len(session.customers), 1)

    async def test_different_names_on_same_email_are_different_guests(self) -> None:
        orders = [
            make_order(1000, first_name="Gina", last_name="Guest"),
            make_order(1001, first_name="Greg", last_name="Guest"),
        ]
        service, session, _ = build(make_page(orders))

        result = await service.sync_orders()

        self.assertEqual(result.guests_created, 2)
        self.assertNotEqual(
            session.orders[1000]["customer_id"], session.orders[1001]["customer_id"]
        )

    async def test_never_links_guest_to_registered_customer_with_same_email(self) -> None:
        session = FakeSession()
        registered = session.add_registered(
            77, email="guest@example.com", first_name="Gina", last_name="Guest"
        )
        service, session, _ = build(make_page([make_order(customer_id=0)]), session=session)

        result = await service.sync_orders()

        order = session.orders[1000]
        self.assertNotEqual(order["customer_id"], registered["id"])
        self.assertEqual(result.guests_created, 1)
        guest = [c for c in session.customers if c["customer_type"] == "guest"][0]
        self.assertEqual(order["customer_id"], guest["id"])
        self.assertIsNone(order["woo_customer_id"])

    async def test_guest_lookup_is_restricted_to_guest_rows(self) -> None:
        service, session, _ = build(make_page([make_order()]))

        await service.sync_orders()

        lookup = [
            s for s in session.statements
            if isinstance(s, Select) and _from_name(s) == "customers"
        ][0]
        params = _compiled_params(lookup)
        self.assertEqual(params["customer_type_1"], "guest")
        self.assertIn("make_guest_identity_key", str(lookup.compile(dialect=postgresql.dialect())))

    async def test_ambiguous_guest_match_leaves_order_unlinked(self) -> None:
        session = FakeSession()
        session.add_guest("guest@example.com", "Gina", "Guest")
        session.add_guest("guest@example.com", "Gina", "Guest")
        orders = [make_order(1000), make_order(1001)]
        service, session, _ = build(make_page(orders), session=session)

        result = await service.sync_orders()

        self.assertIsNone(session.orders[1000]["customer_id"])
        self.assertIsNone(session.orders[1001]["customer_id"])
        self.assertEqual(result.orders_ambiguous_guest, 2)
        self.assertEqual(result.orders_unlinked, 2)
        self.assertEqual(result.guests_created, 0)
        self.assertEqual(len(session.customers), 2)

    async def test_guest_order_without_email_stays_unlinked(self) -> None:
        service, session, _ = build(make_page([make_order(email=None)]))

        result = await service.sync_orders()

        self.assertIsNone(session.orders[1000]["customer_id"])
        self.assertEqual(result.orders_unlinked, 1)
        self.assertEqual(result.guests_created, 0)
        self.assertEqual(session.customers, [])
        self.assertIsNone(session.orders[1000]["billing_email"])

    async def test_resync_keeps_established_guest_link(self) -> None:
        service, session, _ = build(make_page([make_order()]))
        await service.sync_orders()
        guest_id = session.orders[1000]["customer_id"]

        service2, _, _ = build(make_page([make_order(email="changed@example.com")]), session=session)
        result = await service2.sync_orders()

        self.assertEqual(session.orders[1000]["customer_id"], guest_id)
        self.assertEqual(result.guests_created, 0)
        self.assertEqual(len(session.customers), 1)


class DuplicateAndUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_order_in_one_page_is_imported_once(self) -> None:
        first = make_order(1000, total=Decimal("10.00"), line_items=[])
        last = make_order(1000, total=Decimal("20.00"), line_items=[])
        service, session, _ = build(make_page([first, last]))

        result = await service.sync_orders()

        self.assertEqual(result.orders_created, 1)
        self.assertEqual(len(session.orders), 1)
        self.assertEqual(session.orders[1000]["total"], Decimal("20.00"))
        self.assertEqual(len(session.writes("orders", Insert)), 1)
        self.assertEqual(result.records_skipped, 1)
        self.assertEqual(session.sync_logs[0]["records_skipped"], 1)

    async def test_order_repeated_across_pages_is_updated_not_duplicated(self) -> None:
        pages = [
            make_page([make_order(1000, total=Decimal("10.00"))], page=1, total_pages=2),
            make_page([make_order(1000, total=Decimal("30.00"))], page=2, total_pages=2),
        ]
        service, session, _ = build(*pages)

        result = await service.sync_orders()

        self.assertEqual(result.orders_created, 1)
        self.assertEqual(result.orders_updated, 1)
        self.assertEqual(len(session.orders), 1)
        self.assertEqual(session.orders[1000]["total"], Decimal("30.00"))

    async def test_rerunning_sync_is_idempotent(self) -> None:
        orders = [make_order(1000), make_order(1001, email="b@example.com")]
        service, session, _ = build(make_page(orders))
        await service.sync_orders()

        service2, _, _ = build(make_page(orders), session=session)
        result = await service2.sync_orders()

        self.assertEqual(result.orders_created, 0)
        self.assertEqual(result.orders_updated, 2)
        self.assertEqual(result.items_created, 0)
        self.assertEqual(result.items_updated, 2)
        self.assertEqual(result.guests_created, 0)
        self.assertEqual(len(session.orders), 2)
        self.assertEqual(len(session.items), 2)
        self.assertEqual(len(session.customers), 2)

    async def test_upsert_conflicts_on_woo_order_id(self) -> None:
        service, session, _ = build(make_page([make_order()]))

        await service.sync_orders()

        sql = str(session.writes("orders", Insert)[0].compile(dialect=postgresql.dialect()))
        self.assertIn("ON CONFLICT (woo_order_id) DO UPDATE", sql)
        item_sql = str(session.writes("order_items", Insert)[0].compile(dialect=postgresql.dialect()))
        self.assertIn("ON CONFLICT (order_id, woo_item_id) DO UPDATE", item_sql)

    async def test_updates_existing_order_and_reconciles_items(self) -> None:
        session = FakeSession()
        guest = session.add_guest("guest@example.com", "Gina", "Guest")
        existing = session.add_order(
            1000, customer_id=guest["id"], woo_customer_id=None, status="pending"
        )
        session.add_item(existing, 1, quantity=1)
        session.add_item(existing, 2, quantity=1)
        order = make_order(
            1000,
            status="completed",
            line_items=[make_line_item(2, quantity=5), make_line_item(3)],
        )
        service, session, _ = build(make_page([order]), session=session)

        result = await service.sync_orders()

        self.assertEqual(result.orders_created, 0)
        self.assertEqual(result.orders_updated, 1)
        self.assertEqual(result.items_created, 1)
        self.assertEqual(result.items_updated, 1)
        self.assertEqual(result.items_deleted, 1)
        self.assertEqual(session.orders[1000]["status"], "completed")
        self.assertEqual(session.orders[1000]["id"], existing["id"])
        self.assertNotIn((existing["id"], 1), session.items)
        self.assertEqual(session.items[(existing["id"], 2)]["quantity"], 5)
        self.assertIn((existing["id"], 3), session.items)
        self.assertEqual(session.orders[1000]["customer_id"], guest["id"])

    async def test_update_set_clause_excludes_identity_and_generated_columns(self) -> None:
        service, session, _ = build(make_page([make_order()]))

        await service.sync_orders()

        statement = session.writes("orders", Insert)[0]
        sql = str(statement.compile(dialect=postgresql.dialect()))
        update_part = sql.split("DO UPDATE SET", 1)[1]
        self.assertNotIn("woo_order_id = excluded.woo_order_id", update_part)
        self.assertIn("total = excluded.total", update_part)
        assigned = {
            part.split("=", 1)[0].strip() for part in update_part.split("RETURNING")[0].split(",")
        }
        for column in (*GENERATED_ORDER_COLUMNS, "id", "created_at", "updated_at"):
            self.assertNotIn(column, assigned)


class PaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_processes_every_page(self) -> None:
        pages = [
            make_page([make_order(1000, email="a@example.com"), make_order(1001, email="b@example.com")], page=1, total_pages=3),
            make_page([make_order(1002, email="c@example.com")], page=2, total_pages=3),
            make_page([make_order(1003, email="d@example.com")], page=3, total_pages=3),
        ]
        service, session, _ = build(*pages)

        result = await service.sync_orders(per_page=2)

        self.assertEqual(result.pages_processed, 3)
        self.assertEqual(result.orders_fetched, 4)
        self.assertEqual(result.orders_created, 4)
        self.assertEqual(sorted(session.orders), [1000, 1001, 1002, 1003])
        session.commit.assert_awaited_once()

    async def test_each_page_uses_bulk_queries_not_per_order_queries(self) -> None:
        orders = [make_order(1000 + n, customer_id=0, email=f"u{n}@example.com") for n in range(5)]
        service, session, _ = build(make_page(orders))

        await service.sync_orders()

        order_inserts = session.writes("orders", Insert)
        self.assertEqual(len(order_inserts), 1)
        order_selects = [
            s for s in session.statements
            if isinstance(s, Select) and _from_name(s) == "orders"
        ]
        self.assertEqual(len(order_selects), 1)


class InvalidRecordTests(unittest.IsolatedAsyncioTestCase):
    async def test_counts_records_rejected_by_the_client(self) -> None:
        invalid = [
            WooInvalidRecord(resource="orders", woo_id=5, problems=("total: missing",)),
            WooInvalidRecord(resource="orders", woo_id=None, problems=("id: missing",)),
        ]
        service, session, _ = build(make_page([make_order()], invalid=invalid))

        result = await service.sync_orders()

        self.assertEqual(result.invalid_records, 2)
        self.assertEqual(result.orders_created, 1)
        self.assertEqual([e.woo_order_id for e in result.errors], [5, None])
        self.assertFalse(result.successful)
        session.commit.assert_awaited_once()
        self.assertEqual(session.sync_logs[0]["status"], "partial")
        self.assertEqual(session.sync_logs[0]["records_created"], 1)
        self.assertEqual(session.sync_logs[0]["records_failed"], 2)
        self.assertIn("failed validation", session.sync_logs[0]["error_message"])

    async def test_skips_orders_that_break_database_rules(self) -> None:
        good = make_order(1000)
        bad_currency = make_order(1001, currency="us", email="x@example.com")
        bad_refund = make_order(
            1002,
            email="y@example.com",
            refunds=[WooOrderRefund(id=1, total=Decimal("-500"))],
        )
        service, session, _ = build(make_page([good, bad_currency, bad_refund]))

        result = await service.sync_orders()

        self.assertEqual(sorted(session.orders), [1000])
        self.assertEqual(result.orders_created, 1)
        self.assertEqual(result.invalid_records, 2)
        self.assertEqual(result.guests_created, 1)
        self.assertEqual(
            sorted(e.woo_order_id for e in result.errors), [1001, 1002]
        )

    async def test_page_of_only_invalid_orders_writes_nothing(self) -> None:
        service, session, _ = build(make_page([make_order(currency="bad")]))

        result = await service.sync_orders()

        self.assertEqual(result.invalid_records, 1)
        # Only the end-of-run relink UPDATE may touch orders; no order is inserted.
        self.assertEqual(session.writes("orders", Insert), [])
        self.assertEqual(session.writes("customers"), [])
        session.commit.assert_awaited_once()
        # Every received record failed validation, so the run is a failure even
        # though the (empty) transaction committed.
        self.assertEqual(session.sync_logs[0]["status"], "failed")
        self.assertEqual(session.sync_logs[0]["records_failed"], 1)

    async def test_errors_contain_no_personal_information(self) -> None:
        bad = make_order(1001, email="private.person@example.com", currency="x")
        service, _, _ = build(make_page([bad]))

        result = await service.sync_orders()

        text = " ".join(f"{e.woo_order_id} {e.message}" for e in result.errors)
        self.assertNotIn("private.person", text)
        self.assertNotIn("Gina", text)


class TransactionTests(unittest.IsolatedAsyncioTestCase):
    async def test_database_failure_rolls_back_and_reraises(self) -> None:
        session = FakeSession()
        session.fail_when = lambda kind, table: kind == "insert" and table == "order_items"
        service, session, _ = build(make_page([make_order()]), session=session)

        with self.assertRaises(RuntimeError):
            await service.sync_orders()

        session.rollback.assert_awaited_once()
        session.commit.assert_awaited_once()
        self.assertEqual(len(session.sync_logs), 1)
        self.assertEqual(session.sync_logs[0]["status"], "failed")
        self.assertEqual(session.sync_logs[0]["entity_type"], "orders")

    async def test_failure_log_does_not_leak_database_message(self) -> None:
        session = FakeSession()
        session.fail_when = lambda kind, table: kind == "insert" and table == "orders"
        service, _, _ = build(make_page([make_order()]), session=session)

        with self.assertLogs("app.services.woocommerce.orders", level="ERROR") as logs:
            with self.assertRaises(RuntimeError):
                await service.sync_orders()

        output = "\n".join(logs.output)
        self.assertNotIn("secret@example.com", output)
        self.assertIn("RuntimeError", output)

    async def test_failure_on_later_page_rolls_back_whole_run(self) -> None:
        session = FakeSession()
        client = make_failing_client(
            make_page([make_order()], total_pages=2), ConnectionError("api down")
        )
        service = OrderSyncService(session=session, client=client)

        with self.assertRaises(ConnectionError):
            await service.sync_orders()

        session.rollback.assert_awaited_once()
        session.commit.assert_awaited_once()
        self.assertEqual(len(session.sync_logs), 1)
        self.assertEqual(session.sync_logs[0]["status"], "failed")

    async def test_commit_failure_rolls_back(self) -> None:
        session = FakeSession()
        session.commit = AsyncMock(side_effect=RuntimeError("commit failed"))
        service, session, _ = build(make_page([make_order()]), session=session)

        with self.assertRaises(RuntimeError):
            await service.sync_orders()

        # The run transaction rolls back, then the failure log is written in a
        # fresh transaction. The test's commit double fails both times.
        self.assertEqual(session.rollback.await_count, 2)
        self.assertEqual(session.commit.await_count, 2)

    async def test_relink_failure_rolls_back(self) -> None:
        session = FakeSession()
        session.fail_when = lambda kind, table: kind == "update" and table == "orders"
        service, session, _ = build(make_page([make_order()]), session=session)

        with self.assertRaises(RuntimeError):
            await service.sync_orders()

        session.rollback.assert_awaited_once()
        session.commit.assert_awaited_once()
        self.assertEqual(session.sync_logs[0]["status"], "failed")

    async def test_failure_log_is_written_after_the_run_rolls_back(self) -> None:
        session = FakeSession()
        events: list[str] = []

        original_rollback = session.rollback

        async def tracking_rollback():
            events.append("rollback")
            await original_rollback()

        original_execute = session.execute

        async def tracking_execute(statement):
            if isinstance(statement, Insert) and statement.table.name == "sync_logs":
                events.append("failure-log")
            return await original_execute(statement)

        session.rollback = tracking_rollback
        session.execute = tracking_execute
        session.fail_when = lambda kind, table: kind == "insert" and table == "orders"
        service, _, _ = build(make_page([make_order()]), session=session)

        with self.assertRaises(RuntimeError):
            await service.sync_orders()

        self.assertEqual(events, ["rollback", "failure-log"])

    async def test_failure_log_omits_personal_data_and_raw_messages(self) -> None:
        session = FakeSession()
        session.fail_when = lambda kind, table: kind == "insert" and table == "orders"
        service, _, _ = build(
            make_page([make_order(email="private.person@example.com")]),
            session=session,
        )

        with self.assertRaises(RuntimeError):
            await service.sync_orders()

        log = session.sync_logs[0]
        serialized = f"{log['error_message']} {log['error_details']}"
        self.assertNotIn("private.person@example.com", serialized)
        self.assertNotIn("secret@example.com", serialized)
        self.assertIn("RuntimeError", log["error_message"])

    async def test_sync_log_write_failure_is_not_silently_ignored(self) -> None:
        session = FakeSession()
        session.fail_when = lambda kind, table: kind == "insert" and table == "sync_logs"
        service, _, _ = build(make_page([]), session=session)

        with self.assertRaises(RuntimeError):
            await service.sync_orders()

        self.assertEqual(session.sync_logs, [])
        session.commit.assert_not_awaited()
        self.assertEqual(session.rollback.await_count, 2)

    async def test_nothing_is_committed_before_the_end_of_the_run(self) -> None:
        session = FakeSession()
        order_of_calls: list[str] = []

        original_execute = session.execute

        async def tracking_execute(statement):
            order_of_calls.append("execute")
            return await original_execute(statement)

        async def tracking_commit():
            order_of_calls.append("commit")

        session.execute = tracking_execute
        session.commit = tracking_commit
        pages = [
            make_page([make_order(1000, email="a@example.com")], page=1, total_pages=2),
            make_page([make_order(1001, email="b@example.com")], page=2, total_pages=2),
        ]
        service, _, _ = build(*pages, session=session)

        await service.sync_orders()

        self.assertEqual(order_of_calls.count("commit"), 1)
        self.assertEqual(order_of_calls[-1], "commit")


class CrmOwnedFieldTests(unittest.IsolatedAsyncioTestCase):
    async def test_registered_customer_crm_fields_are_preserved(self) -> None:
        session = FakeSession()
        customer = session.add_registered(77)
        snapshot = dict(customer)
        service, session, _ = build(
            make_page([make_order(customer_id=77, email="different@example.com")]),
            session=session,
        )

        await service.sync_orders()

        self.assertEqual(customer, snapshot)
        self.assertEqual(customer["notes"], "CRM private note")
        self.assertEqual(customer["tags"], ["vip"])
        self.assertTrue(customer["email_opt_out"])

    async def test_customers_are_never_updated_or_upserted(self) -> None:
        session = FakeSession()
        session.add_registered(77)
        session.add_guest("guest@example.com", "Gina", "Guest")
        orders = [
            make_order(1000, customer_id=77),
            make_order(1001, customer_id=0),
            make_order(1002, customer_id=0, email="new@example.com"),
        ]
        service, session, _ = build(make_page(orders), session=session)

        await service.sync_orders()

        self.assertEqual(session.writes("customers", Update), [])
        self.assertEqual(session.writes("customers", Delete), [])
        for insert in session.writes("customers", Insert):
            sql = str(insert.compile(dialect=postgresql.dialect()))
            self.assertNotIn("ON CONFLICT", sql)
            for column in (*CRM_OWNED_CUSTOMER_COLUMNS, *GENERATED_CUSTOMER_COLUMNS):
                self.assertNotIn(column, insert.compile(dialect=postgresql.dialect()).params)

    async def test_relink_only_sets_order_customer_id(self) -> None:
        service, session, _ = build(make_page([]))

        await service.sync_orders()

        update = session.writes("orders", Update)[0]
        sql = str(update.compile(dialect=postgresql.dialect()))
        set_clause = sql.split("SET", 1)[1].split("FROM", 1)[0]
        self.assertIn("customer_id", set_clause)
        self.assertNotIn("status", set_clause)
        self.assertEqual(session.writes("customers"), [])


# --------------------------------------------------------------------------- #
# Review regressions
# --------------------------------------------------------------------------- #


class LockingSession(FakeSession):
    """Fake session that emulates ``pg_advisory_xact_lock`` between sessions.

    All sessions of one test share ``customers`` (and the advisory lock). The lock
    is released by commit or rollback, like a transaction-level advisory lock, and
    ``execute`` yields to the event loop so two runs can really interleave.
    """

    def __init__(self, shared_customers: list, lock: asyncio.Lock) -> None:
        super().__init__()
        self.customers = shared_customers
        self._lock = lock
        self._holds_lock = False

        async def release_commit():
            self._release()

        async def release_rollback():
            self._release()

        self.commit = AsyncMock(side_effect=release_commit)
        self.rollback = AsyncMock(side_effect=release_rollback)

    def _release(self) -> None:
        if self._holds_lock:
            self._holds_lock = False
            self._lock.release()

    async def execute(self, statement):
        await asyncio.sleep(0)
        if (
            isinstance(statement, Select)
            and not statement.get_final_froms()
            and "pg_advisory_xact_lock" in _sql(statement)
        ):
            await self._lock.acquire()
            self._holds_lock = True
        outcome = await super().execute(statement)
        await asyncio.sleep(0)
        return outcome


class AdvisoryLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_lock_is_taken_before_anything_else(self) -> None:
        service, session, client = build(make_page([make_order()]))

        await service.sync_orders()

        first, second, third = session.statements[:3]
        self.assertIn("set_config", _sql(first))
        self.assertIn("lock_timeout", _compiled_params(first).values())
        self.assertIn("pg_advisory_xact_lock", _sql(second))
        self.assertIn(_ORDER_SYNC_LOCK_KEY, _compiled_params(second).values())
        self.assertIn("transaction_isolation", _compiled_params(third).values())
        # Nothing touches a table before the lock is held.
        for statement in session.statements[:3]:
            self.assertIsNone(_from_name(statement))

    async def test_lock_is_transaction_scoped(self) -> None:
        service, session, _ = build(make_page([make_order()]))

        await service.sync_orders()

        sql = "\n".join(_sql(s) for s in session.statements if isinstance(s, Select))
        self.assertIn("pg_advisory_xact_lock", sql)
        self.assertNotIn("pg_advisory_lock", sql)
        self.assertNotIn("pg_try_advisory", sql)
        # set_config(..., true): transaction-local, so it cannot leak to the pool.
        params = list(_compiled_params(session.statements[0]).values())
        self.assertIn(True, params)

    async def test_lock_timeout_is_configurable(self) -> None:
        session = FakeSession()
        service = OrderSyncService(session, make_client(make_page()), lock_timeout_ms=1234)

        await service.sync_orders()

        self.assertIn("1234", _compiled_params(session.statements[0]).values())

    async def test_lock_failure_rolls_back_without_fetching_or_writing(self) -> None:
        session = FakeSession()
        session.lock_error = RuntimeError("lock timeout for secret@example.com")
        service, _, client = build(make_page([make_order()]), session=session)

        with self.assertRaises(RuntimeError):
            await service.sync_orders()

        session.rollback.assert_awaited_once()
        session.commit.assert_awaited_once()
        client.iter_order_pages.assert_not_called()
        self.assertEqual(session.writes("orders"), [])
        self.assertEqual(session.writes("customers"), [])
        # The only write is the failure log, made after the rollback.
        self.assertEqual(len(session.sync_logs), 1)
        self.assertEqual(session.sync_logs[0]["status"], "failed")

    async def test_refuses_isolation_levels_stronger_than_read_committed(self) -> None:
        for level in ("repeatable read", "serializable"):
            with self.subTest(level=level):
                session = FakeSession()
                session.isolation = level
                service, _, client = build(make_page([make_order()]), session=session)

                with self.assertRaises(OrderSyncConcurrencyError):
                    await service.sync_orders()

                session.rollback.assert_awaited_once()
                session.commit.assert_awaited_once()
                client.iter_order_pages.assert_not_called()
                self.assertEqual(session.writes("customers"), [])
                self.assertEqual(session.sync_logs[0]["status"], "failed")

    async def _run_two_overlapping_syncs(self, with_lock: bool):
        lock = asyncio.Lock()
        shared: list = []
        first = LockingSession(shared, lock)
        second = LockingSession(shared, lock)
        # Same person on two different orders, synced by two simultaneous runs.
        service_a, _, _ = build(
            make_page([make_order(1000, email="same@example.com")]), session=first
        )
        service_b, _, _ = build(
            make_page([make_order(2000, email="SAME@example.com ")]), session=second
        )
        if not with_lock:

            async def no_lock() -> None:
                return None

            service_a._acquire_run_lock = no_lock
            service_b._acquire_run_lock = no_lock

        results = await asyncio.gather(service_a.sync_orders(), service_b.sync_orders())
        return shared, results

    async def test_simultaneous_runs_create_the_guest_once(self) -> None:
        shared, results = await self._run_two_overlapping_syncs(with_lock=True)

        self.assertEqual(len([c for c in shared if c["customer_type"] == "guest"]), 1)
        self.assertEqual(sum(r.guests_created for r in results), 1)
        self.assertEqual(sum(r.guests_reused for r in results), 1)

    async def test_without_the_lock_the_same_scenario_duplicates_the_guest(self) -> None:
        # Control: proves the scenario above really races, so the lock test means
        # something.
        shared, results = await self._run_two_overlapping_syncs(with_lock=False)

        self.assertEqual(len([c for c in shared if c["customer_type"] == "guest"]), 2)
        self.assertEqual(sum(r.guests_created for r in results), 2)

    async def test_lock_is_released_after_commit_and_rollback(self) -> None:
        lock = asyncio.Lock()
        shared: list = []
        failing = LockingSession(shared, lock)
        failing.fail_when = lambda kind, table: kind == "insert" and table == "orders"
        service, _, _ = build(make_page([make_order(1)]), session=failing)
        with self.assertRaises(RuntimeError):
            await service.sync_orders()
        self.assertFalse(lock.locked())

        healthy = LockingSession(shared, lock)
        service, _, _ = build(make_page([make_order(2)]), session=healthy)
        await asyncio.wait_for(service.sync_orders(), timeout=2)
        self.assertFalse(lock.locked())


class LinkPreservationTests(unittest.IsolatedAsyncioTestCase):
    """An existing registered link is never replaced by NULL."""

    def _seed(self, *, linked_woo_id: int = 10):
        session = FakeSession()
        old_customer = session.add_registered(linked_woo_id)
        order = session.add_order(
            1000,
            customer_id=old_customer["id"],
            woo_customer_id=linked_woo_id,
        )
        return session, old_customer, order

    async def test_changed_woo_customer_not_synced_keeps_existing_link(self) -> None:
        session, old_customer, order = self._seed()
        service, session, _ = build(make_page([make_order(1000, customer_id=20)]), session=session)

        result = await service.sync_orders()

        self.assertEqual(order["customer_id"], old_customer["id"])
        # woo_customer_id still mirrors WooCommerce.
        self.assertEqual(order["woo_customer_id"], 20)
        self.assertEqual(result.orders_link_preserved, 1)
        self.assertEqual(result.orders_unlinked, 0)
        self.assertEqual(result.orders_relinked, 0)
        self.assertEqual(result.orders_updated, 1)

    async def test_changed_woo_customer_already_synced_moves_to_new_customer(self) -> None:
        session, old_customer, order = self._seed()
        new_customer = session.add_registered(20)
        service, session, _ = build(make_page([make_order(1000, customer_id=20)]), session=session)

        result = await service.sync_orders()

        self.assertEqual(order["customer_id"], new_customer["id"])
        self.assertEqual(order["woo_customer_id"], 20)
        self.assertEqual(result.orders_link_preserved, 0)

    async def test_preserved_link_is_repointed_once_the_new_customer_exists(self) -> None:
        session, old_customer, order = self._seed()
        # Run 1: customer 20 unknown, link preserved.
        service, session, _ = build(make_page([make_order(1000, customer_id=20)]), session=session)
        await service.sync_orders()
        self.assertEqual(order["customer_id"], old_customer["id"])

        # Customer 20 is synced later; the next run relinks even with no orders.
        new_customer = session.add_registered(20)
        service, session, _ = build(make_page(), session=session)
        result = await service.sync_orders()

        self.assertEqual(order["customer_id"], new_customer["id"])
        self.assertEqual(result.orders_relinked, 1)

    async def test_relink_does_not_touch_orders_that_already_match(self) -> None:
        session, old_customer, order = self._seed()
        service, session, _ = build(make_page(), session=session)

        result = await service.sync_orders()

        self.assertEqual(order["customer_id"], old_customer["id"])
        self.assertEqual(result.orders_relinked, 0)

    async def test_same_unsynced_woo_customer_keeps_link(self) -> None:
        # The pre-existing behaviour: unchanged WooCommerce customer, not in the DB.
        session = FakeSession()
        customer = session.add_registered(10)
        order = session.add_order(1000, customer_id=customer["id"], woo_customer_id=10)
        session.customers.remove(customer)  # customer 10 vanished from the table
        service, session, _ = build(make_page([make_order(1000, customer_id=10)]), session=session)

        result = await service.sync_orders()

        self.assertEqual(order["customer_id"], customer["id"])
        self.assertEqual(result.orders_link_preserved, 0)

    async def test_unlinked_order_stays_unlinked_when_customer_unsynced(self) -> None:
        session = FakeSession()
        order = session.add_order(1000, customer_id=None, woo_customer_id=10)
        service, session, _ = build(make_page([make_order(1000, customer_id=20)]), session=session)

        result = await service.sync_orders()

        self.assertIsNone(order["customer_id"])
        self.assertEqual(result.orders_link_preserved, 0)
        self.assertEqual(result.orders_unlinked, 1)

    async def test_guest_link_is_never_kept_for_a_registered_order(self) -> None:
        # A guest link must not stand in for a registered customer.
        session = FakeSession()
        guest = session.add_guest("g@example.com", "Gina", "Guest")
        order = session.add_order(1000, customer_id=guest["id"], woo_customer_id=None)
        service, session, _ = build(make_page([make_order(1000, customer_id=20)]), session=session)

        result = await service.sync_orders()

        self.assertIsNone(order["customer_id"])
        self.assertEqual(result.orders_link_preserved, 0)

    async def test_registered_link_is_not_reused_for_a_guest_order(self) -> None:
        # Order turned into a guest order: never keep a registered link, never
        # link a guest to a registered customer on an email match.
        session, old_customer, order = self._seed()
        service, session, _ = build(
            make_page([make_order(1000, customer_id=0, email=old_customer["email"],
                                  first_name="Rita", last_name="Registered")]),
            session=session,
        )

        result = await service.sync_orders()

        self.assertNotEqual(order["customer_id"], old_customer["id"])
        linked = [c for c in session.customers if c["id"] == order["customer_id"]]
        self.assertEqual([c["customer_type"] for c in linked], ["guest"])
        self.assertEqual(result.guests_created, 1)

    async def test_relink_statements_only_set_customer_id_for_registered(self) -> None:
        session, _, _ = self._seed()
        service, session, _ = build(make_page(), session=session)

        await service.sync_orders()

        updates = session.writes("orders", Update)
        self.assertEqual(len(updates), 2)
        for update in updates:
            sql = _sql(update)
            set_clause = sql.split("SET", 1)[1].split("FROM", 1)[0]
            self.assertIn("customer_id", set_clause)
            self.assertNotIn("status", set_clause)
            self.assertIn("customer_type", sql)
        self.assertEqual(session.writes("customers"), [])


class GuestDatabaseResolutionTests(unittest.IsolatedAsyncioTestCase):
    """Guest identity is decided by the database function, never by Python.

    ``FakeSession`` models ``make_guest_identity_key`` independently of the
    service (``sql_guest_identity_key``), including a Turkish-collation ``lower()``.
    """

    @staticmethod
    def _guest_lookups(session):
        return [
            s for s in session.statements
            if isinstance(s, Select) and _compiled_params(s).get("customer_type_1") == "guest"
        ]

    def test_service_has_no_python_guest_normalisation_or_cache(self) -> None:
        for name in ("_guest_key", "_AMBIGUOUS", "_ASCII_LOWER", "_ASCII_WHITESPACE_RE"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(orders_module, name))

    async def test_every_guest_order_is_resolved_by_a_database_lookup(self) -> None:
        # Identical identities: the old cache would have answered the second one.
        orders = [make_order(1, email="a@example.com"), make_order(2, email="a@example.com")]
        service, session, _ = build(make_page(orders))

        result = await service.sync_orders()

        self.assertEqual(len(self._guest_lookups(session)), 2)
        self.assertEqual(result.guests_created, 1)
        self.assertEqual(result.guests_reused, 1)
        self.assertEqual(session.orders[1]["customer_id"], session.orders[2]["customer_id"])
        self.assertEqual(len(session.customers), 1)

    async def test_lookup_passes_raw_billing_values_to_the_database_function(self) -> None:
        order = make_order(1, email=" Mixed@Example.COM ", first_name=" Gina  ", last_name="GUEST")
        service, session, _ = build(make_page([order]))

        await service.sync_orders()

        params = _compiled_params(self._guest_lookups(session)[0])
        self.assertEqual(params["make_guest_identity_key_1"], " Mixed@Example.COM ")
        self.assertEqual(params["make_guest_identity_key_2"], " Gina  ")
        self.assertEqual(params["make_guest_identity_key_3"], "GUEST")

    async def test_identities_the_database_merges_resolve_to_one_guest(self) -> None:
        orders = [
            make_order(1, email="a@example.com", first_name="Mary Ann"),
            make_order(2, email=" A@EXAMPLE.com", first_name="mary   ann"),
            make_order(3, email="a@example.com", first_name="Mary\t\nAnn"),
        ]
        service, session, _ = build(make_page(orders))

        result = await service.sync_orders()

        self.assertEqual(result.guests_created, 1)
        self.assertEqual(result.guests_reused, 2)
        self.assertEqual(len({o["customer_id"] for o in session.orders.values()}), 1)

    async def test_identities_the_database_keeps_apart_stay_apart(self) -> None:
        # btrim removes spaces only; NBSP and a trailing tab survive.
        orders = [
            make_order(1, email="a@example.com", first_name="Gina"),
            make_order(2, email="a@example.com", first_name="Gina\u00a0"),
            make_order(3, email="a@example.com\t", first_name="Gina"),
        ]
        service, session, _ = build(make_page(orders))

        result = await service.sync_orders()

        self.assertEqual(result.guests_created, 3)
        self.assertEqual(len({o["customer_id"] for o in session.orders.values()}), 3)

    async def test_turkish_collation_keeps_i_and_dotless_i_apart(self) -> None:
        # Under a Turkish lower(), 'I' -> dotless i, so 'Ilker' != 'ilker'. A Python
        # ASCII fold would have merged them; the database lookup must decide.
        session = FakeSession()
        session.sql_lower = turkish_sql_lower
        orders = [
            make_order(1, email="a@example.com", first_name="Ilker"),
            make_order(2, email="a@example.com", first_name="ilker"),
        ]
        service, session, _ = build(make_page(orders), session=session)

        result = await service.sync_orders()

        self.assertEqual(result.guests_created, 2)
        self.assertEqual(result.guests_reused, 0)
        self.assertNotEqual(
            session.orders[1]["customer_id"], session.orders[2]["customer_id"]
        )

    async def test_default_collation_merges_i_and_lowercase_i(self) -> None:
        orders = [
            make_order(1, email="a@example.com", first_name="Ilker"),
            make_order(2, email="a@example.com", first_name="ilker"),
        ]
        service, session, _ = build(make_page(orders))

        result = await service.sync_orders()

        self.assertEqual(result.guests_created, 1)
        self.assertEqual(result.guests_reused, 1)

    async def test_ambiguous_match_is_requeried_and_never_cached(self) -> None:
        session = FakeSession()
        session.add_guest("a@example.com", "Gina", "Guest")
        session.add_guest("a@example.com", "Gina", "Guest")
        orders = [make_order(1, email="a@example.com"), make_order(2, email="a@example.com")]
        service, session, _ = build(make_page(orders), session=session)

        result = await service.sync_orders()

        self.assertEqual(len(self._guest_lookups(session)), 2)
        self.assertEqual(result.orders_ambiguous_guest, 2)
        self.assertEqual(result.guests_created, 0)
        self.assertIsNone(session.orders[1]["customer_id"])
        self.assertIsNone(session.orders[2]["customer_id"])

    async def test_blank_email_makes_no_lookup_and_no_guest(self) -> None:
        for email in (None, "", "   "):
            with self.subTest(email=email):
                service, session, _ = build(make_page([make_order(1, email=email)]))
                result = await service.sync_orders()
                self.assertEqual(self._guest_lookups(session), [])
                self.assertEqual(session.customers, [])
                self.assertEqual(result.orders_unlinked, 1)

    async def test_lookup_stays_guest_only_and_guest_never_links_to_registered(self) -> None:
        session = FakeSession()
        registered = session.add_registered(
            77, email="a@example.com", first_name="Gina", last_name="Guest"
        )
        service, session, _ = build(make_page([make_order(1, email="a@example.com")]), session=session)

        result = await service.sync_orders()

        lookup = self._guest_lookups(session)[0]
        self.assertEqual(_compiled_params(lookup)["customer_type_1"], "guest")
        self.assertEqual(result.guests_created, 1)
        self.assertNotEqual(session.orders[1]["customer_id"], registered["id"])

    async def test_existing_guest_is_reused_without_modification(self) -> None:
        session = FakeSession()
        guest = session.add_guest("a@example.com", "Gina", "Guest")
        snapshot = dict(guest)
        orders = [make_order(1, email="A@Example.com"), make_order(2, email="a@example.com")]
        service, session, _ = build(make_page(orders), session=session)

        result = await service.sync_orders()

        self.assertEqual(result.guests_created, 0)
        self.assertEqual(result.guests_reused, 2)
        self.assertEqual(guest, snapshot)
        self.assertEqual(session.writes("customers"), [])



class MoneyBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def test_max_money_is_the_numeric_14_4_maximum(self) -> None:
        # numeric(14, 4): 10 integer digits + 4 decimals.
        self.assertEqual(_MAX_MONEY, Decimal("9999999999.9999"))

    def test_money_range_boundaries(self) -> None:
        cases = {
            "0": True,
            "9999999999": True,
            "9999999999.9999": True,
            "-9999999999.9999": True,
            # Rounded to 4 decimals first (half away from zero), like PostgreSQL.
            "9999999999.99994": True,
            "9999999999.99995": False,
            "-9999999999.99994": True,
            "-9999999999.99995": False,
            "10000000000": False,
            "10000000000.0000": False,
            "-10000000000": False,
            "1E+20": False,
            "NaN": False,
            "Infinity": False,
            "-Infinity": False,
        }
        for text, expected in cases.items():
            with self.subTest(amount=text):
                self.assertIs(_money_in_range(Decimal(text)), expected)

    async def test_order_total_at_the_maximum_is_accepted(self) -> None:
        service, session, _ = build(
            make_page([make_order(total=Decimal("9999999999.9999"))])
        )

        result = await service.sync_orders()

        self.assertEqual(result.invalid_records, 0)
        self.assertEqual(result.orders_created, 1)
        self.assertEqual(session.orders[1000]["total"], Decimal("9999999999.9999"))

    async def test_order_total_above_the_maximum_is_rejected(self) -> None:
        for text in ("10000000000", "9999999999.99995"):
            with self.subTest(total=text):
                service, session, _ = build(make_page([make_order(total=Decimal(text))]))

                result = await service.sync_orders()

                self.assertEqual(result.invalid_records, 1)
                self.assertEqual(result.orders_created, 0)
                self.assertEqual(session.orders, {})
                self.assertIn("amount_out_of_range", result.errors[0].message)

    async def test_every_order_amount_column_uses_the_boundary(self) -> None:
        for field_name in ("total_tax", "shipping_total", "discount_total"):
            with self.subTest(field=field_name, value="max"):
                service, _, _ = build(
                    make_page([make_order(**{field_name: Decimal("9999999999.9999")})])
                )
                result = await service.sync_orders()
                self.assertEqual(result.invalid_records, 0)
            with self.subTest(field=field_name, value="over"):
                service, _, _ = build(
                    make_page([make_order(**{field_name: Decimal("10000000000")})])
                )
                result = await service.sync_orders()
                self.assertEqual(result.invalid_records, 1)

    async def test_line_item_amounts_use_the_boundary(self) -> None:
        for field_name in ("price", "subtotal", "total", "total_tax"):
            with self.subTest(field=field_name, value="max"):
                item = make_line_item(1, **{field_name: Decimal("9999999999.9999")})
                service, _, _ = build(make_page([make_order(line_items=[item])]))
                result = await service.sync_orders()
                self.assertEqual(result.invalid_records, 0)
            with self.subTest(field=field_name, value="over"):
                item = make_line_item(1, **{field_name: Decimal("10000000000")})
                service, _, _ = build(make_page([make_order(line_items=[item])]))
                result = await service.sync_orders()
                self.assertEqual(result.invalid_records, 1)


class ResultTests(unittest.TestCase):
    def test_guest_email_check_only_trims_spaces(self) -> None:
        self.assertFalse(_has_guest_email(None))
        self.assertFalse(_has_guest_email("  "))
        self.assertTrue(_has_guest_email("a@example.com"))
        # btrim() removes spaces only, so a tab-only email still yields a key.
        self.assertTrue(_has_guest_email("\t"))


if __name__ == "__main__":
    unittest.main()
