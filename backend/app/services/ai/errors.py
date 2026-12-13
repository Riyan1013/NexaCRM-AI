"""Safe, provider-independent exception hierarchy for the AI layer.

Every exception carries a fixed human-readable message, an HTTP status code
and a stable ``error_code``. The API layer serialises only these values; raw
SDK messages, response bodies and prompts are never exposed.

The Gemini client raises these classes instead of leaking
``google.genai`` exceptions. Keeping the hierarchy independent of the SDK
also lets the deterministic Phase 1 endpoints run without importing the
provider package at all.
"""

from __future__ import annotations

from typing import ClassVar


class AIError(Exception):
    """Base class for every AI-layer failure.

    ``message`` is always the class-defined safe text. Provider exception
    text and raw API error details are never accepted as client-facing
    messages.
    """

    status_code: ClassVar[int] = 503
    error_code: ClassVar[str] = "ai_error"
    default_message: ClassVar[str] = "The AI service is unavailable."
    #: Whether the wrapper may retry the provider call after this failure.
    retryable: ClassVar[bool] = False

    def __init__(self, message: str | None = None) -> None:
        """Initialise with the class-defined safe message.

        ``message`` is accepted for backwards compatibility but deliberately
        ignored: provider text and raw API error details must never become
        client-facing messages.
        """
        self.message = self.default_message
        super().__init__(self.message)


class AIDisabled(AIError):
    """AI features are switched off by configuration."""

    status_code = 503
    error_code = "AI_DISABLED"
    default_message = "AI features are disabled."


class AINotConfigured(AIError):
    """AI is enabled but the provider credentials are missing or invalid."""

    status_code = 503
    error_code = "ai_not_configured"
    default_message = "The AI service is not configured."


class AIReviewerNotConfigured(AIError):
    """A review action was requested without a configured reviewer identity."""

    status_code = 503
    error_code = "ai_reviewer_not_configured"
    default_message = "A reviewer identity is not configured."


class AIBudgetExhausted(AIError):
    """The process-local daily provider-call budget is exhausted."""

    status_code = 429
    error_code = "ai_budget_exhausted"
    default_message = "The daily AI call budget is exhausted."


class AIRateLimited(AIError):
    """The provider is rate limiting the application."""

    status_code = 503
    error_code = "ai_rate_limited"
    default_message = "The AI provider is rate limiting requests."
    retry_after_seconds: ClassVar[int] = 60
    retryable = True


class AITimeout(AIError):
    """The provider did not answer within the configured deadline."""

    status_code = 504
    error_code = "ai_timeout"
    default_message = "The AI provider did not respond in time."
    retryable = True


class AIUnavailable(AIError):
    """The provider is temporarily unavailable or rejected the request."""

    status_code = 503
    error_code = "ai_unavailable"
    default_message = "The AI provider is unavailable."
    retryable = True


class AIRequestRejected(AIError):
    """The provider rejected the request itself (HTTP 400/422).

    Retrying an invalid request cannot succeed, so this failure is never
    retried and never consumes the model-fallback path.
    """

    status_code = 502
    error_code = "ai_request_rejected"
    default_message = "The AI provider rejected the request."


class AIModelUnavailable(AIError):
    """The selected model is missing, deprecated or not permitted."""

    status_code = 503
    error_code = "ai_model_unavailable"
    default_message = "The configured AI model is unavailable."


class AIBlocked(AIError):
    """The provider blocked the prompt or the generated response."""

    status_code = 502
    error_code = "ai_blocked"
    default_message = "The AI provider blocked the request."


class AIInvalidResponse(AIError):
    """The provider returned output that failed schema validation."""

    status_code = 502
    error_code = "ai_invalid_response"
    default_message = "The AI provider returned an invalid response."


__all__ = [
    "AIBlocked",
    "AIBudgetExhausted",
    "AIDisabled",
    "AIError",
    "AIInvalidResponse",
    "AIModelUnavailable",
    "AINotConfigured",
    "AIRateLimited",
    "AIRequestRejected",
    "AIReviewerNotConfigured",
    "AITimeout",
    "AIUnavailable",
]
