"""Order API routes.

Read-only endpoints over the orders synchronized from WooCommerce. Listings
stay intentionally lean; line items are included only in the detail
response, where they are loaded in a single additional query.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.repositories.orders import OrderFilters, OrderRepository
from app.schemas.orders import OrderDetail, OrderSummary
from app.schemas.pagination import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    Page,
)

router = APIRouter(prefix="/orders", tags=["Orders"])

# Mirrors the database CHECK constraint ck_orders_currency.
CURRENCY_CODE_PATTERN = r"^[A-Z]{3}$"


@router.get(
    "",
    response_model=Page[OrderSummary],
    summary="List orders",
    description=(
        "Return one page of orders, newest first. All filters are optional "
        "exact matches; the creation bounds are inclusive and applied to the "
        "WooCommerce creation time. Pages beyond the last one return an "
        "empty item list."
    ),
)
async def list_orders(
    session: AsyncSession = Depends(get_db),
    status: Annotated[
        str | None,
        Query(
            description=(
                "Exact order status, for example processing or completed."
            ),
        ),
    ] = None,
    customer_id: Annotated[
        UUID | None,
        Query(
            description=(
                "Internal customer identifier; excludes unmatched guest "
                "checkouts."
            ),
        ),
    ] = None,
    currency: Annotated[
        str | None,
        Query(
            pattern=CURRENCY_CODE_PATTERN,
            description="Three-letter uppercase currency code, for example USD.",
        ),
    ] = None,
    created_from: Annotated[
        datetime | None,
        Query(
            description=(
                "Inclusive lower bound on the WooCommerce creation time, "
                "as ISO 8601."
            ),
        ),
    ] = None,
    created_to: Annotated[
        datetime | None,
        Query(
            description=(
                "Inclusive upper bound on the WooCommerce creation time, "
                "as ISO 8601."
            ),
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
) -> Page[OrderSummary]:
    """Return one page of order summaries."""
    repository = OrderRepository(session)
    orders, total_records = await repository.list(
        page=page,
        page_size=page_size,
        filters=OrderFilters(
            status=status,
            customer_id=customer_id,
            currency=currency,
            created_from=created_from,
            created_to=created_to,
        ),
    )
    return Page.create(
        items=orders,
        page=page,
        page_size=page_size,
        total_records=total_records,
    )


@router.get(
    "/{order_id}",
    response_model=OrderDetail,
    summary="Get order details",
    description=(
        "Return one complete order by its internal identifier, including "
        "its line items, refund totals, and the billing snapshot captured "
        "at purchase time. Unknown identifiers return 404."
    ),
)
async def get_order(
    order_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> OrderDetail:
    """Return one order with its line items."""
    order = await OrderRepository(session).get(order_id)
    if order is None:
        raise HTTPException(
            status_code=404,
            detail=f"Order {order_id} not found",
        )
    return order