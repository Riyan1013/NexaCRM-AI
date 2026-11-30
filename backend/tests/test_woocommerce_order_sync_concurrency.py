"""Real PostgreSQL concurrency test for the WooCommerce order-sync advisory lock.

Run from the backend directory:
    python -m pytest tests/test_woocommerce_order_sync_concurrency.py -v --tb=short

Safety: the engine is created from the dedicated ``Settings.test_database_url``
(default: local PostgreSQL database ``nexacrm_schema_test``), never from the
application ``DATABASE_URL``. The test still refuses to run unless
current_database() is exactly ``nexacrm_schema_test``. It does not truncate or
modify application records; it only opens two transactions and acquires the
sync lock.
"""

import asyncio
import selectors
import unittest

from sqlalchemy import text

from app.core.config import get_test_settings
from app.database.session import create_engine, create_session_factory
from app.services.woocommerce.orders import OrderSyncService


EXPECTED_DATABASE = "nexacrm_schema_test"
LOCK_WAIT_SECONDS = 0.25
ACQUIRE_TIMEOUT_SECONDS = 5.0
LOCK_TIMEOUT_MS = 4000


def run_async(coro):
    """Run async SQLAlchemy code with a Windows-compatible selector loop."""
    return asyncio.run(
        coro,
        loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
    )


class PostgreSQLOrderSyncConcurrencyTests(unittest.TestCase):
    def test_second_session_waits_until_first_transaction_commits(self):
        run_async(self._exercise_advisory_lock())

    async def _exercise_advisory_lock(self):
        engine = create_engine(get_test_settings())

        try:
            # Refuse to run against Supabase or any database other than the
            # explicitly designated disposable local integration-test database.
            async with engine.connect() as connection:
                database_name = (
                    await connection.execute(text("SELECT current_database()"))
                ).scalar_one()

            if database_name != EXPECTED_DATABASE:
                self.fail(
                    "Safety stop: expected database "
                    f"{EXPECTED_DATABASE!r}, got {database_name!r}. "
                    "Restore the local DATABASE_URL before running this test."
                )

            session_factory = create_session_factory(engine)
            acquired_by_second = asyncio.Event()
            second_backend_pid = None

            async with session_factory() as first_session:
                first_backend_pid = (
                    await first_session.execute(text("SELECT pg_backend_pid()"))
                ).scalar_one()

                first_service = OrderSyncService(
                    first_session,
                    client=object(),  # The lock test does not call the client.
                    lock_timeout_ms=LOCK_TIMEOUT_MS,
                )
                await first_service._acquire_run_lock()

                async def second_transaction():
                    nonlocal second_backend_pid

                    async with session_factory() as second_session:
                        second_backend_pid = (
                            await second_session.execute(
                                text("SELECT pg_backend_pid()")
                            )
                        ).scalar_one()

                        second_service = OrderSyncService(
                            second_session,
                            client=object(),
                            lock_timeout_ms=LOCK_TIMEOUT_MS,
                        )
                        await second_service._acquire_run_lock()
                        acquired_by_second.set()
                        await second_session.commit()

                second_task = asyncio.create_task(second_transaction())

                try:
                    # If advisory locking is absent or ineffective, the second
                    # session acquires immediately and this assertion fails.
                    with self.assertRaises(asyncio.TimeoutError):
                        await asyncio.wait_for(
                            acquired_by_second.wait(),
                            timeout=LOCK_WAIT_SECONDS,
                        )

                    self.assertFalse(
                        second_task.done(),
                        "The second transaction should still be waiting "
                        "for the first transaction's advisory lock.",
                    )
                    self.assertNotEqual(
                        first_backend_pid,
                        second_backend_pid,
                        "The test must use two distinct PostgreSQL connections.",
                    )

                    # Transaction-level advisory locks are released on commit.
                    await first_session.commit()

                    await asyncio.wait_for(
                        second_task,
                        timeout=ACQUIRE_TIMEOUT_SECONDS,
                    )
                    self.assertTrue(
                        acquired_by_second.is_set(),
                        "The second transaction did not acquire the lock "
                        "after the first transaction committed.",
                    )

                finally:
                    # Ensure the waiting task cannot leak if an assertion fails.
                    if not second_task.done():
                        await first_session.rollback()
                        try:
                            await asyncio.wait_for(
                                second_task,
                                timeout=ACQUIRE_TIMEOUT_SECONDS,
                            )
                        except Exception:
                            second_task.cancel()
                            try:
                                await second_task
                            except BaseException:
                                pass

        finally:
            await engine.dispose()


if __name__ == "__main__":
    unittest.main()
