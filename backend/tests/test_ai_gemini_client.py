"""Gemini client tests (AI Phase 2).

Every test injects a fake SDK object; no network call is made and no real
Gemini package client is constructed. The fake mimics the installed
``google-genai`` surface used by the wrapper: ``sdk.aio.models.get``,
``sdk.aio.models.generate_content`` and ``sdk.aio.aclose``.

The tests cover the Phase 2 acceptance list: timeout, rate limiting, 5xx,
invalid JSON, safety block, model fallback, bounded retries, the daily
budget (including retries and fallback attempts), structured-output
validation, sampling-parameter omission, key/secret hygiene and cleanup.
"""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

from pydantic import BaseModel
from tenacity import wait_none

from app.core.config import Settings
from app.services.ai.errors import (
    AIBlocked,
    AIBudgetExhausted,
    AIDisabled,
    AIInvalidResponse,
    AIModelUnavailable,
    AINotConfigured,
    AIRequestRejected,
    AITimeout,
    AIUnavailable,
)
from app.services.ai.gemini_client import GeminiClient


class Answer(BaseModel):
    message: str


class FakeAPIError(Exception):
    """Minimal stand-in for ``google.genai.errors.APIError``."""

    def __init__(
        self,
        code: int,
        *,
        status: str | None = None,
        message: str = "raw provider response must never leak",
    ) -> None:
        self.code = code
        self.status = status
        self.message = message
        self.details = {"message": message}
        super().__init__(f"{code} {status}. {self.details}")


def make_response(
    *,
    parsed: Any = None,
    text: str | None = None,
    candidates: list[Any] | None = None,
    block_reason: Any = None,
    usage: Any = None,
) -> SimpleNamespace:
    prompt_feedback = (
        SimpleNamespace(block_reason=block_reason)
        if block_reason is not None
        else None
    )
    return SimpleNamespace(
        parsed=parsed,
        text=text,
        candidates=(
            candidates
            if candidates is not None
            else [SimpleNamespace(finish_reason="STOP")]
        ),
        prompt_feedback=prompt_feedback,
        usage_metadata=usage,
    )


class FakeModels:
    def __init__(self) -> None:
        self.generate_calls: list[SimpleNamespace] = []
        self.get_calls: list[str] = []
        self.generate_handler: Any = None
        self.get_handler: Any = None

    async def generate_content(
        self,
        *,
        model: str,
        contents: str,
        config: Any,
    ) -> Any:
        self.generate_calls.append(
            SimpleNamespace(model=model, contents=contents, config=config)
        )
        if self.generate_handler is None:
            return make_response(parsed={"message": "ok"})
        result = self.generate_handler(model, len(self.generate_calls))
        if asyncio.iscoroutine(result):
            result = await result
        if isinstance(result, BaseException):
            raise result
        return result

    async def get(self, *, model: str, config: Any = None) -> Any:
        self.get_calls.append(model)
        if self.get_handler is None:
            return SimpleNamespace(name=model)
        result = self.get_handler(model, len(self.get_calls))
        if asyncio.iscoroutine(result):
            result = await result
        if isinstance(result, BaseException):
            raise result
        return result


class FakeAio:
    def __init__(self, models: FakeModels) -> None:
        self.models = models
        self.close_count = 0

    async def aclose(self) -> None:
        self.close_count += 1


class FakeSdk:
    def __init__(self) -> None:
        self.models = FakeModels()
        self.aio = FakeAio(self.models)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "ai_enabled": True,
        "gemini_api_key": "unit-test-gemini-key",
        "gemini_model": "test-primary",
        "gemini_fallback_model": "test-fallback",
        "gemini_timeout_seconds": 1.0,
        "gemini_max_retries": 0,
        "gemini_max_output_tokens": 2048,
        "ai_max_concurrency": 2,
        "ai_daily_call_budget": 100,
    }
    values.update(overrides)
    return Settings(**values)


class GeminiClientTests(unittest.IsolatedAsyncioTestCase):
    def make_client(
        self,
        *,
        settings: Settings | None = None,
        sdk: FakeSdk | None = None,
        clock: Any = None,
        now: Any = None,
    ) -> tuple[GeminiClient, FakeSdk]:
        sdk = sdk or FakeSdk()
        client = GeminiClient(
            settings or make_settings(),
            sdk_client=sdk,
            clock=clock,
            now=now,
            retry_wait=wait_none(),
        )
        self.addAsyncCleanup(client.aclose)
        return client, sdk

    async def test_generate_structured_validates_and_omits_sampling(self) -> None:
        client, sdk = self.make_client()
        sdk.models.generate_handler = lambda model, attempt: make_response(
            parsed={"message": "validated"},
            usage=SimpleNamespace(
                prompt_token_count=10,
                candidates_token_count=5,
                total_token_count=15,
                thoughts_token_count=2,
            ),
        )

        result = await client.generate_structured(
            purpose="test",
            contents="facts",
            response_model=Answer,
            system_instruction="Use only the supplied facts.",
            prompt_version="test_v1",
        )

        self.assertEqual(result.parsed, Answer(message="validated"))
        self.assertEqual(result.model_used, "test-primary")
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.usage.prompt_tokens, 10)
        self.assertEqual(result.usage.candidates_tokens, 5)
        self.assertEqual(result.usage.total_tokens, 15)
        self.assertEqual(result.usage.thoughts_tokens, 2)

        call = sdk.models.generate_calls[0]
        self.assertEqual(call.contents, "facts")
        self.assertEqual(call.config.response_mime_type, "application/json")
        self.assertIs(call.config.response_schema, Answer)
        self.assertEqual(call.config.max_output_tokens, 2048)
        self.assertEqual(
            call.config.system_instruction,
            "Use only the supplied facts.",
        )
        # D12: sampling parameters are never sent.
        self.assertIsNone(call.config.temperature)
        self.assertIsNone(call.config.top_p)
        self.assertIsNone(call.config.top_k)

    async def test_json_text_is_used_when_parsed_is_absent(self) -> None:
        client, sdk = self.make_client()
        sdk.models.generate_handler = lambda model, attempt: make_response(
            parsed=None,
            text='{"message": "from-text"}',
        )

        result = await client.generate_structured(
            purpose="test",
            contents="facts",
            response_model=Answer,
        )

        self.assertEqual(result.parsed, Answer(message="from-text"))
        self.assertEqual(len(sdk.models.generate_calls), 1)

    async def test_invalid_json_raises_safe_error_without_retry(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(gemini_max_retries=3)
        )
        sdk.models.generate_handler = lambda model, attempt: make_response(
            parsed=None,
            text="not-json",
        )

        with self.assertRaises(AIInvalidResponse) as raised:
            await client.generate_structured(
                purpose="test",
                contents="facts",
                response_model=Answer,
            )

        self.assertNotIn("not-json", str(raised.exception))
        self.assertEqual(len(sdk.models.generate_calls), 1)

    async def test_safety_block_is_not_retried(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(gemini_max_retries=3)
        )
        sdk.models.generate_handler = lambda model, attempt: make_response(
            candidates=[],
            block_reason="SAFETY",
        )

        with self.assertRaises(AIBlocked):
            await client.generate_structured(
                purpose="test",
                contents="facts",
                response_model=Answer,
            )

        self.assertEqual(len(sdk.models.generate_calls), 1)

    async def test_safety_finish_reason_is_not_retried(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(gemini_max_retries=3)
        )
        sdk.models.generate_handler = lambda model, attempt: make_response(
            candidates=[SimpleNamespace(finish_reason="SAFETY")],
        )

        with self.assertRaises(AIBlocked):
            await client.generate_structured(
                purpose="test",
                contents="facts",
                response_model=Answer,
            )

        self.assertEqual(len(sdk.models.generate_calls), 1)

    async def test_timeout_is_retried_and_mapped(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(
                gemini_timeout_seconds=0.01,
                gemini_max_retries=1,
            )
        )

        async def slow(model: str, attempt: int) -> Any:
            await asyncio.sleep(0.05)
            return make_response(parsed={"message": "late"})

        sdk.models.generate_handler = slow

        with self.assertRaises(AITimeout):
            await client.generate_structured(
                purpose="test",
                contents="facts",
                response_model=Answer,
            )

        self.assertEqual(len(sdk.models.generate_calls), 2)

    async def test_rate_limit_is_retried_then_succeeds(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(gemini_max_retries=1)
        )

        def handler(model: str, attempt: int) -> Any:
            if attempt == 1:
                return FakeAPIError(429, status="RESOURCE_EXHAUSTED")
            return make_response(parsed={"message": "after-retry"})

        sdk.models.generate_handler = handler

        result = await client.generate_structured(
            purpose="test",
            contents="facts",
            response_model=Answer,
        )

        self.assertEqual(result.parsed, Answer(message="after-retry"))
        self.assertEqual(result.attempts, 2)
        self.assertEqual(len(sdk.models.generate_calls), 2)

    async def test_400_is_not_retried_or_fallen_back(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(gemini_max_retries=3)
        )
        sdk.models.generate_handler = lambda model, attempt: FakeAPIError(
            400,
            status="INVALID_ARGUMENT",
            message="raw-bad-request-text",
        )

        with self.assertRaises(AIRequestRejected) as raised:
            await client.generate_structured(
                purpose="test",
                contents="facts",
                response_model=Answer,
            )

        self.assertNotIn("raw-bad-request-text", str(raised.exception))
        self.assertEqual(len(sdk.models.generate_calls), 1)

    async def test_5xx_is_retried_then_mapped_without_raw_text(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(gemini_max_retries=1)
        )
        sdk.models.generate_handler = lambda model, attempt: FakeAPIError(
            500,
            status="INTERNAL",
            message="raw-secret-provider-text",
        )

        with self.assertLogs(
            "app.services.ai.gemini_client",
            level="WARNING",
        ) as captured:
            with self.assertRaises(AIUnavailable) as raised:
                await client.generate_structured(
                    purpose="test",
                    contents="facts",
                    response_model=Answer,
                )

        self.assertNotIn("raw-secret-provider-text", str(raised.exception))
        self.assertNotIn(
            "raw-secret-provider-text",
            "\n".join(captured.output),
        )
        self.assertEqual(len(sdk.models.generate_calls), 2)

    async def test_model_not_found_uses_fallback_once(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(gemini_max_retries=3)
        )

        def handler(model: str, attempt: int) -> Any:
            if model == "test-primary":
                return FakeAPIError(404, status="NOT_FOUND")
            return make_response(parsed={"message": "from-fallback"})

        sdk.models.generate_handler = handler

        result = await client.generate_structured(
            purpose="test",
            contents="facts",
            response_model=Answer,
        )

        self.assertEqual(result.parsed, Answer(message="from-fallback"))
        self.assertEqual(result.model_used, "test-fallback")
        self.assertEqual(result.attempts, 2)
        self.assertEqual(
            [call.model for call in sdk.models.generate_calls],
            ["test-primary", "test-fallback"],
        )

    async def test_fallback_also_missing_raises_model_unavailable(self) -> None:
        client, sdk = self.make_client()
        sdk.models.generate_handler = lambda model, attempt: FakeAPIError(
            404,
            status="NOT_FOUND",
        )

        with self.assertRaises(AIModelUnavailable):
            await client.generate_structured(
                purpose="test",
                contents="facts",
                response_model=Answer,
            )

        self.assertEqual(len(sdk.models.generate_calls), 2)

    async def test_budget_counts_retries_and_fallback_attempts(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(
                ai_daily_call_budget=1,
                gemini_max_retries=2,
            )
        )
        sdk.models.generate_handler = lambda model, attempt: FakeAPIError(
            404,
            status="NOT_FOUND",
        )

        with self.assertRaises(AIBudgetExhausted):
            await client.generate_structured(
                purpose="test",
                contents="facts",
                response_model=Answer,
            )

        # The primary model consumed the only budget unit; the fallback was
        # never sent to the provider.
        self.assertEqual(len(sdk.models.generate_calls), 1)
        self.assertEqual(client.calls_used_today, 1)
        self.assertEqual(client.budget_remaining, 0)

    async def test_budget_counts_retry_attempts(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(
                ai_daily_call_budget=2,
                gemini_max_retries=3,
            )
        )
        sdk.models.generate_handler = lambda model, attempt: FakeAPIError(
            500,
            status="INTERNAL",
        )

        with self.assertRaises(AIBudgetExhausted):
            await client.generate_structured(
                purpose="test",
                contents="facts",
                response_model=Answer,
            )

        # Two budget units allowed two provider attempts; the third retry
        # was refused before reaching the provider.
        self.assertEqual(len(sdk.models.generate_calls), 2)
        self.assertEqual(client.calls_used_today, 2)
        self.assertEqual(client.budget_remaining, 0)

    async def test_budget_resets_on_a_new_utc_day(self) -> None:
        current = [datetime(2026, 1, 1, 23, 0, tzinfo=timezone.utc)]

        def now() -> datetime:
            return current[0]

        client, sdk = self.make_client(
            settings=make_settings(ai_daily_call_budget=1),
            now=now,
        )
        sdk.models.generate_handler = lambda model, attempt: make_response(
            parsed={"message": "ok"},
        )

        await client.generate_structured(
            purpose="test",
            contents="facts",
            response_model=Answer,
        )
        self.assertEqual(client.budget_remaining, 0)

        current[0] += timedelta(days=1)
        self.assertEqual(client.budget_remaining, 1)

        await client.generate_structured(
            purpose="test",
            contents="facts",
            response_model=Answer,
        )
        self.assertEqual(client.budget_remaining, 0)

    async def test_disabled_ai_never_contacts_provider(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(ai_enabled=False)
        )

        with self.assertRaises(AIDisabled):
            await client.generate_structured(
                purpose="test",
                contents="facts",
                response_model=Answer,
            )

        self.assertEqual(len(sdk.models.generate_calls), 0)

    async def test_missing_key_never_contacts_provider(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(gemini_api_key=None)
        )

        with self.assertRaises(AINotConfigured):
            await client.generate_structured(
                purpose="test",
                contents="facts",
                response_model=Answer,
            )

        self.assertEqual(len(sdk.models.generate_calls), 0)

    async def test_availability_is_cached_for_ten_minutes(self) -> None:
        monotonic = [1000.0]
        client, sdk = self.make_client(clock=lambda: monotonic[0])

        first = await client.check_availability()
        second = await client.check_availability()

        self.assertTrue(first.available)
        self.assertEqual(first, second)
        self.assertEqual(sdk.models.get_calls, ["test-primary"])
        self.assertEqual(client.calls_used_today, 1)

        monotonic[0] += 601
        third = await client.check_availability()

        self.assertTrue(third.available)
        self.assertEqual(sdk.models.get_calls, ["test-primary", "test-primary"])
        self.assertEqual(client.calls_used_today, 2)

    async def test_availability_model_missing_is_cached(self) -> None:
        client, sdk = self.make_client(clock=lambda: 1000.0)
        sdk.models.get_handler = lambda model, attempt: FakeAPIError(
            404,
            status="NOT_FOUND",
        )

        first = await client.check_availability()
        second = await client.check_availability()

        self.assertFalse(first.available)
        self.assertEqual(first.error_code, "ai_model_unavailable")
        self.assertEqual(first, second)
        self.assertEqual(len(sdk.models.get_calls), 1)

    async def test_availability_reports_budget_exhaustion_without_call(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(ai_daily_call_budget=0)
        )

        availability = await client.check_availability()

        self.assertFalse(availability.available)
        self.assertEqual(availability.error_code, "ai_budget_exhausted")
        self.assertEqual(sdk.models.get_calls, [])
        self.assertEqual(client.calls_used_today, 0)

    async def test_availability_counts_toward_budget(self) -> None:
        client, _sdk = self.make_client()

        await client.check_availability()

        self.assertEqual(client.calls_used_today, 1)
        self.assertEqual(client.budget_remaining, 99)

    async def test_aclose_is_idempotent(self) -> None:
        client, sdk = self.make_client()

        await client.aclose()
        await client.aclose()

        self.assertEqual(sdk.aio.close_count, 1)

    async def test_deadline_maps_to_timeout(self) -> None:
        client, sdk = self.make_client(
            settings=make_settings(gemini_timeout_seconds=1.0)
        )

        async def slow(model: str, attempt: int) -> Any:
            await asyncio.sleep(0.05)
            return make_response(parsed={"message": "late"})

        sdk.models.generate_handler = slow

        with self.assertRaises(AITimeout):
            await client.generate_structured(
                purpose="test",
                contents="facts",
                response_model=Answer,
                deadline_seconds=0.01,
            )


if __name__ == "__main__":
    unittest.main()
