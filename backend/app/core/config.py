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

from pydantic import Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BACKEND_DIR / ".env"

DEFAULT_CORS_ORIGINS = ("http://localhost:3000",)
DEFAULT_DATABASE_URL = "postgresql+psycopg://postgres:postgres@localhost:5432/nexacrm"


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

    # Secrets use SecretStr so accidental logging does not reveal their values.
    gemini_api_key: SecretStr | None = None
    woocommerce_store_url: HttpUrl | None = None
    woocommerce_consumer_key: SecretStr | None = None
    woocommerce_consumer_secret: SecretStr | None = None

    @field_validator("api_v1_prefix")
    @classmethod
    def validate_api_v1_prefix(cls, value: str) -> str:
        """Ensure the API prefix is an absolute path without a trailing slash."""
        normalized = value.strip()
        if not normalized.startswith("/"):
            raise ValueError("API_V1_PREFIX must start with '/'")
        return normalized.rstrip("/") or "/"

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
