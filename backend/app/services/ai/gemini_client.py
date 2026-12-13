"""Async wrapper around the Google Gemini SDK (AI Phase 2).

The wrapper is deliberately thin: it owns the provider client lifecycle,
timeouts, retries, model fallback, concurrency limiting, the process-local
daily call budget, structured-output validation, error mapping and safe
logging. It contains no prompt, redaction, persistence or business logic.

Safety properties:

* Gemini is never called unless ``settings.ai_enabled`` is true and an API
  key is configured.
* The API key is read only when the SDK client is constructed, and is never
  logged or returned.
* Raw SDK exception text is never exposed. Provider errors are mapped to the
  fixed messages in :mod:`app.services.ai.errors`; only the exception type
  and safe status/code are logged.
* Sampling parameters (``temperature``, ``top_p``, ``top_k``) are never set.
* Every provider API attempt - including retries and fallback attempts -
  consumes one unit of the daily budget.

The provider client is created lazily and stored on the FastAPI application
state by :func:`get_gemini_client`; :func:`close_gemini_client` releases it
during lifespan shutdown.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Generic, TypeVar

import httpx
from fastapi import Request
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.core.config import Settings, get_settings
from app.services.ai.errors import (
    AIBlocked,
    AIBudgetExhausted,
    AIDisabled,
    AIError,
    AIInvalidResponse,
    AIModelUnavailable,
    AINotConfigured,
    AIRateLimited,
    AIRequestRejected,
    AITimeout,
    AIUnavailable,
)

logger = logging.getLogger(__name__)

#: How long a successful or definitive model-availability result is cached.
MODEL_AVAILABILITY_CACHE_SECONDS = 600

ResponseT = TypeVar("ResponseT", bound=BaseModel)

_BLOCKED_FINISH_REASONS = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
        "IMAGE_PROHIBITED_CONTENT",
        "MODEL_ARMOR",
        "JAILBREAK",
    }
)
_IGNORED_BLOCK_REASONS = frozenset(
    {"BLOCKED_REASON_UNSPECIFIED", "NONE", "NONE_TYPE", ""}
)


@dataclass(frozen=True, slots=True)
class GeminiUsage:
    """Token counts reported by the provider, when available."""

    prompt_tokens: int | None = None
    candidates_tokens: int | None = None
    total_tokens: int | None = None
    thoughts_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class GeminiResult(Generic[ResponseT]):
    """Validated output of one successful structured generation."""

    parsed: ResponseT
    model_used: str
    usage: GeminiUsage
    latency_ms: float
    attempts: int


@dataclass(frozen=True, slots=True)
class ModelAvailability:
    """Cached result of a model availability probe."""

    model: str
    available: bool
    checked_at: datetime | None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class _GenerationOutcome(Generic[ResponseT]):
    parsed: ResponseT
    model_used: str
    usage: GeminiUsage
    attempts: int


# --------------------------------------------------------------------------- #
# Safe provider helpers
# --------------------------------------------------------------------------- #


def _safe_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _enum_value(value: Any) -> str | None:
    if value is None:
        return None
    raw = getattr(value, "value", value)
    if raw is None:
        return None
    return str(raw).upper()


def _provider_error_code(exc: BaseException) -> int | None:
    code = getattr(exc, "code", None)
    return _safe_int(code)


def _provider_error_status(exc: BaseException) -> str | None:
    status = getattr(exc, "status", None)
    return status.upper() if isinstance(status, str) else None


def _map_provider_exception(exc: BaseException) -> AIError | None:
    """Translate a provider/SDK exception without reading its raw text."""

    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
        return AITimeout()
    if isinstance(exc, httpx.TransportError):
        return AIUnavailable()

    code = _provider_error_code(exc)
    status = _provider_error_status(exc)
    if code is None and status is None:
        return None

    if code == 401 or status == "UNAUTHENTICATED":
        return AINotConfigured()
    if code == 429 or status == "RESOURCE_EXHAUSTED":
        return AIRateLimited()
    if code in (408, 504) or status == "DEADLINE_EXCEEDED":
        return AITimeout()
    if code in (403, 404) or status in {"NOT_FOUND", "PERMISSION_DENIED"}:
        return AIModelUnavailable()
    if code is not None and 500 <= code < 600:
        return AIUnavailable()
    if code is not None and 400 <= code < 500:
        # 400/422 mean the request itself was invalid; retrying cannot help.
        return AIRequestRejected()
    return AIUnavailable()


def _is_retryable_error(exc: BaseException) -> bool:
    """Only transient/provider-side failures are retried.

    The exception classes carry the policy (``retryable``); 400/401/403 and
    safety blocks are deliberately excluded from retries.
    """

    return getattr(exc, "retryable", False) is True


def _detect_block(response: Any) -> None:
    """Raise :class:`AIBlocked` for a safety/policy block."""

    feedback = getattr(response, "prompt_feedback", None)
    block_reason = (
        _enum_value(getattr(feedback, "block_reason", None))
        if feedback is not None
        else None
    )
    if block_reason and block_reason not in _IGNORED_BLOCK_REASONS:
        raise AIBlocked()

    for candidate in getattr(response, "candidates", None) or []:
        finish_reason = _enum_value(getattr(candidate, "finish_reason", None))
        if finish_reason in _BLOCKED_FINISH_REASONS:
            raise AIBlocked()


def _extract_usage(response: Any) -> GeminiUsage:
    metadata = getattr(response, "usage_metadata", None)
    if metadata is None:
        return GeminiUsage()
    return GeminiUsage(
        prompt_tokens=_safe_int(getattr(metadata, "prompt_token_count", None)),
        candidates_tokens=_safe_int(
            getattr(metadata, "candidates_token_count", None)
        ),
        total_tokens=_safe_int(getattr(metadata, "total_token_count", None)),
        thoughts_tokens=_safe_int(getattr(metadata, "thoughts_token_count", None)),
    )


def _parse_response(
    response: Any,
    response_model: type[ResponseT],
) -> ResponseT:
    """Validate the structured response, falling back to its JSON text."""

    parsed = getattr(response, "parsed", None)
    if parsed is not None:
        try:
            return response_model.model_validate(parsed)
        except ValidationError:
            raise AIInvalidResponse() from None

    text = getattr(response, "text", None)
    if not isinstance(text, str) or not text.strip():
        raise AIInvalidResponse()

    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        raise AIInvalidResponse() from None

    try:
        return response_model.model_validate(data)
    except ValidationError:
        raise AIInvalidResponse() from None


_SDK_MODULES: tuple[Any, Any] | None = None


def _load_sdk_modules() -> tuple[Any, Any]:
    """Import the provider package lazily.

    Keeping the import out of module import time lets the deterministic
    Phase 1 endpoints run even when the optional provider package is absent.
    """

    global _SDK_MODULES
    if _SDK_MODULES is None:
        import google.genai as genai
        from google.genai import types

        _SDK_MODULES = (genai, types)
    return _SDK_MODULES


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #


class GeminiClient:
    """One application-level Gemini client with per-process safeguards."""

    def __init__(
        self,
        settings: Settings,
        *,
        sdk_client: Any | None = None,
        clock: Callable[[], float] | None = None,
        now: Callable[[], datetime] | None = None,
        retry_wait: Any | None = None,
    ) -> None:
        self._settings = settings
        self._sdk_client = sdk_client
        self._clock = clock or time.monotonic
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._retry_wait = retry_wait or wait_exponential_jitter(
            initial=0.5,
            max=8.0,
        )
        self._semaphore = asyncio.Semaphore(settings.ai_max_concurrency)
        self._budget_day = self._current_day()
        self._calls_today = 0
        self._availability_cache: dict[
            str, tuple[float, ModelAvailability]
        ] = {}

    # -- budget ------------------------------------------------------------ #

    def _current_day(self):
        return self._now().date()

    def _roll_budget(self) -> None:
        day = self._current_day()
        if day != self._budget_day:
            self._budget_day = day
            self._calls_today = 0

    @property
    def calls_used_today(self) -> int:
        self._roll_budget()
        return self._calls_today

    @property
    def budget_remaining(self) -> int:
        self._roll_budget()
        return max(self._settings.ai_daily_call_budget - self._calls_today, 0)

    def _consume_budget(self) -> None:
        """Count one provider attempt, or fail closed when exhausted."""

        self._roll_budget()
        if self._calls_today >= self._settings.ai_daily_call_budget:
            raise AIBudgetExhausted()
        self._calls_today += 1

    # -- configuration ----------------------------------------------------- #

    def _ensure_enabled(self) -> None:
        if not self._settings.ai_enabled:
            raise AIDisabled()

    def _api_key(self) -> str:
        key = self._settings.gemini_api_key
        return key.get_secret_value().strip() if key is not None else ""

    def _ensure_configured(self) -> None:
        if not self._api_key():
            raise AINotConfigured()

    def _get_sdk_client(self) -> Any:
        if self._sdk_client is not None:
            return self._sdk_client

        self._ensure_configured()
        genai, types = _load_sdk_modules()
        try:
            timeout_ms = max(
                1,
                int(self._settings.gemini_timeout_seconds * 1000),
            )
            self._sdk_client = genai.Client(
                api_key=self._api_key(),
                http_options=types.HttpOptions(timeout=timeout_ms),
            )
        except Exception as exc:
            logger.warning(
                "Gemini client initialization failed (%s).",
                type(exc).__name__,
            )
            raise AINotConfigured() from None
        return self._sdk_client

    async def aclose(self) -> None:
        """Release the provider client. Idempotent and safe on failure."""

        sdk = self._sdk_client
        self._sdk_client = None
        if sdk is None:
            return

        try:
            aio = getattr(sdk, "aio", None)
            aclose = getattr(aio, "aclose", None) if aio is not None else None
            if aclose is not None:
                await aclose()
                return
            close = getattr(sdk, "close", None)
            if close is not None:
                result = close()
                if asyncio.iscoroutine(result):
                    await result
        except Exception as exc:
            logger.warning(
                "Gemini client close failed (%s).",
                type(exc).__name__,
            )

    # -- availability ------------------------------------------------------ #

    async def check_availability(
        self,
        *,
        model: str | None = None,
    ) -> ModelAvailability:
        """Probe one model with a 10-minute cache.

        The probe uses ``models.get`` rather than a generation call. Every
        probe consumes one unit of the daily budget; a budget-exhausted
        status is reported as unavailable without contacting the provider.
        """

        self._ensure_enabled()
        self._ensure_configured()
        resolved_model = model or self._settings.gemini_model

        cached = self._availability_cache.get(resolved_model)
        if (
            cached is not None
            and self._clock() - cached[0] < MODEL_AVAILABILITY_CACHE_SECONDS
        ):
            return cached[1]

        try:
            self._consume_budget()
        except AIBudgetExhausted:
            return ModelAvailability(
                model=resolved_model,
                available=False,
                checked_at=self._now(),
                error_code="ai_budget_exhausted",
            )

        sdk = self._get_sdk_client()
        try:
            async with self._semaphore:
                async with asyncio.timeout(
                    self._settings.gemini_timeout_seconds
                ):
                    await sdk.aio.models.get(model=resolved_model)
        except (TimeoutError, asyncio.TimeoutError):
            return ModelAvailability(
                model=resolved_model,
                available=False,
                checked_at=self._now(),
                error_code="ai_timeout",
            )
        except Exception as exc:
            code = _provider_error_code(exc)
            status = _provider_error_status(exc)
            if code == 401 or status == "UNAUTHENTICATED":
                raise AINotConfigured() from None
            if code in (403, 404) or status in {
                "NOT_FOUND",
                "PERMISSION_DENIED",
            }:
                result = ModelAvailability(
                    model=resolved_model,
                    available=False,
                    checked_at=self._now(),
                    error_code="ai_model_unavailable",
                )
                self._availability_cache[resolved_model] = (
                    self._clock(),
                    result,
                )
                return result
            if code == 429 or status == "RESOURCE_EXHAUSTED":
                return ModelAvailability(
                    model=resolved_model,
                    available=False,
                    checked_at=self._now(),
                    error_code="ai_rate_limited",
                )
            if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                return ModelAvailability(
                    model=resolved_model,
                    available=False,
                    checked_at=self._now(),
                    error_code="ai_timeout",
                )
            if isinstance(exc, httpx.TransportError):
                return ModelAvailability(
                    model=resolved_model,
                    available=False,
                    checked_at=self._now(),
                    error_code="ai_unavailable",
                )
            logger.warning(
                "Gemini availability check failed (%s).",
                type(exc).__name__,
            )
            return ModelAvailability(
                model=resolved_model,
                available=False,
                checked_at=self._now(),
                error_code="ai_unavailable",
            )

        result = ModelAvailability(
            model=resolved_model,
            available=True,
            checked_at=self._now(),
            error_code=None,
        )
        self._availability_cache[resolved_model] = (self._clock(), result)
        return result

    # -- generation -------------------------------------------------------- #

    def _build_config(
        self,
        *,
        response_model: type[ResponseT],
        system_instruction: str | None,
        timeout_seconds: float,
    ) -> Any:
        _, types = _load_sdk_modules()
        timeout_ms = max(1, int(timeout_seconds * 1000))
        kwargs: dict[str, Any] = {
            "response_mime_type": "application/json",
            "response_schema": response_model,
            "max_output_tokens": self._settings.gemini_max_output_tokens,
            "http_options": types.HttpOptions(timeout=timeout_ms),
        }
        if system_instruction:
            kwargs["system_instruction"] = system_instruction
        # D12: temperature, top_p and top_k are deliberately never set.
        return types.GenerateContentConfig(**kwargs)

    async def _call_provider(
        self,
        *,
        model: str,
        contents: str,
        response_model: type[ResponseT],
        system_instruction: str | None,
        timeout_seconds: float,
    ) -> tuple[ResponseT, GeminiUsage]:
        sdk = self._get_sdk_client()
        config = self._build_config(
            response_model=response_model,
            system_instruction=system_instruction,
            timeout_seconds=timeout_seconds,
        )

        try:
            async with self._semaphore:
                async with asyncio.timeout(timeout_seconds):
                    response = await sdk.aio.models.generate_content(
                        model=model,
                        contents=contents,
                        config=config,
                    )
        except (TimeoutError, asyncio.TimeoutError):
            raise AITimeout() from None
        except Exception as exc:
            mapped = _map_provider_exception(exc)
            if mapped is not None:
                raise mapped from None
            raise AIUnavailable() from None

        _detect_block(response)
        parsed = _parse_response(response, response_model)
        return parsed, _extract_usage(response)

    async def _generate_for_model(
        self,
        *,
        model: str,
        contents: str,
        response_model: type[ResponseT],
        system_instruction: str | None,
        timeout_seconds: float,
        attempt_counter: list[int],
    ) -> tuple[ResponseT, GeminiUsage]:
        retrying = AsyncRetrying(
            stop=stop_after_attempt(self._settings.gemini_max_retries + 1),
            wait=self._retry_wait,
            retry=retry_if_exception(_is_retryable_error),
            reraise=True,
        )

        async for attempt in retrying:
            with attempt:
                attempt_counter[0] += 1
                self._consume_budget()
                return await self._call_provider(
                    model=model,
                    contents=contents,
                    response_model=response_model,
                    system_instruction=system_instruction,
                    timeout_seconds=timeout_seconds,
                )

        # Unreachable: AsyncRetrying either returns or re-raises.
        raise AIUnavailable()

    async def _generate_with_fallback(
        self,
        *,
        contents: str,
        response_model: type[ResponseT],
        system_instruction: str | None,
        timeout_seconds: float,
    ) -> _GenerationOutcome[ResponseT]:
        models = [self._settings.gemini_model]
        fallback = self._settings.gemini_fallback_model
        if fallback and fallback != self._settings.gemini_model:
            models.append(fallback)

        attempt_counter = [0]
        last_model_error: AIModelUnavailable | None = None

        for index, model in enumerate(models):
            try:
                parsed, usage = await self._generate_for_model(
                    model=model,
                    contents=contents,
                    response_model=response_model,
                    system_instruction=system_instruction,
                    timeout_seconds=timeout_seconds,
                    attempt_counter=attempt_counter,
                )
            except AIModelUnavailable as exc:
                last_model_error = exc
                if index == len(models) - 1:
                    raise
                logger.warning(
                    "Gemini model unavailable; trying fallback (model=%s).",
                    model,
                )
                continue

            return _GenerationOutcome(
                parsed=parsed,
                model_used=model,
                usage=usage,
                attempts=attempt_counter[0],
            )

        raise last_model_error or AIModelUnavailable()

    async def generate_structured(
        self,
        *,
        purpose: str,
        contents: str,
        response_model: type[ResponseT],
        system_instruction: str | None = None,
        prompt_version: str | None = None,
        timeout_seconds: float | None = None,
        deadline_seconds: float | None = None,
    ) -> GeminiResult[ResponseT]:
        """Generate and validate one structured response.

        ``timeout_seconds`` bounds each provider attempt; ``deadline_seconds``
        bounds the whole operation including retries and fallback.
        """

        self._ensure_enabled()
        self._ensure_configured()
        per_call_timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self._settings.gemini_timeout_seconds
        )

        started = self._clock()
        try:
            if deadline_seconds is not None:
                async with asyncio.timeout(deadline_seconds):
                    outcome = await self._generate_with_fallback(
                        contents=contents,
                        response_model=response_model,
                        system_instruction=system_instruction,
                        timeout_seconds=per_call_timeout,
                    )
            else:
                outcome = await self._generate_with_fallback(
                    contents=contents,
                    response_model=response_model,
                    system_instruction=system_instruction,
                    timeout_seconds=per_call_timeout,
                )
        except (TimeoutError, asyncio.TimeoutError):
            logger.warning(
                "Gemini generation timed out (purpose=%s).",
                purpose,
            )
            raise AITimeout() from None
        except AIError as exc:
            logger.warning(
                "Gemini generation failed "
                "(purpose=%s, error_code=%s, error_type=%s).",
                purpose,
                exc.error_code,
                type(exc).__name__,
            )
            raise

        latency_ms = max(0.0, (self._clock() - started) * 1000.0)
        result = GeminiResult(
            parsed=outcome.parsed,
            model_used=outcome.model_used,
            usage=outcome.usage,
            latency_ms=latency_ms,
            attempts=outcome.attempts,
        )
        logger.info(
            "Gemini generation completed "
            "(purpose=%s, model=%s, prompt_version=%s, attempts=%d, "
            "latency_ms=%.1f, prompt_tokens=%s, candidates_tokens=%s, "
            "total_tokens=%s, thoughts_tokens=%s).",
            purpose,
            result.model_used,
            prompt_version,
            result.attempts,
            result.latency_ms,
            result.usage.prompt_tokens,
            result.usage.candidates_tokens,
            result.usage.total_tokens,
            result.usage.thoughts_tokens,
        )
        return result


# --------------------------------------------------------------------------- #
# FastAPI application-level client
# --------------------------------------------------------------------------- #


async def get_gemini_client(request: Request) -> GeminiClient:
    """Return the single lazily created application-level client.

    Tests override this dependency with a fake client. The client is stored
    on ``app.state`` and closed by :func:`close_gemini_client` during the
    application's lifespan shutdown.
    """

    existing = getattr(request.app.state, "gemini_client", None)
    if existing is not None:
        return existing

    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        settings = get_settings()

    guard = getattr(request.app.state, "gemini_client_guard", None)
    if guard is None:
        guard = threading.Lock()
        request.app.state.gemini_client_guard = guard

    # Creation is synchronous, so a thread lock is sufficient and safe even
    # when consecutive TestClient requests use different event loops.
    with guard:
        existing = getattr(request.app.state, "gemini_client", None)
        if existing is None:
            existing = GeminiClient(settings)
            request.app.state.gemini_client = existing
        return existing


async def close_gemini_client(app: Any) -> None:
    """Close and clear the application-level client, if one was created."""

    client = getattr(app.state, "gemini_client", None)
    app.state.gemini_client = None
    if client is not None:
        await client.aclose()


__all__ = [
    "GeminiClient",
    "GeminiResult",
    "GeminiUsage",
    "MODEL_AVAILABILITY_CACHE_SECONDS",
    "ModelAvailability",
    "close_gemini_client",
    "get_gemini_client",
]
