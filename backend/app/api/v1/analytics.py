"""Analytics API routes.

Read-only endpoints over the PostgreSQL analytics views. Every figure is
computed by the database from synchronized orders; nothing here reads
WooCommerce at request time. Amounts are reported per currency and are
never mixed or converted.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.repositories.analytics import (
    AnalyticsRepository,
    CustomerMetricsFilters,
    DailySalesFilters,
    ProductSalesFilters,
)
from app.schemas.analytics import (
    CustomerMetricsOut,
    DailySalesOut,
    GuestLinkCandidateOut,
    ProductSalesOut,
)
from app.schemas.pagination import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    Page,
)

router = APIRouter(prefix="/analytics", tags=["Analytics"])

# Mirrors the database CHECK constraint ck_orders_currency, which every
# analytics view inherits through the orders table.
CURRENCY_CODE_PATTERN = r"^[A-Z]{3}$"


@router.get(
    "/customer-metrics",
    response_model=Page[CustomerMetricsOut],
    summary="List customer metrics",
    description=(
        "Return one page of per-customer, per-currency lifetime metrics, "
        "highest net revenue first. Metrics for a single customer can be "
        "narrowed with the customer identifier filter."
    ),
)
async def list_customer_metrics(
    session: AsyncSession = Depends(get_db),
    customer_id: Annotated[
        UUID | None,
        Query(description="Internal customer identifier to narrow to."),
    ] = None,
    currency: Annotated[
        str | None,
        Query(
            pattern=CURRENCY_CODE_PATTERN,
            description="Three-letter uppercase currency code, for example USD.",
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
) -> Page[CustomerMetricsOut]:
    """Return one page of per-customer metrics."""
    repository = AnalyticsRepository(session)
    rows, total_records = await repository.list_customer_metrics(
        page=page,
        page_size=page_size,
        filters=CustomerMetricsFilters(
            customer_id=customer_id,
            currency=currency,
        ),
    )
    return Page.create(
        items=rows,
        page=page,
        page_size=page_size,
        total_records=total_records,
    )


@router.get(
    "/daily-sales",
    response_model=Page[DailySalesOut],
    summary="List daily sales",
    description=(
        "Return one page of daily sales totals grouped by UTC day and "
        "currency, newest days first. The date bounds are inclusive."
    ),
)
async def list_daily_sales(
    session: AsyncSession = Depends(get_db),
    currency: Annotated[
        str | None,
        Query(
            pattern=CURRENCY_CODE_PATTERN,
            description="Three-letter uppercase currency code, for example USD.",
        ),
    ] = None,
    date_from: Annotated[
        date | None,
        Query(description="Inclusive lower bound on the UTC sales day."),
    ] = None,
    date_to: Annotated[
        date | None,
        Query(description="Inclusive upper bound on the UTC sales day."),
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
) -> Page[DailySalesOut]:
    """Return one page of daily sales."""
    repository = AnalyticsRepository(session)
    rows, total_records = await repository.list_daily_sales(
        page=page,
        page_size=page_size,
        filters=DailySalesFilters(
            currency=currency,
            date_from=date_from,
            date_to=date_to,
        ),
    )
    return Page.create(
        items=rows,
        page=page,
        page_size=page_size,
        total_records=total_records,
    )


@router.get(
    "/product-sales",
    response_model=Page[ProductSalesOut],
    summary="List product sales",
    description=(
        "Return one page of per-product, per-currency sales, best sellers "
        "first. Metrics for one product can be narrowed with the "
        "WooCommerce product identifier filter."
    ),
)
async def list_product_sales(
    session: AsyncSession = Depends(get_db),
    currency: Annotated[
        str | None,
        Query(
            pattern=CURRENCY_CODE_PATTERN,
            description="Three-letter uppercase currency code, for example USD.",
        ),
    ] = None,
    woo_product_id: Annotated[
        int | None,
        Query(
            ge=1,
            description="WooCommerce product identifier to narrow to.",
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
) -> Page[ProductSalesOut]:
    """Return one page of per-product sales."""
    repository = AnalyticsRepository(session)
    rows, total_records = await repository.list_product_sales(
        page=page,
        page_size=page_size,
        filters=ProductSalesFilters(
            currency=currency,
            woo_product_id=woo_product_id,
        ),
    )
    return Page.create(
        items=rows,
        page=page,
        page_size=page_size,
        total_records=total_records,
    )


@router.get(
    "/guest-link-candidates",
    response_model=Page[GuestLinkCandidateOut],
    summary="List guest link candidates",
    description=(
        "Return one page of guest-to-registered customer match candidates "
        "for human review, most active guest profiles first. Candidates are "
        "suggestions computed by the database, never proof of identity; no "
        "link is created by this read-only endpoint."
    ),
)
async def list_guest_link_candidates(
    session: AsyncSession = Depends(get_db),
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
) -> Page[GuestLinkCandidateOut]:
    """Return one page of guest link candidates."""
    repository = AnalyticsRepository(session)
    rows, total_records = await repository.list_guest_link_candidates(
        page=page,
        page_size=page_size,
    )
    return Page.create(
        items=rows,
        page=page,
        page_size=page_size,
        total_records=total_records,
    )