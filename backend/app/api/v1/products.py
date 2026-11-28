"""Product API routes.

Read-only endpoints over the WooCommerce product catalog. Soft-deleted
products are never returned: they are excluded from listings and treated
as missing by the detail endpoint.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.repositories.products import ProductFilters, ProductRepository
from app.schemas.pagination import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    Page,
)
from app.schemas.products import ProductDetail, ProductSummary

router = APIRouter(prefix="/products", tags=["Products"])


@router.get(
    "",
    response_model=Page[ProductSummary],
    summary="List products",
    description=(
        "Return one page of products, alphabetical by name. The optional "
        "search term matches product name and SKU; the remaining filters are "
        "exact matches. Soft-deleted products are always excluded, and pages "
        "beyond the last one return an empty item list."
    ),
)
async def list_products(
    session: AsyncSession = Depends(get_db),
    search: Annotated[
        str | None,
        Query(
            description=(
                "Case-insensitive contains match across product name and "
                "SKU. Wildcard characters in the term are matched literally."
            ),
        ),
    ] = None,
    product_type: Annotated[
        str | None,
        Query(
            description=(
                "Exact product type, for example simple or variable."
            ),
        ),
    ] = None,
    status: Annotated[
        str | None,
        Query(description="Exact product status, for example publish."),
    ] = None,
    stock_status: Annotated[
        str | None,
        Query(
            description="Exact stock status, for example instock.",
        ),
    ] = None,
    page: Annotated[
        int,
        Query(ge=1, description="Requested 1-based page number."),
    ] = DEFAULT_PAGE,
    page_size: Annotated[
        int,
        Query(
            ge=1,
            le=MAX_PAGE_SIZE,
            description="Requested page size, between 1 and 100.",
        ),
    ] = DEFAULT_PAGE_SIZE,
) -> Page[ProductSummary]:
    """Return one page of product summaries."""
    repository = ProductRepository(session)
    products, total_records = await repository.list(
        page=page,
        page_size=page_size,
        filters=ProductFilters(
            search=search,
            product_type=product_type,
            status=status,
            stock_status=stock_status,
        ),
    )
    return Page.create(
        items=products,
        page=page,
        page_size=page_size,
        total_records=total_records,
    )


@router.get(
    "/{product_id}",
    response_model=ProductDetail,
    summary="Get product details",
    description=(
        "Return one complete product by its internal identifier, including "
        "its categories. Soft-deleted products return 404, exactly like "
        "unknown identifiers."
    ),
)
async def get_product(
    product_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> ProductDetail:
    """Return one product."""
    product = await ProductRepository(session).get(product_id)
    if product is None:
        raise HTTPException(
            status_code=404,
            detail=f"Product {product_id} not found",
        )
    return product