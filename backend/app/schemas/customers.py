"""Response schemas for the Customer API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CustomerSummary(BaseModel):
    """Customer fields returned in listings."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Internal customer identifier.")
    woo_customer_id: int | None = Field(
        description="WooCommerce customer identifier; null for guest profiles."
    )
    customer_type: Literal["registered", "guest"] = Field(
        description="Whether the profile is a registered or a guest customer."
    )
    email: str | None = Field(description="Primary email address.")
    first_name: str | None = Field(description="Customer first name.")
    last_name: str | None = Field(description="Customer last name.")
    company: str | None = Field(description="Company name.")
    country: str | None = Field(description="Country.")
    state: str | None = Field(description="State or region.")
    city: str | None = Field(description="City.")
    is_paying_customer: bool = Field(
        description="Whether WooCommerce marks the customer as paying."
    )
    email_opt_out: bool = Field(
        description="Whether the customer opted out of email communication."
    )
    tags: list[str] = Field(description="NexaCRM-owned customer tags.")
    woo_created_at: datetime | None = Field(
        description="Profile creation time reported by WooCommerce."
    )


class CustomerDetail(CustomerSummary):
    """Complete customer profile returned by the detail endpoint."""

    phone: str | None = Field(description="Phone number.")
    postcode: str | None = Field(description="Postal code.")
    billing_address: dict[str, Any] | None = Field(
        description="Billing address snapshot."
    )
    shipping_address: dict[str, Any] | None = Field(
        description="Shipping address snapshot."
    )
    notes: str | None = Field(description="NexaCRM-owned internal notes.")
    linked_customer_id: UUID | None = Field(
        description="Confirmed registered customer for a linked guest profile."
    )
    link_decision: Literal["confirmed", "rejected"] | None = Field(
        description="Human review decision for a guest-to-registered link."
    )
    link_reviewed_at: datetime | None = Field(
        description="When the link decision was reviewed."
    )
    woo_modified_at: datetime | None = Field(
        description="Profile modification time reported by WooCommerce."
    )
    synced_at: datetime | None = Field(
        description="When the profile was last synchronized."
    )
    created_at: datetime = Field(description="Row creation time.")
    updated_at: datetime = Field(description="Row update time.")
