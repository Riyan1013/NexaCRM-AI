"""Shared pagination envelope and limits for list endpoints."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Generic, TypeVar

from pydantic import BaseModel, Field

DEFAULT_PAGE = 1
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100

ItemT = TypeVar("ItemT")


class Page(BaseModel, Generic[ItemT]):
    """Offset-based pagination envelope shared by every list endpoint."""

    items: list[ItemT] = Field(
        description="Items on the requested page; empty when out of range.",
    )
    page: int = Field(
        ge=1,
        description="Requested 1-based page number.",
    )
    page_size: int = Field(
        ge=1,
        le=MAX_PAGE_SIZE,
        description="Number of items requested per page, between 1 and 100.",
    )
    total_records: int = Field(
        ge=0,
        description="Total records matching the active filters.",
    )
    total_pages: int = Field(
        ge=0,
        description=(
            "Total pages at the current page size; zero when nothing matches."
        ),
    )

    @classmethod
    def create(
        cls,
        *,
        items: Sequence[ItemT],
        page: int,
        page_size: int,
        total_records: int,
    ) -> Page[ItemT]:
        """Build a page envelope, deriving ``total_pages`` from the count."""
        if page_size < 1 or page_size > MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}.")
        if page < 1:
            raise ValueError("page must be at least 1.")
        if total_records < 0:
            raise ValueError("total_records cannot be negative.")
        total_pages = (total_records + page_size - 1) // page_size
        return cls(
            items=list(items),
            page=page,
            page_size=page_size,
            total_records=total_records,
            total_pages=total_pages,
        )
