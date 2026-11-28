"""Read-only product queries."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import ColumnExpressionArgument, func, or_, select

from app.database.models import Product
from app.repositories.base import BaseRepository, page_to_offset


@dataclass(frozen=True, slots=True)
class ProductFilters:
    """Filters applied to the product listing.

    ``search`` performs a case-insensitive contains match across name and
    SKU; ILIKE wildcards in the input are escaped so they match literally.
    """

    search: str | None = None
    product_type: str | None = None
    status: str | None = None
    stock_status: str | None = None


def _product_conditions(
    filters: ProductFilters,
) -> list[ColumnExpressionArgument[bool]]:
    """Translate listing filters into parameterized WHERE conditions.

    Soft-deleted products (``deleted_at IS NOT NULL``) are always excluded,
    in listings and detail lookups alike.
    """
    conditions: list[ColumnExpressionArgument[bool]] = [Product.deleted_at.is_(None)]

    if filters.search:
        conditions.append(
            or_(
                Product.name.icontains(filters.search, autoescape=True),
                Product.sku.icontains(filters.search, autoescape=True),
            )
        )
    if filters.product_type is not None:
        conditions.append(Product.product_type == filters.product_type)
    if filters.status is not None:
        conditions.append(Product.status == filters.status)
    if filters.stock_status is not None:
        conditions.append(Product.stock_status == filters.stock_status)

    return conditions


class ProductRepository(BaseRepository):
    """Read-only access to products, excluding soft-deleted rows."""

    async def list(
        self,
        *,
        page: int,
        page_size: int,
        filters: ProductFilters | None = None,
    ) -> tuple[Sequence[Product], int]:
        """Return one page of live products plus the total matching count.

        Rows are ordered by ``name ASC, id ASC`` so pagination is
        deterministic even when product names collide.
        """
        resolved = filters or ProductFilters()
        conditions = _product_conditions(resolved)

        count_result = await self.session.execute(
            select(func.count()).select_from(Product).where(*conditions)
        )
        total_records = count_result.scalar_one()

        rows_result = await self.session.execute(
            select(Product)
            .where(*conditions)
            .order_by(Product.name.asc(), Product.id.asc())
            .offset(page_to_offset(page, page_size))
            .limit(page_size)
        )
        return rows_result.scalars().all(), total_records

    async def get(self, product_id: UUID) -> Product | None:
        """Return one live product by internal identifier, or ``None``.

        Soft-deleted products are treated as missing so callers translate
        them to the same not-found outcome as unknown identifiers.
        """
        return await self.session.scalar(
            select(Product).where(
                Product.id == product_id,
                Product.deleted_at.is_(None),
            )
        )
