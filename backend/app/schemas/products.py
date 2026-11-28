"""Response schemas for the Product API."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ProductSummary(BaseModel):
    """Product fields returned in listings."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Internal product identifier.")
    woo_product_id: int = Field(description="WooCommerce product identifier.")
    name: str = Field(description="Product name.")
    sku: str | None = Field(description="Stock keeping unit.")
    product_type: str | None = Field(
        description="Product type, for example simple or variable."
    )
    status: str = Field(
        description="Product status, for example publish or draft."
    )
    price: Decimal | None = Field(
        description="Current selling price, in store currency."
    )
    regular_price: Decimal | None = Field(
        description="Regular price before discounts, in store currency."
    )
    stock_status: str | None = Field(
        description="Stock status, for example instock or outofstock."
    )
    stock_quantity: int | None = Field(description="Units in stock.")
    image_url: str | None = Field(description="Primary product image URL.")


class ProductDetail(ProductSummary):
    """Complete product returned by the detail endpoint."""

    slug: str | None = Field(description="Product URL slug.")
    categories: list[Any] = Field(
        description=(
            "Product categories as stored; the schema only guarantees "
            "a JSON array."
        )
    )
    woo_created_at: datetime | None = Field(
        description="Product creation time reported by WooCommerce."
    )
    woo_modified_at: datetime | None = Field(
        description="Product modification time reported by WooCommerce."
    )
    synced_at: datetime | None = Field(
        description="When the product was last synchronized."
    )
    created_at: datetime = Field(description="Row creation time.")
    updated_at: datetime = Field(description="Row update time.")
