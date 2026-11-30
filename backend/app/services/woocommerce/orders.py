"""WooCommerce order synchronization service."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation
from typing import Any, Literal, Sequence
from uuid import UUID

from sqlalchemy import BigInteger, delete, func, literal, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Customer, Order, OrderItem, Product
from app.integrations.woocommerce.client import WooCommerceClient
from app.integrations.woocommerce.schemas import WooAddress, WooOrder, WooOrderLineItem
from app.services.sync_logging import (
    SyncLogRecord,
    failure_message,
    invalid_records_message,
    record_sync_log,
    resolve_sync_status,
    safe_error_details,
)

logger = logging.getLogger(__name__)

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

# numeric(14, 4): 10 integer digits and 4 decimals, so the largest value is
# 9999999999.9999. PostgreSQL rounds half away from zero to 4 decimals *before*
# the range check, so amounts are rounded the same way before comparing.
_MAX_MONEY = Decimal("9999999999.9999")
_MONEY_STEP = Decimal("0.0001")
_MONEY_CONTEXT = Context(prec=100)
_ITEM_INSERT_CHUNK = 500

# Transaction-level advisory lock that serialises order sync runs. Any other code
# that creates guest customers must take the same key first.
# 0x4E584F5253594E43 is the ASCII text "NXORSYNC".
_ORDER_SYNC_LOCK_KEY = 0x4E584F5253594E43
# Fail instead of hanging forever behind a stuck run or a long row lock.
_LOCK_TIMEOUT_MS = 30_000


class OrderSyncConcurrencyError(RuntimeError):
    """The run cannot safely serialise against other order sync runs."""


@dataclass(frozen=True, slots=True)
class OrderSyncError:
    """Safe synchronization error without personal information."""

    woo_order_id: int | None
    message: str


@dataclass(slots=True)
class OrderSyncResult:
    """Summary of a WooCommerce order synchronization run.

    ``orders_unlinked`` counts orders imported without a CRM customer at import
    time; ``orders_relinked`` counts orders that were attached (or re-pointed) to
    their registered customer by the end-of-run relink step.
    ``orders_link_preserved`` counts orders whose WooCommerce customer changed to
    one that is not synced yet, so the previous registered link was kept until
    the relink step can move it.
    """

    pages_processed: int = 0
    orders_fetched: int = 0
    orders_created: int = 0
    orders_updated: int = 0
    invalid_records: int = 0
    records_received: int = 0
    records_skipped: int = 0
    items_created: int = 0
    items_updated: int = 0
    items_deleted: int = 0
    guests_created: int = 0
    guests_reused: int = 0
    orders_ambiguous_guest: int = 0
    orders_unlinked: int = 0
    orders_relinked: int = 0
    orders_link_preserved: int = 0
    errors: list[OrderSyncError] = field(default_factory=list)
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: datetime | None = None

    @property
    def successful(self) -> bool:
        return not self.errors

    @property
    def orders_processed(self) -> int:
        return self.orders_created + self.orders_updated


def _has_guest_email(email: str | None) -> bool:
    """True when ``make_guest_identity_key`` can produce a key for this email.

    The database function returns NULL when ``btrim(email)`` is empty, and
    ``btrim`` removes only the space character. This check is collation
    independent (it does no case folding). It only decides whether a guest can
    exist; identity matching itself is done by the database function alone.
    """

    return bool((email or "").strip(" "))


def _money_in_range(amount: Decimal) -> bool:
    """True when ``amount`` fits numeric(14, 4) after PostgreSQL's rounding."""

    if not amount.is_finite():
        return False
    try:
        rounded = amount.quantize(
            _MONEY_STEP, rounding=ROUND_HALF_UP, context=_MONEY_CONTEXT
        )
    except InvalidOperation:
        return False
    return abs(rounded) <= _MAX_MONEY


class OrderSyncService:
    """Import WooCommerce orders and their line items into NexaCRM.

    WooCommerce owns all imported order data and is only ever read. The service
    never updates an existing ``customers`` row, so NexaCRM-owned fields (notes,
    tags, email opt-out, guest-link review data) are preserved by construction.
    Guests are never linked to registered customers.
    """

    def __init__(
        self,
        session: AsyncSession,
        client: WooCommerceClient,
        *,
        lock_timeout_ms: int = _LOCK_TIMEOUT_MS,
    ) -> None:
        self.session = session
        self.client = client
        self.lock_timeout_ms = int(lock_timeout_ms)

    # ------------------------------------------------------------------ #
    # Concurrency
    # ------------------------------------------------------------------ #

    async def _acquire_run_lock(self) -> None:
        """Serialise order sync runs with a transaction-level advisory lock.

        Guest customers have no unique key (``make_guest_identity_key`` is a
        matching aid only), so two runs that both find no guest would both create
        one. Holding one lock for the whole transaction makes the second run wait
        until the first has committed, and its guest lookup then sees the guest the
        first run created.

        * ``pg_advisory_xact_lock`` is released by COMMIT or ROLLBACK, also when the
          connection drops, and works behind transaction-mode poolers.
        * One run-wide key, not one per guest: per-guest locks held until commit
          would deadlock when two runs lock different guests in opposite order.
        * ``lock_timeout`` (transaction-local) makes a blocked run fail and roll
          back instead of waiting forever.
        * The lookup relies on READ COMMITTED (each statement sees data committed
          while it waited), so any stricter level is refused.

        Any other code that creates guest customers must take the same lock.
        """

        await self.session.execute(
            select(func.set_config("lock_timeout", str(self.lock_timeout_ms), True))
        )
        await self.session.execute(
            select(
                func.pg_advisory_xact_lock(literal(_ORDER_SYNC_LOCK_KEY, BigInteger))
            )
        )
        isolation = await self.session.execute(
            select(func.current_setting("transaction_isolation"))
        )
        if str(isolation.scalar_one()).lower() != "read committed":
            raise OrderSyncConcurrencyError(
                "Order sync needs READ COMMITTED transactions to deduplicate guests."
            )

    # ------------------------------------------------------------------ #
    # Validation and mapping
    # ------------------------------------------------------------------ #

    @staticmethod
    def _validate_order(order: WooOrder) -> str | None:
        """Return a reason code when the order would violate a database rule.

        Reason codes never contain customer data.
        """

        if order.date_created_gmt is None:
            return "missing_created_date"
        if not _CURRENCY_RE.match(order.currency or ""):
            return "invalid_currency"

        refunded = order.refunded_total
        amounts = (
            order.total,
            order.total_tax,
            order.shipping_total,
            order.discount_total,
            refunded,
        )
        # Check finiteness and numeric(14, 4) range before comparisons: Decimal
        # NaN raises InvalidOperation for ordering comparisons such as ``< 0``.
        if not all(_money_in_range(amount) for amount in amounts):
            return "amount_out_of_range"
        if any(amount < 0 for amount in amounts):
            return "negative_amount"
        if refunded > order.total:
            return "refund_exceeds_total"
        if order.status == "refunded" and refunded != order.total:
            return "refunded_status_mismatch"

        seen_items: set[int] = set()
        for item in order.line_items:
            if item.id in seen_items:
                return "duplicate_line_item"
            seen_items.add(item.id)
            if item.quantity < 1:
                return "invalid_item_quantity"
            item_amounts = (item.price, item.subtotal, item.total, item.total_tax)
            # As above, reject non-finite/out-of-range values before comparisons.
            if not all(_money_in_range(amount) for amount in item_amounts):
                return "item_amount_out_of_range"
            if any(amount < 0 for amount in item_amounts):
                return "negative_item_amount"
        return None

    @staticmethod
    def _map_order(order: WooOrder, customer_id: UUID | None) -> dict[str, Any]:
        """Convert a validated WooCommerce order into ``orders`` columns.

        Generated columns (``net_total``, ``refund_state``,
        ``billing_email_normalized``, ``billing_guest_key``) are never included.
        """

        billing = order.billing
        return {
            "woo_order_id": order.id,
            "order_number": order.number or str(order.id),
            "customer_id": customer_id,
            "woo_customer_id": order.customer_id or None,
            "status": order.status,
            "currency": order.currency,
            "total": order.total,
            "total_tax": order.total_tax,
            "shipping_total": order.shipping_total,
            "discount_total": order.discount_total,
            "refunded_total": order.refunded_total,
            "payment_method": order.payment_method,
            "payment_method_title": order.payment_method_title,
            "billing_first_name": billing.first_name,
            "billing_last_name": billing.last_name,
            "billing_company": billing.company,
            "billing_email": billing.email,
            "billing_phone": billing.phone,
            "billing_address_1": billing.address_1,
            "billing_address_2": billing.address_2,
            "billing_city": billing.city,
            "billing_state": billing.state,
            "billing_postcode": billing.postcode,
            "billing_country": billing.country,
            "shipping_address": order.shipping.model_dump(mode="json", exclude_none=True),
            "woo_created_at": order.date_created_gmt,
            "woo_modified_at": order.date_modified_gmt,
            "paid_at": order.date_paid_gmt,
            "completed_at": order.date_completed_gmt,
            "raw_data": order.model_dump(mode="json", exclude_none=True),
            "synced_at": datetime.now(timezone.utc),
        }

    @staticmethod
    def _map_item(
        item: WooOrderLineItem,
        order_pk: UUID,
        product_pk: UUID | None,
    ) -> dict[str, Any]:
        """Convert a WooCommerce line item into ``order_items`` columns."""

        return {
            "order_id": order_pk,
            "woo_item_id": item.id,
            "product_id": product_pk,
            # WooCommerce uses 0 for "no product" / "not a variation".
            "woo_product_id": item.product_id or None,
            "woo_variation_id": item.variation_id or None,
            "sku": item.sku,
            "name": item.name,
            "quantity": item.quantity,
            "unit_price": item.price,
            "line_subtotal": item.subtotal,
            "line_total": item.total,
            "line_tax": item.total_tax,
        }

    @staticmethod
    def _map_guest(order: WooOrder) -> dict[str, Any]:
        """Build a new guest customer from the order's billing information."""

        billing: WooAddress = order.billing
        return {
            "customer_type": "guest",
            "email": billing.email,
            "first_name": billing.first_name,
            "last_name": billing.last_name,
            "phone": billing.phone,
            "company": billing.company,
            "country": billing.country,
            "state": billing.state,
            "city": billing.city,
            "postcode": billing.postcode,
            "billing_address": billing.model_dump(mode="json", exclude_none=True),
            "shipping_address": order.shipping.model_dump(mode="json", exclude_none=True),
            "woo_created_at": order.date_created_gmt,
            "synced_at": datetime.now(timezone.utc),
        }

    # ------------------------------------------------------------------ #
    # Customer resolution
    # ------------------------------------------------------------------ #

    async def _resolve_guest(
        self,
        order: WooOrder,
        result: OrderSyncResult,
    ) -> UUID | None:
        """Find or create the guest customer for a guest order.

        Every guest order is resolved by the database ``make_guest_identity_key``
        function; no identity normalisation happens in Python, so the database's
        own ``lower()``/collation decides what is the same person. Only
        ``customer_type = 'guest'`` rows are considered, so a guest is never
        matched to a registered customer. Zero matches create a guest, one match
        reuses it unchanged, and several matches leave the order unlinked. A guest
        inserted earlier in this transaction is visible to later lookups (same
        connection), and the run-wide advisory lock keeps other runs out.
        """

        billing = order.billing
        if not _has_guest_email(billing.email):
            # The database requires an email for guests; keep only the snapshot.
            return None

        lookup = await self.session.execute(
            select(Customer.id).where(
                Customer.customer_type == "guest",
                Customer.guest_identity_key
                == func.make_guest_identity_key(
                    billing.email,
                    billing.first_name,
                    billing.last_name,
                ),
            )
        )
        matches = list(lookup.scalars().all())

        if len(matches) > 1:
            result.orders_ambiguous_guest += 1
            return None

        if len(matches) == 1:
            result.guests_reused += 1
            return matches[0]

        created = await self.session.execute(
            insert(Customer).values(self._map_guest(order)).returning(Customer.id)
        )
        guest_id = created.scalar_one()
        result.guests_created += 1
        return guest_id

    async def _resolve_customer(
        self,
        order: WooOrder,
        existing: tuple[UUID, int, UUID | None, int | None] | None,
        registered: dict[int, UUID],
        result: OrderSyncResult,
    ) -> UUID | None:
        """Return the CRM customer id for an order (``None`` when unlinked)."""

        existing_customer_id = existing[2] if existing else None
        existing_woo_customer_id = existing[3] if existing else None

        if order.customer_id > 0:
            customer_id = registered.get(order.customer_id)
            if customer_id is None and existing_customer_id is not None:
                # Preservation rule: the incoming WooCommerce customer is not
                # synced yet, but the order already points at a registered CRM
                # customer (``woo_customer_id`` is only ever set on orders linked
                # by WooCommerce ID). Never replace a valid link with NULL.
                # ``woo_customer_id`` still follows WooCommerce, and the relink
                # step repoints the order once the new customer is synced.
                if existing_woo_customer_id is not None:
                    customer_id = existing_customer_id
                    if existing_woo_customer_id != order.customer_id:
                        result.orders_link_preserved += 1
            return customer_id

        # Guest order. Keep an established guest link instead of re-resolving it.
        if existing_customer_id is not None and existing_woo_customer_id is None:
            return existing_customer_id
        return await self._resolve_guest(order, result)

    # ------------------------------------------------------------------ #
    # Page processing
    # ------------------------------------------------------------------ #

    async def _process_page(
        self,
        orders: Sequence[WooOrder],
        result: OrderSyncResult,
    ) -> None:
        """Validate, resolve customers, and upsert one page of orders and items."""

        # Duplicate WooCommerce IDs inside a page collapse; the last one wins.
        unique_orders = {order.id: order for order in orders}
        result.records_skipped += len(orders) - len(unique_orders)

        valid: list[WooOrder] = []
        for order in unique_orders.values():
            reason = self._validate_order(order)
            if reason is None:
                valid.append(order)
                continue
            result.invalid_records += 1
            result.errors.append(
                OrderSyncError(order.id, f"WooCommerce order rejected: {reason}.")
            )
        if not valid:
            return

        woo_ids = [order.id for order in valid]

        existing_rows = await self.session.execute(
            select(
                Order.id,
                Order.woo_order_id,
                Order.customer_id,
                Order.woo_customer_id,
            ).where(Order.woo_order_id.in_(woo_ids))
        )
        existing: dict[int, tuple[UUID, int, UUID | None, int | None]] = {
            row[1]: tuple(row) for row in existing_rows.all()
        }

        registered_ids = sorted({o.customer_id for o in valid if o.customer_id > 0})
        registered: dict[int, UUID] = {}
        if registered_ids:
            registered_rows = await self.session.execute(
                select(Customer.woo_customer_id, Customer.id).where(
                    Customer.customer_type == "registered",
                    Customer.woo_customer_id.in_(registered_ids),
                )
            )
            registered = {row[0]: row[1] for row in registered_rows.all()}

        product_ids = sorted(
            {
                item.product_id
                for order in valid
                for item in order.line_items
                if item.product_id > 0
            }
        )
        products: dict[int, UUID] = {}
        if product_ids:
            product_rows = await self.session.execute(
                select(Product.woo_product_id, Product.id).where(
                    Product.woo_product_id.in_(product_ids)
                )
            )
            products = {row[0]: row[1] for row in product_rows.all()}

        records: list[dict[str, Any]] = []
        for order in valid:
            customer_id = await self._resolve_customer(
                order,
                existing.get(order.id),
                registered,
                result,
            )
            if customer_id is None:
                result.orders_unlinked += 1
            records.append(self._map_order(order, customer_id))

        statement = insert(Order).values(records)
        # Everything except the identity key; generated columns are never listed.
        update_fields = {
            column: statement.excluded[column]
            for column in records[0]
            if column != "woo_order_id"
        }
        statement = statement.on_conflict_do_update(
            index_elements=[Order.woo_order_id],
            set_=update_fields,
        ).returning(Order.id, Order.woo_order_id)

        upserted = await self.session.execute(statement)
        order_pks: dict[int, UUID] = {row[1]: row[0] for row in upserted.all()}

        for order in valid:
            if order.id in existing:
                result.orders_updated += 1
            else:
                result.orders_created += 1

        await self._sync_items(valid, order_pks, existing, products, result)

    async def _sync_items(
        self,
        orders: Sequence[WooOrder],
        order_pks: dict[int, UUID],
        existing_orders: dict[int, tuple[UUID, int, UUID | None, int | None]],
        products: dict[int, UUID],
        result: OrderSyncResult,
    ) -> None:
        """Reconcile line items: insert new, update changed, delete removed."""

        existing_items: dict[UUID, set[int]] = {}
        existing_order_pks = [
            order_pks[order.id] for order in orders if order.id in existing_orders
        ]
        if existing_order_pks:
            item_rows = await self.session.execute(
                select(OrderItem.order_id, OrderItem.woo_item_id).where(
                    OrderItem.order_id.in_(existing_order_pks)
                )
            )
            for order_pk, woo_item_id in item_rows.all():
                existing_items.setdefault(order_pk, set()).add(woo_item_id)

        item_records: list[dict[str, Any]] = []
        stale: dict[UUID, list[int]] = {}

        for order in orders:
            order_pk = order_pks[order.id]
            known = existing_items.get(order_pk, set())
            incoming = {item.id for item in order.line_items}

            for item in order.line_items:
                item_records.append(
                    self._map_item(item, order_pk, products.get(item.product_id))
                )
                if item.id in known:
                    result.items_updated += 1
                else:
                    result.items_created += 1

            removed = sorted(known - incoming)
            if removed:
                stale[order_pk] = removed

        for start in range(0, len(item_records), _ITEM_INSERT_CHUNK):
            chunk = item_records[start : start + _ITEM_INSERT_CHUNK]
            statement = insert(OrderItem).values(chunk)
            update_fields = {
                column: statement.excluded[column]
                for column in chunk[0]
                if column not in ("order_id", "woo_item_id")
            }
            await self.session.execute(
                statement.on_conflict_do_update(
                    index_elements=[OrderItem.order_id, OrderItem.woo_item_id],
                    set_=update_fields,
                )
            )

        for order_pk, removed in stale.items():
            await self.session.execute(
                delete(OrderItem).where(
                    OrderItem.order_id == order_pk,
                    OrderItem.woo_item_id.in_(removed),
                )
            )
            result.items_deleted += len(removed)

    async def _relink_registered_orders(self) -> int:
        """Attach orders to registered customers that were synced after the order.

        Two steps, both matching on ``woo_customer_id`` and registered customers
        only (guests are never involved):

        1. orders without a customer get the matching customer;
        2. orders whose link was preserved while their WooCommerce customer was
           not synced (link and ``woo_customer_id`` disagree) are repointed.
        """

        relinked = 0
        for stale_only in (False, True):
            conditions = [
                Order.woo_customer_id.is_not(None),
                Order.woo_customer_id == Customer.woo_customer_id,
                Customer.customer_type == "registered",
            ]
            if stale_only:
                conditions += [
                    Order.customer_id.is_not(None),
                    Order.customer_id != Customer.id,
                ]
            else:
                conditions.append(Order.customer_id.is_(None))
            outcome = await self.session.execute(
                update(Order)
                .where(*conditions)
                .values(customer_id=Customer.id)
                .execution_options(synchronize_session=False)
            )
            relinked += max(int(outcome.rowcount or 0), 0)
        return relinked

    # ------------------------------------------------------------------ #
    # Entry point
    # ------------------------------------------------------------------ #

    async def _record_failure(
        self,
        result: OrderSyncResult,
        exc: Exception,
        *,
        modified_after: datetime | None,
        triggered_by: Literal["manual", "scheduled", "webhook"],
    ) -> None:
        """Persist the failure log after the synchronization rollback.

        A failure to write the failure log must not replace the original
        synchronization error, so it is logged locally and swallowed here.
        """

        finished_at = datetime.now(timezone.utc)
        try:
            await record_sync_log(
                self.session,
                SyncLogRecord(
                    entity_type="orders",
                    sync_mode=(
                        "incremental" if modified_after is not None else "full"
                    ),
                    triggered_by=triggered_by,
                    started_at=result.started_at,
                    finished_at=finished_at,
                    status="failed",
                    pages_fetched=result.pages_processed,
                    records_fetched=result.records_received,
                    records_created=0,
                    records_updated=0,
                    records_skipped=0,
                    records_failed=result.records_received,
                    error_message=failure_message("orders", exc),
                    error_details=safe_error_details(
                        error_type=type(exc).__name__,
                        invalid_records=result.invalid_records,
                    ),
                    modified_after=modified_after,
                ),
            )
            await self.session.commit()
        except Exception as log_exc:
            await self.session.rollback()
            logger.error(
                "Failed to persist the WooCommerce synchronization failure log (%s).",
                type(log_exc).__name__,
             )

    async def sync_orders(
        self,
        *,
        per_page: int = 100,
        max_pages: int = 1000,
        status: str | Sequence[str] | None = None,
        modified_after: datetime | None = None,
        triggered_by: Literal["manual", "scheduled", "webhook"] = "manual",
    ) -> OrderSyncResult:
        """Fetch and synchronize WooCommerce orders in one transaction.

        Any unexpected error rolls the whole run back and is re-raised.
        Individual invalid orders are skipped and reported without personal data.
        """

        result = OrderSyncResult()

        try:
            await self._acquire_run_lock()

            # Ordering by id keeps pagination stable while orders are being edited.
            async for page in self.client.iter_order_pages(
                per_page=per_page,
                max_pages=max_pages,
                status=status,
                modified_after=modified_after,
                order="asc",
                orderby="id",
            ):
                result.pages_processed += 1
                result.records_received += page.raw_count or (
                    len(page.items) + len(page.invalid_records)
                )
                result.orders_fetched += len(page.items)
                result.invalid_records += len(page.invalid_records)

                for invalid in page.invalid_records:
                    result.errors.append(
                        OrderSyncError(
                            woo_order_id=invalid.woo_id,
                            message="WooCommerce order failed validation.",
                        )
                    )

                await self._process_page(page.items, result)

            result.orders_relinked = await self._relink_registered_orders()
            result.completed_at = datetime.now(timezone.utc)
            status_value = resolve_sync_status(
                created=result.orders_created,
                updated=result.orders_updated,
                failed=result.invalid_records,
            )
            await record_sync_log(
                self.session,
                SyncLogRecord(
                    entity_type="orders",
                    sync_mode=(
                        "incremental" if modified_after is not None else "full"
                    ),
                    triggered_by=triggered_by,
                    started_at=result.started_at,
                    finished_at=result.completed_at,
                    status=status_value,
                    pages_fetched=result.pages_processed,
                    records_fetched=result.records_received,
                    records_created=result.orders_created,
                    records_updated=result.orders_updated,
                    records_skipped=result.records_skipped,
                    records_failed=result.invalid_records,
                    error_message=(
                        invalid_records_message(result.invalid_records)
                        if result.invalid_records
                        else None
                    ),
                    error_details=safe_error_details(
                        invalid_records=result.invalid_records
                    ),
                    modified_after=modified_after,
                ),
            )
            await self.session.commit()

        except Exception as exc:
            await self.session.rollback()
            # Database error messages can embed bound parameters (customer data),
            # so only the exception type is logged.
            logger.error(
                "WooCommerce order synchronization failed and was rolled back (%s).",
                type(exc).__name__,
            )
            await self._record_failure(
                result,
                exc,
                modified_after=modified_after,
                triggered_by=triggered_by,
            )
            raise

        logger.info(
            "WooCommerce order sync completed: fetched=%d created=%d updated=%d "
            "invalid=%d items_created=%d items_updated=%d items_deleted=%d "
            "guests_created=%d guests_reused=%d unlinked=%d relinked=%d "
            "link_preserved=%d pages=%d",
            result.orders_fetched,
            result.orders_created,
            result.orders_updated,
            result.invalid_records,
            result.items_created,
            result.items_updated,
            result.items_deleted,
            result.guests_created,
            result.guests_reused,
            result.orders_unlinked,
            result.orders_relinked,
            result.orders_link_preserved,
            result.pages_processed,
        )

        return result
