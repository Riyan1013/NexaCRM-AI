"""Application configuration for NexaCRM AI.

Settings are loaded from environment variables and, when present, from
``backend/.env``. The file is resolved relative to this module so configuration
works regardless of the process working directory.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse
from uuid import UUID

from pydantic import (
    Field,
    HttpUrl,
    SecretStr,
    ValidationInfo,
    field_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BACKEND_DIR / ".env"

DEFAULT_CORS_ORIGINS = ("http://localhost:3000",)
DEFAULT_DATABASE_URL = "postgresql+psycopg://postgres:postgres@localhost:5432/nexacrm"

#: Gemini model defaults. The implementation plan treats these as
#: configuration defaults only: neither model should be described as
#: available until it has been verified with the real API key.
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_GEMINI_FALLBACK_MODEL = "gemini-3.5-flash-lite"

# Dedicated disposable database for the local PostgreSQL integration
# tests. The integration suite truncates tables in it, so the name is fixed
# and must never match an application database.
TEST_DATABASE_NAME = "nexacrm_schema_test"
DEFAULT_TEST_DATABASE_URL = (
    "postgresql+psycopg://postgres:postgres@localhost:5432/nexacrm_schema_test"
)


class Settings(BaseSettings):
    """Typed application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "NexaCRM AI"
    app_env: Literal["development", "testing", "staging", "production"] = "development"
    debug: bool = True
    api_v1_prefix: str = "/api/v1"

    # NoDecode lets us accept either a comma-separated list or a JSON array
    # instead of requiring JSON for every environment-variable list.
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_CORS_ORIGINS)
    )

    database_url: str = DEFAULT_DATABASE_URL

    # Conservative connection-pool defaults for Supabase and Render.
    db_pool_size: int = Field(default=5, ge=1, le=20)
    db_max_overflow: int = Field(default=5, ge=0, le=20)
    db_pool_timeout: float = Field(default=30.0, ge=1.0, le=120.0)
    db_pool_recycle: int = Field(default=1800, ge=60)
    db_connect_timeout: int = Field(default=10, ge=1, le=60)

    # Dedicated URL for the local PostgreSQL integration tests. It is fully
    # independent of ``database_url``: it never falls back to the application
    # URL from ``backend/.env`` or the process environment, and it must point
    # exclusively at the disposable ``nexacrm_schema_test`` database.
    # Override with ``TEST_DATABASE_URL`` only when local credentials, host,
    # or port differ; the database name itself is validated below.
    test_database_url: str = DEFAULT_TEST_DATABASE_URL

    # Secrets use SecretStr so accidental logging does not reveal their values.
    gemini_api_key: SecretStr | None = None

    # Phase 2 Gemini integration settings. AI is disabled unless explicitly
    # enabled; the key alone is never sufficient to turn it on.
    ai_enabled: bool = False
    gemini_model: str = DEFAULT_GEMINI_MODEL
    gemini_fallback_model: str = DEFAULT_GEMINI_FALLBACK_MODEL
    gemini_timeout_seconds: float = Field(default=20.0, gt=0.0, le=120.0)
    gemini_max_retries: int = Field(default=2, ge=0, le=10)
    gemini_max_output_tokens: int = Field(default=2048, ge=1, le=65536)
    ai_max_concurrency: int = Field(default=2, ge=1, le=20)
    # Provider API attempts per UTC day, including retries and fallback
    # attempts. The counter is process-local and resets on restart.
    ai_daily_call_budget: int = Field(default=100, ge=0)
    ai_reviewer_id: UUID | None = None
    ai_primary_currency: str | None = None

    woocommerce_store_url: HttpUrl | None = None
    woocommerce_consumer_key: SecretStr | None = None
    woocommerce_consumer_secret: SecretStr | None = None
    # When unset or blank, sync endpoints deny every request.
    nexacrm_sync_api_key: SecretStr | None = None

    @field_validator(
        "gemini_api_key",
        "woocommerce_consumer_key",
        "woocommerce_consumer_secret",
        "woocommerce_store_url",
        "nexacrm_sync_api_key",
        "ai_primary_currency",
        "ai_reviewer_id",
        mode="before",
    )
    @classmethod
    def normalize_blank_optional_values(cls, value: object) -> object:
        """Treat blank optional environment values as unset."""
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("gemini_model", "gemini_fallback_model", mode="before")
    @classmethod
    def normalize_blank_model_names(
        cls,
        value: object,
        info: ValidationInfo,
    ) -> object:
        """Treat a blank model name as the documented default."""
        default = (
            DEFAULT_GEMINI_MODEL
            if info.field_name == "gemini_model"
            else DEFAULT_GEMINI_FALLBACK_MODEL
        )
        if value is None:
            return default
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or default
        return value

    @field_validator("api_v1_prefix")
    @classmethod
    def validate_api_v1_prefix(cls, value: str) -> str:
        """Ensure the API prefix is an absolute path without a trailing slash."""
        normalized = value.strip()
        if not normalized.startswith("/"):
            raise ValueError("API_V1_PREFIX must start with '/'")
        return normalized.rstrip("/") or "/"

    @field_validator("test_database_url")
    @classmethod
    def validate_test_database_url(cls, value: str) -> str:
        """The integration-test URL must point at the disposable test DB."""
        database = urlparse(value).path.lstrip("/")
        if database != TEST_DATABASE_NAME:
            raise ValueError(
                "TEST_DATABASE_URL must point at the dedicated local "
                f"integration-test database {TEST_DATABASE_NAME!r}, not "
                f"{database or 'an unnamed database'!r}"
            )
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> list[str]:
        """Accept a comma-separated string, a JSON array, or a Python sequence."""
        if value is None:
            return []

        if isinstance(value, str):
            return cls._split_origins(value)

        if isinstance(value, (list, tuple, set)):
            return [str(origin).strip() for origin in value if str(origin).strip()]

        raise ValueError(
            "CORS_ORIGINS must be a comma-separated string or a JSON array of strings"
        )

    @staticmethod
    def _split_origins(value: str) -> list[str]:
        raw = value.strip()
        if not raw:
            return []

        if raw.startswith("["):
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "CORS_ORIGINS must be a comma-separated list or a JSON "
                    "array of strings"
                ) from exc

            if not isinstance(parsed, list) or not all(
                isinstance(origin, str) for origin in parsed
            ):
                raise ValueError(
                    "CORS_ORIGINS must be a comma-separated list or a JSON "
                    "array of strings"
                )
            return [origin.strip() for origin in parsed if origin.strip()]

        return [origin.strip() for origin in raw.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    """Return the cached application settings instance."""
    return Settings()


def get_test_settings() -> Settings:
    """Return settings pinned to the disposable integration-test database.

    Every application setting (pool sizing, timeouts, secrets) is kept, but
    ``database_url`` is replaced with the dedicated ``test_database_url`` so
    callers can never reach the application database or the hosted project.
    The integration tests keep their own ``current_database()`` guard as the
    final authority.
    """
    settings = get_settings()
    return settings.model_copy(
        update={"database_url": settings.test_database_url},
    )
