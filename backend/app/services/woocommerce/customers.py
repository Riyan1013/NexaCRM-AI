
"""WooCommerce registered-customer synchronization service."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Customer
from app.integrations.woocommerce.client import WooCommerceClient
from app.integrations.woocommerce.schemas import WooCustomer
from app.services.sync_logging import (
    SyncLogRecord,
    failure_message,
    invalid_records_message,
    record_sync_log,
    resolve_sync_status,
    safe_error_details,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CustomerSyncError:
    """Safe synchronization error without personal information."""

    woo_customer_id: int | None
    message: str


@dataclass(slots=True)
class CustomerSyncResult:
    """Summary of a WooCommerce customer synchronization run."""

    pages_processed: int = 0
    customers_fetched: int = 0
    customers_created: int = 0
    customers_updated: int = 0
    invalid_records: int = 0
    records_received: int = 0
    records_skipped: int = 0
    errors: list[CustomerSyncError] = field(default_factory=list)
    started_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    completed_at: datetime | None = None

    @property
    def successful(self) -> bool:
        return not self.errors

    @property
    def customers_processed(self) -> int:
        return self.customers_created + self.customers_updated


class CustomerSyncService:
    """Import registered WooCommerce customers into NexaCRM.

    WooCommerce owns the imported profile fields. NexaCRM-owned fields,
    including notes, tags, email preferences, and guest-link review data,
    are deliberately excluded from upsert updates.
    """

    def __init__(
        self,
        session: AsyncSession,
        client: WooCommerceClient,
    ) -> None:
        self.session = session
        self.client = client

    @staticmethod
    def _map_customer(customer: WooCustomer) -> dict[str, Any]:
        """Convert a validated WooCommerce customer into database fields."""

        billing = customer.billing
        shipping = customer.shipping

        billing_address = billing.model_dump(
            mode="json",
            exclude_none=True,
        )
        shipping_address = shipping.model_dump(
            mode="json",
            exclude_none=True,
        )

        # The customer table's primary contact/address fields use billing
        # details, falling back to the customer's top-level name.
        first_name = billing.first_name or customer.first_name
        last_name = billing.last_name or customer.last_name

        return {
            "woo_customer_id": customer.id,
            "customer_type": "registered",
            "email": customer.email,
            "first_name": first_name,
            "last_name": last_name,
            "phone": billing.phone,
            "company": billing.company,
            "country": billing.country,
            "state": billing.state,
            "city": billing.city,
            "postcode": billing.postcode,
            "billing_address": billing_address,
            "shipping_address": shipping_address,
            "is_paying_customer": customer.is_paying_customer,
            "woo_created_at": customer.date_created_gmt,
            "woo_modified_at": customer.date_modified_gmt,
            "raw_data": customer.model_dump(
                mode="json",
                exclude_none=True,
            ),
            "synced_at": datetime.now(timezone.utc),
        }

    async def _upsert_page(
        self,
        customers: list[WooCustomer],
    ) -> tuple[int, int]:
        """Insert or update one page of registered customers.

        Duplicate WooCommerce IDs within a page are collapsed before
        executing the PostgreSQL upsert.
        """

        if not customers:
            return 0, 0

        unique_customers = {
            customer.id: customer
            for customer in customers
        }

        records = [
            self._map_customer(customer)
            for customer in unique_customers.values()
        ]

        woo_ids = list(unique_customers.keys())

        existing_result = await self.session.execute(
            select(Customer.woo_customer_id).where(
                Customer.woo_customer_id.in_(woo_ids)
            )
        )
        existing_ids = set(existing_result.scalars().all())

        statement = insert(Customer).values(records)

        # Only WooCommerce-owned fields are updated.
        # CRM-owned fields and guest-link review fields are preserved.
        update_fields = {
            "email": statement.excluded.email,
            "first_name": statement.excluded.first_name,
            "last_name": statement.excluded.last_name,
            "phone": statement.excluded.phone,
            "company": statement.excluded.company,
            "country": statement.excluded.country,
            "state": statement.excluded.state,
            "city": statement.excluded.city,
            "postcode": statement.excluded.postcode,
            "billing_address": statement.excluded.billing_address,
            "shipping_address": statement.excluded.shipping_address,
            "is_paying_customer": statement.excluded.is_paying_customer,
            "woo_created_at": statement.excluded.woo_created_at,
            "woo_modified_at": statement.excluded.woo_modified_at,
            "raw_data": statement.excluded.raw_data,
            "synced_at": statement.excluded.synced_at,
        }

        statement = statement.on_conflict_do_update(
            index_elements=[Customer.woo_customer_id],
            set_=update_fields,
        )

        await self.session.execute(statement)

        updated_count = len(existing_ids)
        created_count = len(records) - updated_count

        return created_count, updated_count

    async def _record_failure(
        self,
        result: CustomerSyncResult,
        exc: Exception,
        *,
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
                    entity_type="customers",
                    sync_mode="full",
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
                    error_message=failure_message("customers", exc),
                    error_details=safe_error_details(
                        error_type=type(exc).__name__,
                        invalid_records=result.invalid_records,
                    ),
                ),
            )
            await self.session.commit()
        except Exception as log_exc:
            await self.session.rollback()
            logger.error(
                "Failed to persist the WooCommerce synchronization failure log (%s).",
                type(log_exc).__name__,
            )

    async def sync_customers(
        self,
        *,
        per_page: int = 100,
        max_pages: int = 1000,
        triggered_by: Literal["manual", "scheduled", "webhook"] = "manual",
    ) -> CustomerSyncResult:
        """Fetch and synchronize all registered WooCommerce customers."""

        result = CustomerSyncResult()

        try:
            async for page in self.client.iter_customer_pages(
                per_page=per_page,
                max_pages=max_pages,
            ):
                result.pages_processed += 1
                result.records_received += page.raw_count or (
                    len(page.items) + len(page.invalid_records)
                )
                result.customers_fetched += len(page.items)
                result.invalid_records += len(page.invalid_records)
                result.records_skipped += len(page.items) - len(
                    {customer.id for customer in page.items}
                )

                for invalid in page.invalid_records:
                    result.errors.append(
                        CustomerSyncError(
                            woo_customer_id=invalid.woo_id,
                            message=(
                                "WooCommerce customer failed validation."
                            ),
                        )
                    )

                created, updated = await self._upsert_page(page.items)

                result.customers_created += created
                result.customers_updated += updated

            result.completed_at = datetime.now(timezone.utc)
            status = resolve_sync_status(
                created=result.customers_created,
                updated=result.customers_updated,
                failed=result.invalid_records,
            )
            await record_sync_log(
                self.session,
                SyncLogRecord(
                    entity_type="customers",
                    sync_mode="full",
                    triggered_by=triggered_by,
                    started_at=result.started_at,
                    finished_at=result.completed_at,
                    status=status,
                    pages_fetched=result.pages_processed,
                    records_fetched=result.records_received,
                    records_created=result.customers_created,
                    records_updated=result.customers_updated,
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
                ),
            )
            await self.session.commit()

        except Exception as exc:
            await self.session.rollback()
            # Database error messages can embed bound parameters (customer data),
            # so only the exception type is logged.
            logger.error(
                "WooCommerce customer synchronization failed and was rolled "
                "back (%s).",
                type(exc).__name__,
            )
            await self._record_failure(
                result,
                exc,
                triggered_by=triggered_by,
            )
            raise

        logger.info(
            "WooCommerce customer sync completed: "
            "fetched=%d created=%d updated=%d invalid=%d pages=%d",
            result.customers_fetched,
            result.customers_created,
            result.customers_updated,
            result.invalid_records,
            result.pages_processed,
        )

        return result
