"""Configuration tests for NexaCRM AI."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from app.core.config import Settings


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
