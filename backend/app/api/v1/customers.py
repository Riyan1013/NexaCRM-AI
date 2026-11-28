"""Customer API routes.

Read-only endpoints over the customer profiles synchronized from
WooCommerce. Path parameters always use internal NexaCRM identifiers;
WooCommerce identifiers appear only as response fields.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.repositories.customers import CustomerFilters, CustomerRepository
from app.schemas.customers import CustomerDetail, CustomerSummary
from app.schemas.orders import OrderSummary
from app.schemas.pagination import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    Page,
)

router = APIRouter(prefix="/customers", tags=["Customers"])


@router.get(
    "",
    response_model=Page[CustomerSummary],
    summary="List customers",
    description=(
        "Return one page of customer profiles, newest first. The optional "
        "search term matches email, first name, last name, and company; the "
        "remaining filters are exact matches. Pages beyond the last one "
        "return an empty item list."
    ),
)
async def list_customers(
    session: AsyncSession = Depends(get_db),
    search: Annotated[
        str | None,
        Query(
            description=(
                "Case-insensitive contains match across email, first name, "
                "last name, and company. Wildcard characters in the term "
                "are matched literally."
            ),
        ),
    ] = None,
    customer_type: Annotated[
        Literal["registered", "guest"] | None,
        Query(description="Exact customer type to return."),
    ] = None,
    is_paying_customer: Annotated[
        bool | None,
        Query(description="Exact WooCommerce paying-customer flag."),
    ] = None,
    country: Annotated[
        str | None,
        Query(description="Exact country to match, case-sensitive."),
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
) -> Page[CustomerSummary]:
    """Return one page of customer summaries."""
    repository = CustomerRepository(session)
    customers, total_records = await repository.list(
        page=page,
        page_size=page_size,
        filters=CustomerFilters(
            search=search,
            customer_type=customer_type,
            is_paying_customer=is_paying_customer,
            country=country,
        ),
    )
    return Page.create(
        items=customers,
        page=page,
        page_size=page_size,
        total_records=total_records,
    )


@router.get(
    "/{customer_id}",
    response_model=CustomerDetail,
    summary="Get customer details",
    description=(
        "Return one complete customer profile by its internal identifier, "
        "including the NexaCRM-owned notes and guest-link review fields. "
        "Unknown identifiers return 404."
    ),
)
async def get_customer(
    customer_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> CustomerDetail:
    """Return one customer profile."""
    customer = await CustomerRepository(session).get(customer_id)
    if customer is None:
        raise HTTPException(
            status_code=404,
            detail=f"Customer {customer_id} not found",
        )
    return customer


@router.get(
    "/{customer_id}/orders",
    response_model=Page[OrderSummary],
    summary="List customer orders",
    description=(
        "Return one page of orders belonging to one customer, newest first. "
        "The customer is resolved by its internal identifier; unknown "
        "identifiers return 404. Pages beyond the last one return an "
        "empty item list."
    ),
)
async def list_customer_orders(
    customer_id: UUID,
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
) -> Page[OrderSummary]:
    """Return one page of the customer's orders."""
    repository = CustomerRepository(session)
    customer = await repository.get(customer_id)
    if customer is None:
        raise HTTPException(
            status_code=404,
            detail=f"Customer {customer_id} not found",
        )
    orders, total_records = await repository.list_orders(
        customer_id=customer_id,
        page=page,
        page_size=page_size,
    )
    return Page.create(
        items=orders,
        page=page,
        page_size=page_size,
        total_records=total_records,
    )