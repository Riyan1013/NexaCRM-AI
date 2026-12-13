"""Communication schemas (AI Phase 3, M2-M7).

The M3 ``GET /api/v1/ai/customers/{customer_id}/communication-options``
endpoint returns the deterministic per-purpose eligibility of one customer
together with the open drafts that already exist. M6 adds the draft-creation
request and response contracts for
``POST /api/v1/ai/communications/drafts``. M7 adds the review-queue page
type plus the human-edit and transition request bodies.

Every enumerated value comes from :mod:`app.services.ai.communication_rules`,
the single source of truth approved in M1; no second value set is defined
here.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.pagination import Page
from app.services.ai.communication_rules import (
    CATEGORY_ORDER_RELATED,
    CATEGORY_RETENTION,
    CHANNEL_EMAIL,
    COMMUNICATION_STATUSES,
    DEFAULT_CHANNEL,
    DEFAULT_TONE,
    GENERATED_BY_VALUES,
    GENERATION_SOURCES,
    ISSUE_TYPES,
    PURPOSES,
    REASON_CODES,
    TONES,
    TRANSITION_ACTIONS,
)
from app.services.ai.segmentation import CustomerType

# Enumerated response values unpacked from the M1 module, so adding or
# removing an approved value automatically updates this response contract
# and no second value set is ever defined here.
CommunicationPurpose = Literal[*PURPOSES]
CommunicationCategory = Literal[CATEGORY_ORDER_RELATED, CATEGORY_RETENTION]
CommunicationReasonCode = Literal[*REASON_CODES]
CommunicationStatus = Literal[*COMMUNICATION_STATUSES]
CommunicationIssueType = Literal[*ISSUE_TYPES]
CommunicationTone = Literal[*TONES]
CommunicationGeneratedBy = Literal[*GENERATED_BY_VALUES]
CommunicationSource = Literal[*GENERATION_SOURCES]
CommunicationDraftAction = Literal["edit", "approve", "discard", "mark_sent"]
CommunicationTransitionAction = Literal[*TRANSITION_ACTIONS]


class CommunicationOptionOut(BaseModel):
    """Eligibility of one purpose for one customer."""

    purpose: CommunicationPurpose = Field(
        description="Approved draft purpose.",
    )
    category: CommunicationCategory = Field(
        description="Approved purpose category.",
    )
    allowed: bool = Field(
        description="Whether an AI email draft may be created now.",
    )
    reason_code: CommunicationReasonCode | None = Field(
        description=(
            "Stable reason code when blocked; null when the purpose is "
            "allowed."
        ),
    )


class CommunicationOpenDraftOut(BaseModel):
    """One existing open draft of the customer."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Internal communication identifier.")
    purpose: CommunicationPurpose = Field(
        description="Purpose of the existing draft.",
    )
    status: CommunicationStatus = Field(
        description="Current communication status.",
    )


class CommunicationOptionsOut(BaseModel):
    """Full communication-options response for one customer."""

    model_config = ConfigDict(from_attributes=True)

    customer_id: UUID = Field(
        description="Internal identifier of the customer.",
    )
    customer_type: CustomerType = Field(
        description="Registered or guest profile.",
    )
    email_opt_out: bool = Field(
        description=(
            "Global email consent flag; true blocks every purpose (D14). "
            "A consent flag, never an email address."
        ),
    )
    as_of: datetime = Field(
        description="Timezone-aware calculation instant.",
    )
    purposes: list[CommunicationOptionOut] = Field(
        description=(
            "One eligibility entry per approved purpose, in M1 order."
        ),
    )
    open_drafts: list[CommunicationOpenDraftOut] = Field(
        description=(
            "Existing draft/approved email communications of the customer, "
            "newest first."
        ),
    )
    warnings: list[str] = Field(
        default_factory=list,
        description=(
            "Deterministic data warnings; empty when none apply. The "
            "warning vocabulary is fixed by the M3 endpoint contract."
        ),
    )


class CommunicationDraftCreateRequest(BaseModel):
    """D.3 request body for creating one AI email draft."""

    model_config = ConfigDict(extra="forbid")

    customer_id: UUID = Field(
        description="Internal identifier of the customer.",
    )
    purpose: CommunicationPurpose = Field(
        description="Approved draft purpose.",
    )
    channel: Literal[CHANNEL_EMAIL] = Field(
        default=DEFAULT_CHANNEL,
        description="Delivery channel; only email is supported (D.3).",
    )
    order_id: UUID | None = Field(
        default=None,
        description=(
            "Order context for order-related purposes; forbidden for "
            "win_back."
        ),
    )
    issue_type: CommunicationIssueType | None = Field(
        default=None,
        description=(
            "Required for order_issue_support; forbidden for win_back and "
            "order_follow_up."
        ),
    )
    tone: CommunicationTone = Field(
        default=DEFAULT_TONE,
        description="Requested writing tone.",
    )


class CommunicationDraftOut(BaseModel):
    """D.3 draft object returned by the creation endpoint."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Internal communication identifier.")
    customer_id: UUID = Field(
        description="Internal identifier of the customer.",
    )
    order_id: UUID | None = Field(
        description="Related order, or null for retention drafts.",
    )
    insight_id: UUID | None = Field(
        description="Provenance insight row, or null for legacy drafts.",
    )
    channel: Literal[CHANNEL_EMAIL] = Field(
        description="Delivery channel; always email.",
    )
    purpose: CommunicationPurpose = Field(
        description="Approved draft purpose.",
    )
    subject: str | None = Field(
        description="Email subject; generated drafts always carry one.",
    )
    body: str = Field(description="Email body with real values substituted.")
    status: CommunicationStatus = Field(
        description="Current communication status.",
    )
    generated_by: CommunicationGeneratedBy = Field(
        description="Whether the draft was generated by AI or a human.",
    )
    reviewed_by: UUID | None = Field(
        description="Reviewer identity, null until approval.",
    )
    reviewed_at: datetime | None = Field(
        description="Approval instant, null until approval.",
    )
    sent_at: datetime | None = Field(
        description="Recorded send instant, null until marked sent.",
    )
    created_at: datetime = Field(description="Creation instant.")
    updated_at: datetime = Field(description="Last update instant.")
    allowed_actions: list[CommunicationDraftAction] = Field(
        description="Actions allowed by the draft's current status.",
    )


class CommunicationDraftCreationOut(BaseModel):
    """D.3 response envelope for a new or existing draft."""

    draft: CommunicationDraftOut = Field(
        description="The new draft, or the existing open draft.",
    )
    source: CommunicationSource = Field(
        description="Generation source: gemini or deterministic_fallback.",
    )
    model_name: str = Field(
        description=(
            "The model actually used, or 'deterministic' for the template "
            "fallback."
        ),
    )
    existing: bool = Field(
        description=(
            "True when an open draft already existed and was returned "
            "without a Gemini call."
        ),
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="Deterministic data warnings; empty when none apply.",
    )


class CommunicationDraftUpdateRequest(BaseModel):
    """D.6 human-edit body. At least one of ``subject`` / ``body``."""

    model_config = ConfigDict(extra="forbid")

    subject: str | None = Field(
        default=None,
        description="Replacement subject; omitted to keep the stored one.",
    )
    body: str | None = Field(
        default=None,
        description="Replacement body; omitted to keep the stored one.",
    )

    @model_validator(mode="after")
    def _require_a_field(self) -> CommunicationDraftUpdateRequest:
        if self.subject is None and self.body is None:
            raise ValueError("At least one of subject or body is required.")
        return self


class CommunicationTransitionRequest(BaseModel):
    """D.7 request body for one status transition."""

    model_config = ConfigDict(extra="forbid")

    action: CommunicationTransitionAction = Field(
        description="Transition action: approve, discard or mark_sent.",
    )


CommunicationDraftPage = Page[CommunicationDraftOut]
