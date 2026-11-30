"""Real PostgreSQL integration tests for WooCommerce order synchronization.

Synthetic data only. The engine is created from the dedicated
``Settings.test_database_url`` (default: local PostgreSQL database
``nexacrm_schema_test``), never from the application ``DATABASE_URL``.
Refuses to run unless current_database() is exactly ``nexacrm_schema_test``.
Run from backend:
    python -m pytest tests/test_woocommerce_order_sync_postgres.py -q
"""

from __future__ import annotations

import asyncio
import selectors
import unittest
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select, text

from app.core.config import get_test_settings
from app.database.models import Customer, Order, OrderItem
from app.database.session import create_engine, create_session_factory
from app.integrations.woocommerce.schemas import WooAddress, WooOrder, WooOrderLineItem, WooPage
from app.services.woocommerce.orders import OrderSyncService

ALLOWED_DATABASE = "nexacrm_schema_test"
ORDER_A = 990_000_001
ORDER_B = 990_000_002
ORDER_C = 990_000_003
REGISTERED_WOO_ID = 990_000_077


def run_async(coro):
    return asyncio.run(
        coro,
        loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
    )


def line_item(item_id: int, *, name: str = "Synthetic Widget", total: str = "90.00"):
    return WooOrderLineItem(
        id=item_id, name=name, product_id=990_000_501, variation_id=0,
        quantity=2, sku=f"INTEGRATION-{item_id}", price=Decimal("50.00"),
        subtotal=Decimal("100.00"), total=Decimal(total), total_tax=Decimal("9.00"),
    )


def make_order(
    order_id: int, *, customer_id: int = 0,
    email: str = "postgres-integration@example.test",
    first_name: str = "Postgres", last_name: str = "Integration",
    items=None, total: str = "99.00",
):
    return WooOrder(
        id=order_id, number=str(order_id), status="processing", currency="USD",
        customer_id=customer_id, total=Decimal(total), total_tax=Decimal("9.00"),
        shipping_total=Decimal("5.00"), discount_total=Decimal("10.00"),
        payment_method="cod", payment_method_title="Cash on delivery",
        billing=WooAddress(
            first_name=first_name, last_name=last_name, company="Integration Test",
            address_1="1 Synthetic Test Road", city="Testville", state="TS",
            postcode="00001", country="US", email=email, phone="+10000000000",
        ),
        shipping=WooAddress(
            first_name=first_name, last_name=last_name,
            address_1="2 Synthetic Delivery Road", city="Testville", country="US",
        ),
        line_items=items if items is not None else [line_item(1)],
        refunds=[],
        date_created_gmt=datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc),
        date_modified_gmt=datetime(2026, 3, 2, 10, 0, tzinfo=timezone.utc),
        date_paid_gmt=datetime(2026, 3, 1, 10, 5, tzinfo=timezone.utc),
        date_completed_gmt=None,
    )


def page(*orders):
    return WooPage(
        items=list(orders), invalid_records=[], page=1, per_page=100,
        total=len(orders), total_pages=1, raw_count=len(orders),
    )


class FakeWooClient:
    """Offline client; never performs HTTP requests."""

    def __init__(self, *pages, error=None):
        self.pages = pages
        self.error = error

    async def iter_order_pages(self, **kwargs):
        for item_page in self.pages:
            yield item_page
        if self.error is not None:
            raise self.error


class PostgreSQLOrderSyncIntegrationTests(unittest.TestCase):
    async def open_database(self):
        engine = create_engine(get_test_settings())
        factory = create_session_factory(engine)
        async with engine.connect() as connection:
            db_name = await connection.scalar(text("SELECT current_database()"))
            if db_name != ALLOWED_DATABASE:
                await engine.dispose()
                self.fail(
                    f"Refusing destructive test setup: expected {ALLOWED_DATABASE!r}, "
                    f"connected to {db_name!r}. No cleanup was performed."
                )
            function_exists = await connection.scalar(text(
                "SELECT to_regprocedure("
                "'public.make_guest_identity_key(text,text,text)') IS NOT NULL"
            ))
            if not function_exists:
                await engine.dispose()
                self.fail("Required make_guest_identity_key PostgreSQL function is missing.")
            # This TRUNCATE is permitted only after the exact database-name guard.
            await connection.execute(text(
                "TRUNCATE TABLE order_items, orders, customers, products "
                "RESTART IDENTITY CASCADE"
            ))
            await connection.commit()
        return engine, factory

    def execute(self, coroutine):
        run_async(coroutine)

    def test_create_order_item_and_generated_columns(self):
        async def scenario():
            engine, factory = await self.open_database()
            try:
                async with factory() as session:
                    result = await OrderSyncService(
                        session, FakeWooClient(page(make_order(ORDER_A)))
                    ).sync_orders()
                    self.assertEqual(result.orders_created, 1)
                    self.assertEqual(result.items_created, 1)
                    self.assertEqual(result.guests_created, 1)

                async with factory() as session:
                    order = await session.scalar(select(Order).where(Order.woo_order_id == ORDER_A))
                    self.assertIsNotNone(order)
                    self.assertEqual(order.net_total, Decimal("99.0000"))
                    self.assertEqual(order.refund_state, "none")
                    self.assertEqual(order.billing_email_normalized, "postgres-integration@example.test")
                    guest = await session.get(Customer, order.customer_id)
                    self.assertEqual(guest.customer_type, "guest")
                    self.assertEqual(
                        guest.guest_identity_key,
                        "postgres-integration@example.test\x1fpostgres\x1fintegration",
                    )
                    count = await session.scalar(
                        select(func.count()).select_from(OrderItem).where(OrderItem.order_id == order.id)
                    )
                    self.assertEqual(count, 1)
            finally:
                await engine.dispose()
        self.execute(scenario())

    def test_reimport_is_idempotent(self):
        async def scenario():
            engine, factory = await self.open_database()
            try:
                for _ in range(2):
                    async with factory() as session:
                        await OrderSyncService(
                            session, FakeWooClient(page(make_order(ORDER_B)))
                        ).sync_orders()
                async with factory() as session:
                    orders = await session.scalar(select(func.count()).select_from(Order).where(Order.woo_order_id == ORDER_B))
                    items = await session.scalar(select(func.count()).select_from(OrderItem))
                    guests = await session.scalar(select(func.count()).select_from(Customer).where(Customer.customer_type == "guest"))
                    self.assertEqual((orders, items, guests), (1, 1, 1))
            finally:
                await engine.dispose()
        self.execute(scenario())

    def test_line_item_reconciliation(self):
        async def scenario():
            engine, factory = await self.open_database()
            try:
                initial = make_order(ORDER_A, items=[
                    line_item(11, name="Original item", total="80.00"),
                    line_item(12, name="Removed item", total="20.00"),
                ])
                updated = make_order(ORDER_A, items=[
                    line_item(11, name="Updated item", total="75.00"),
                    line_item(13, name="New item", total="15.00"),
                ], total="90.00")
                async with factory() as session:
                    await OrderSyncService(session, FakeWooClient(page(initial))).sync_orders()
                async with factory() as session:
                    result = await OrderSyncService(session, FakeWooClient(page(updated))).sync_orders()
                    self.assertEqual((result.orders_updated, result.items_updated, result.items_created, result.items_deleted), (1, 1, 1, 1))
                async with factory() as session:
                    order = await session.scalar(select(Order).where(Order.woo_order_id == ORDER_A))
                    rows = (await session.scalars(
                        select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.woo_item_id)
                    )).all()
                    self.assertEqual([row.woo_item_id for row in rows], [11, 13])
                    self.assertEqual(rows[0].name, "Updated item")
                    self.assertEqual(rows[0].line_total, Decimal("75.0000"))
            finally:
                await engine.dispose()
        self.execute(scenario())

    def test_guest_identity_reused_across_orders(self):
        async def scenario():
            engine, factory = await self.open_database()
            try:
                first = make_order(ORDER_A, email="  SAME.person@example.test ", first_name="  Alex ", last_name="Smith")
                second = make_order(ORDER_B, email="same.person@example.test", first_name="Alex", last_name=" Smith ")
                async with factory() as session:
                    result = await OrderSyncService(session, FakeWooClient(page(first, second))).sync_orders()
                    self.assertEqual((result.guests_created, result.guests_reused), (1, 1))
                async with factory() as session:
                    guests = await session.scalar(select(func.count()).select_from(Customer).where(Customer.customer_type == "guest"))
                    customer_ids = (await session.scalars(
                        select(Order.customer_id).where(Order.woo_order_id.in_([ORDER_A, ORDER_B]))
                    )).all()
                    self.assertEqual(guests, 1)
                    self.assertEqual(len(set(customer_ids)), 1)
            finally:
                await engine.dispose()
        self.execute(scenario())

    def test_unexpected_error_rolls_back_order_item_and_guest(self):
        async def scenario():
            engine, factory = await self.open_database()
            try:
                client = FakeWooClient(page(make_order(ORDER_C)), error=RuntimeError("synthetic page failure"))
                async with factory() as session:
                    with self.assertRaisesRegex(RuntimeError, "synthetic page failure"):
                        await OrderSyncService(session, client).sync_orders()
                async with factory() as session:
                    orders = await session.scalar(select(func.count()).select_from(Order).where(Order.woo_order_id == ORDER_C))
                    items = await session.scalar(select(func.count()).select_from(OrderItem))
                    guests = await session.scalar(select(func.count()).select_from(Customer).where(Customer.customer_type == "guest"))
                    self.assertEqual((orders, items, guests), (0, 0, 0))
            finally:
                await engine.dispose()
        self.execute(scenario())

    def test_order_relinked_when_registered_customer_arrives_later(self):
        async def scenario():
            engine, factory = await self.open_database()
            try:
                order = make_order(
                    ORDER_A, customer_id=REGISTERED_WOO_ID,
                    email="registered-buyer@example.test",
                )
                async with factory() as session:
                    result = await OrderSyncService(session, FakeWooClient(page(order))).sync_orders()
                    self.assertEqual(result.orders_unlinked, 1)

                async with factory() as session:
                    saved = await session.scalar(select(Order).where(Order.woo_order_id == ORDER_A))
                    self.assertIsNone(saved.customer_id)
                    session.add(Customer(
                        woo_customer_id=REGISTERED_WOO_ID,
                        customer_type="registered",
                        email="registered-buyer@example.test",
                        first_name="Registered",
                        last_name="Buyer",
                    ))
                    await session.commit()

                async with factory() as session:
                    result = await OrderSyncService(session, FakeWooClient(page())).sync_orders()
                    self.assertEqual(result.orders_relinked, 1)

                async with factory() as session:
                    saved = await session.scalar(select(Order).where(Order.woo_order_id == ORDER_A))
                    customer = await session.scalar(select(Customer).where(Customer.woo_customer_id == REGISTERED_WOO_ID))
                    self.assertIsNotNone(customer)
                    self.assertEqual(saved.customer_id, customer.id)
            finally:
                await engine.dispose()
        self.execute(scenario())


if __name__ == "__main__":
    unittest.main()
