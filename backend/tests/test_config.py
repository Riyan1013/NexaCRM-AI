"""Configuration tests for NexaCRM AI."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch
from uuid import UUID

from pydantic import ValidationError

from app.core.config import (
    DEFAULT_GEMINI_FALLBACK_MODEL,
    DEFAULT_GEMINI_MODEL,
    Settings,
)


class SettingsTests(unittest.TestCase):
    def test_development_defaults(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            settings = Settings(_env_file=None)

        self.assertEqual(settings.app_name, "NexaCRM AI")
        self.assertEqual(settings.app_env, "development")
        self.assertTrue(settings.debug)
        self.assertEqual(settings.api_v1_prefix, "/api/v1")
        self.assertEqual(settings.cors_origins, ["http://localhost:3000"])
        self.assertTrue(settings.database_url.startswith("postgresql+psycopg://"))

    def test_environment_overrides(self) -> None:
        environment = {
            "APP_NAME": "NexaCRM Test",
            "APP_ENV": "testing",
            "DEBUG": "false",
            "API_V1_PREFIX": "/api/v2/",
        }
        with patch.dict(os.environ, environment, clear=True):
            settings = Settings(_env_file=None)

        self.assertEqual(settings.app_name, "NexaCRM Test")
        self.assertEqual(settings.app_env, "testing")
        self.assertFalse(settings.debug)
        self.assertEqual(settings.api_v1_prefix, "/api/v2")

    def test_cors_origins_accept_comma_separated_values(self) -> None:
        environment = {
            "CORS_ORIGINS": "http://localhost:3000, https://crm.example.test"
        }
        with patch.dict(os.environ, environment, clear=True):
            settings = Settings(_env_file=None)

        self.assertEqual(
            settings.cors_origins,
            ["http://localhost:3000", "https://crm.example.test"],
        )

    def test_cors_origins_accept_json_array(self) -> None:
        environment = {
            "CORS_ORIGINS": '["http://localhost:3000", "https://crm.example.test"]'
        }
        with patch.dict(os.environ, environment, clear=True):
            settings = Settings(_env_file=None)

        self.assertEqual(
            settings.cors_origins,
            ["http://localhost:3000", "https://crm.example.test"],
        )

    def test_invalid_api_prefix_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, api_v1_prefix="api/v1")

    def test_blank_optional_values_become_none(self) -> None:
        environment = {
            "GEMINI_API_KEY": "",
            "WOOCOMMERCE_STORE_URL": "   ",
            "WOOCOMMERCE_CONSUMER_KEY": "",
            "WOOCOMMERCE_CONSUMER_SECRET": "",
        }
        with patch.dict(os.environ, environment, clear=True):
            settings = Settings(_env_file=None)

        self.assertIsNone(settings.gemini_api_key)
        self.assertIsNone(settings.woocommerce_store_url)
        self.assertIsNone(settings.woocommerce_consumer_key)
        self.assertIsNone(settings.woocommerce_consumer_secret)

    def test_ai_defaults(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            settings = Settings(_env_file=None)

        self.assertFalse(settings.ai_enabled)
        self.assertEqual(settings.gemini_model, DEFAULT_GEMINI_MODEL)
        self.assertEqual(
            settings.gemini_fallback_model,
            DEFAULT_GEMINI_FALLBACK_MODEL,
        )
        self.assertEqual(settings.gemini_timeout_seconds, 20.0)
        self.assertEqual(settings.gemini_max_retries, 2)
        self.assertEqual(settings.gemini_max_output_tokens, 2048)
        self.assertEqual(settings.ai_max_concurrency, 2)
        self.assertEqual(settings.ai_daily_call_budget, 100)
        self.assertIsNone(settings.ai_reviewer_id)
        self.assertIsNone(settings.ai_primary_currency)

    def test_ai_environment_overrides(self) -> None:
        reviewer_id = UUID("11111111-1111-4111-8111-111111111111")
        environment = {
            "AI_ENABLED": "true",
            "GEMINI_MODEL": "gemini-test-primary",
            "GEMINI_FALLBACK_MODEL": "gemini-test-fallback",
            "GEMINI_TIMEOUT_SECONDS": "7.5",
            "GEMINI_MAX_RETRIES": "4",
            "GEMINI_MAX_OUTPUT_TOKENS": "512",
            "AI_MAX_CONCURRENCY": "3",
            "AI_DAILY_CALL_BUDGET": "25",
            "AI_REVIEWER_ID": str(reviewer_id),
            "AI_PRIMARY_CURRENCY": "INR",
        }
        with patch.dict(os.environ, environment, clear=True):
            settings = Settings(_env_file=None)

        self.assertTrue(settings.ai_enabled)
        self.assertEqual(settings.gemini_model, "gemini-test-primary")
        self.assertEqual(
            settings.gemini_fallback_model,
            "gemini-test-fallback",
        )
        self.assertEqual(settings.gemini_timeout_seconds, 7.5)
        self.assertEqual(settings.gemini_max_retries, 4)
        self.assertEqual(settings.gemini_max_output_tokens, 512)
        self.assertEqual(settings.ai_max_concurrency, 3)
        self.assertEqual(settings.ai_daily_call_budget, 25)
        self.assertEqual(settings.ai_reviewer_id, reviewer_id)
        self.assertEqual(settings.ai_primary_currency, "INR")

    def test_blank_ai_values_fall_back_to_defaults_or_none(self) -> None:
        environment = {
            "GEMINI_MODEL": "   ",
            "GEMINI_FALLBACK_MODEL": "",
            "AI_PRIMARY_CURRENCY": "  ",
            "AI_REVIEWER_ID": "",
        }
        with patch.dict(os.environ, environment, clear=True):
            settings = Settings(_env_file=None)

        self.assertEqual(settings.gemini_model, DEFAULT_GEMINI_MODEL)
        self.assertEqual(
            settings.gemini_fallback_model,
            DEFAULT_GEMINI_FALLBACK_MODEL,
        )
        self.assertIsNone(settings.ai_primary_currency)
        self.assertIsNone(settings.ai_reviewer_id)

    def test_ai_numeric_bounds_are_enforced(self) -> None:
        invalid_values = {
            "gemini_timeout_seconds": 0,
            "gemini_max_retries": -1,
            "gemini_max_output_tokens": 0,
            "ai_max_concurrency": 0,
            "ai_daily_call_budget": -1,
        }
        for field, value in invalid_values.items():
            with self.subTest(field=field):
                with self.assertRaises(ValidationError):
                    Settings(_env_file=None, **{field: value})

    def test_invalid_reviewer_id_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, ai_reviewer_id="not-a-uuid")

    def test_secrets_are_masked(self) -> None:
        environment = {"GEMINI_API_KEY": "test-only-placeholder"}
        with patch.dict(os.environ, environment, clear=True):
            settings = Settings(_env_file=None)

        self.assertIsNotNone(settings.gemini_api_key)
        self.assertEqual(
            settings.gemini_api_key.get_secret_value(),
            "test-only-placeholder",
        )
        self.assertEqual(str(settings.gemini_api_key), "**********")


if __name__ == "__main__":
    unittest.main()
