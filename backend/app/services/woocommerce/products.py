
"""WooCommerce product synchronization service."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Product
from app.integrations.woocommerce.client import WooCommerceClient
from app.integrations.woocommerce.schemas import WooProduct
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
class ProductSyncError:
    """Safe product synchronization error without customer or credential data."""

    woo_product_id: int | None
    message: str


@dataclass(slots=True)
class ProductSyncResult:
    """Summary of a WooCommerce product synchronization run."""

    pages_processed: int = 0
    products_fetched: int = 0
    products_created: int = 0
    products_updated: int = 0
    invalid_records: int = 0
    records_received: int = 0
    records_skipped: int = 0
    errors: list[ProductSyncError] = field(default_factory=list)
    started_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    completed_at: datetime | None = None

    @property
    def successful(self) -> bool:
        return not self.errors

    @property
    def products_processed(self) -> int:
        return self.products_created + self.products_updated


class ProductSyncService:
    """Synchronize WooCommerce products into NexaCRM.

    WooCommerce is the source of truth. This service only imports product data
    and never sends write requests to the WooCommerce store.
    """

    def __init__(
        self,
        session: AsyncSession,
        client: WooCommerceClient,
    ) -> None:
        self.session = session
        self.client = client

    @staticmethod
    def _map_product(product: WooProduct) -> dict[str, Any]:
        """Convert a validated WooCommerce product into database fields."""

        categories = [
            category.model_dump(mode="json", exclude_none=True)
            for category in product.categories
        ]

        image_url = (
            product.images[0].src
            if product.images
            else None
        )

        # This is the validated product snapshot available from WooProduct.
        # Unknown WooCommerce/plugin fields are intentionally not retained.
        raw_data = product.model_dump(
            mode="json",
            exclude_none=True,
        )

        return {
            "woo_product_id": product.id,
            "name": product.name,
            "slug": product.slug,
            "sku": product.sku,
            "product_type": product.type,
            "status": product.status or "publish",
            "regular_price": product.regular_price,
            "price": product.price,
            "stock_status": product.stock_status,
            "stock_quantity": product.stock_quantity,
            "categories": categories,
            "image_url": image_url,
            "woo_created_at": product.date_created_gmt,
            "woo_modified_at": product.date_modified_gmt,
            "raw_data": raw_data,
            "synced_at": datetime.now(timezone.utc),
            "deleted_at": None,
        }

    async def _upsert_page(
        self,
        products: list[WooProduct],
    ) -> tuple[int, int]:
        """Insert or update one page of products.

        Duplicate WooCommerce IDs within a page are collapsed before the
        PostgreSQL upsert to avoid conflicting updates in one SQL statement.
        """

        if not products:
            return 0, 0

        unique_products = {
            product.id: product
            for product in products
        }

        records = [
            self._map_product(product)
            for product in unique_products.values()
        ]



        woo_ids = list(unique_products.keys())

        existing_result = await self.session.execute(
            select(Product.woo_product_id).where(
                Product.woo_product_id.in_(woo_ids)
            )
        )
        existing_ids = set(existing_result.scalars().all())



        statement = insert(Product).values(records)

        update_fields = {
            "name": statement.excluded.name,
            "slug": statement.excluded.slug,
            "sku": statement.excluded.sku,
            "product_type": statement.excluded.product_type,
            "status": statement.excluded.status,
            "regular_price": statement.excluded.regular_price,
            "price": statement.excluded.price,
            "stock_status": statement.excluded.stock_status,
            "stock_quantity": statement.excluded.stock_quantity,
            "categories": statement.excluded.categories,
            "image_url": statement.excluded.image_url,
            "woo_created_at": statement.excluded.woo_created_at,
            "woo_modified_at": statement.excluded.woo_modified_at,
            "raw_data": statement.excluded.raw_data,
            "synced_at": statement.excluded.synced_at,
            "deleted_at": None,
        }

        statement = statement.on_conflict_do_update(
            index_elements=[Product.woo_product_id],
            set_=update_fields,
        )

        await self.session.execute(statement)

        updated_count = len(existing_ids)
        created_count = len(records) - updated_count

        return created_count, updated_count

    async def _record_failure(
        self,
        result: ProductSyncResult,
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
                    entity_type="products",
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
                    error_message=failure_message("products", exc),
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

    async def sync_products(
        self,
        *,
        per_page: int = 100,
        max_pages: int = 1000,
        triggered_by: Literal["manual", "scheduled", "webhook"] = "manual",
    ) -> ProductSyncResult:
        """Fetch and synchronize all available product pages."""

        result = ProductSyncResult()

        try:
            async for page in self.client.iter_product_pages(
                per_page=per_page,
                max_pages=max_pages,
            ):
                result.pages_processed += 1
                result.records_received += page.raw_count or (
                    len(page.items) + len(page.invalid_records)
                )
                result.products_fetched += len(page.items)
                result.invalid_records += len(page.invalid_records)
                result.records_skipped += len(page.items) - len(
                    {product.id for product in page.items}
                )

                for invalid in page.invalid_records:
                    result.errors.append(
                        ProductSyncError(
                            woo_product_id=invalid.woo_id,
                            message="WooCommerce product failed validation.",
                        )
                    )

                created, updated = await self._upsert_page(page.items)

                result.products_created += created
                result.products_updated += updated

            result.completed_at = datetime.now(timezone.utc)
            status = resolve_sync_status(
                created=result.products_created,
                updated=result.products_updated,
                failed=result.invalid_records,
            )
            await record_sync_log(
                self.session,
                SyncLogRecord(
                    entity_type="products",
                    sync_mode="full",
                    triggered_by=triggered_by,
                    started_at=result.started_at,
                    finished_at=result.completed_at,
                    status=status,
                    pages_fetched=result.pages_processed,
                    records_fetched=result.records_received,
                    records_created=result.products_created,
                    records_updated=result.products_updated,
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
            original_error = getattr(exc, "orig", None)
            sqlstate = getattr(original_error, "sqlstate", None)
            diagnostic = getattr(original_error, "diag", None)
            constraint = getattr(diagnostic, "constraint_name", None)
            column = getattr(diagnostic, "column_name", None)
            table = getattr(diagnostic, "table_name", None)

            logger.error(
                "WooCommerce product sync failed and rolled back "
                "(type=%s, sqlstate=%s, constraint=%s, table=%s, column=%s).",
                type(exc).__name__,
                sqlstate or "unknown",
                constraint or "unknown",
                table or "unknown",
                column or "unknown",
            )
            await self._record_failure(
                result,
                exc,
                triggered_by=triggered_by,
            )
            raise

        logger.info(
            "WooCommerce product sync completed: "
            "fetched=%d created=%d updated=%d invalid=%d pages=%d",
            result.products_fetched,
            result.products_created,
            result.products_updated,
            result.invalid_records,
            result.pages_processed,
        )

        return result
