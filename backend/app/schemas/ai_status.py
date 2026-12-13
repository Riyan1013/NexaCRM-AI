"""Response schema for the AI service status endpoint (Phase 2).

``GET /api/v1/ai/status`` reports only operational state: whether AI is
enabled, whether a provider key is configured, the configured model names,
the cached model-availability probe, the process-local daily call budget and
the latest synchronization freshness. It never includes the API key, prompt
content, customer data or provider response text.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.ai_segments import SyncFreshnessOut

AIStatusWarning = Literal["data_may_be_incomplete"]


class AIStatusOut(BaseModel):
    """Operational status of the AI layer."""

    enabled: bool = Field(
        description="Whether AI features are enabled by configuration.",
    )
    configured: bool = Field(
        description="Whether a Gemini API key is configured.",
    )
    model: str | None = Field(
        description="Primary Gemini model configured for new calls.",
    )
    fallback_model: str | None = Field(
        description="Fallback Gemini model configured for retries.",
    )
    available: bool | None = Field(
        description=(
            "Cached result of the model availability probe; null only when "
            "no probe could be performed."
        ),
    )
    availability_checked_at: datetime | None = Field(
        description="When the cached availability result was obtained.",
    )
    calls_used_today: int = Field(
        ge=0,
        description=(
            "Provider API attempts consumed today, including retries and "
            "fallback attempts."
        ),
    )
    daily_call_budget: int = Field(
        ge=0,
        description="Configured provider API attempts allowed per UTC day.",
    )
    budget_remaining: int = Field(
        ge=0,
        description="Provider API attempts remaining today.",
    )
    customer_sync: SyncFreshnessOut = Field(
        description="Latest customer synchronization run, regardless of status.",
    )
    order_sync: SyncFreshnessOut = Field(
        description="Latest order synchronization run, regardless of status.",
    )
    warnings: list[AIStatusWarning] = Field(
        default_factory=list,
        description=(
            "Closed-set warnings derived from synchronization freshness. "
            "``data_may_be_incomplete`` appears when either latest run is "
            "running, partial, failed or abandoned."
        ),
    )


__all__ = ["AIStatusOut", "AIStatusWarning"]
