"""Customer insight schemas (AI Phase 3, M8).

The ``POST /api/v1/ai/customers/{customer_id}/insight`` endpoint returns an
on-demand, non-persisted customer summary with suggested next steps. Every
enumerated value comes from :mod:`app.services.ai.communication_rules`, the
single source of truth approved in M1; no second value set is defined here.

``facts_used`` is always built by the backend from the exact fact payload sent
to Gemini. Provider output never supplies it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.services.ai.communication_rules import (
    GENERATION_SOURCES,
    INSIGHT_ACTIONS,
    REASON_CODES,
)

InsightSource = Literal[*GENERATION_SOURCES]
InsightAction = Literal[*INSIGHT_ACTIONS]
InsightReasonCode = Literal[*REASON_CODES]


class CustomerInsightRequest(BaseModel):
    """Optional request body for the insight endpoint."""

    model_config = ConfigDict(extra="forbid")

    force_refresh: bool = Field(
        default=False,
        description=(
            "Bypass the short in-process cache and generate a fresh insight."
        ),
    )


class InsightObservationOut(BaseModel):
    """One observation and the fact keys that support it."""

    text: str = Field(description="Short observation text.")
    supporting_facts: list[str] = Field(
        description=(
            "Approved fact keys cited by the observation; every key also "
            "appears in ``facts_used``."
        ),
    )


class InsightRecommendedActionOut(BaseModel):
    """One suggested next step with the deterministic eligibility decision."""

    action: InsightAction = Field(description="Approved insight action.")
    rationale: str = Field(description="Short internal rationale.")
    allowed: bool = Field(
        description=(
            "Whether the action is currently permitted. Only "
            "``draft_win_back`` is eligibility-checked."
        ),
    )
    reason_code: InsightReasonCode | None = Field(
        description=(
            "Stable reason code when a checked action is blocked; null "
            "otherwise."
        ),
    )


class InsightFactUsedOut(BaseModel):
    """One verified fact used to build the insight."""

    key: str = Field(description="Approved fact key.")
    label: str = Field(description="Human-readable backend label.")
    value: str = Field(description="Canonical string value.")


class CustomerInsightOut(BaseModel):
    """Response contract for the customer insight endpoint."""

    customer_id: UUID = Field(description="Internal customer identifier.")
    as_of: datetime = Field(
        description=(
            "Generation instant of the narrative. A cached response keeps "
            "its original generation instant."
        ),
    )
    source: InsightSource = Field(
        description="Whether Gemini or the deterministic fallback wrote it.",
    )
    model_name: str = Field(
        description=(
            "Gemini model that produced the narrative, or ``deterministic`` "
            "for the fallback."
        ),
    )
    cache_hit: bool = Field(
        description="Whether this response came from the in-process cache.",
    )
    headline: str = Field(description="Short insight headline.")
    summary: str = Field(description="Bounded insight summary.")
    observations: list[InsightObservationOut] = Field(
        description="Bounded supporting observations.",
    )
    recommended_actions: list[InsightRecommendedActionOut] = Field(
        description="Bounded suggested next steps.",
    )
    facts_used: list[InsightFactUsedOut] = Field(
        description="Verified facts the backend used for the insight.",
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="Safe, closed-vocabulary warnings; empty for M8.",
    )
