"""FastAPI application entrypoint for NexaCRM AI."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import Settings, get_settings
from app.schemas.health import HealthResponse, RootResponse

APP_VERSION = "0.1.0"
API_DESCRIPTION = (
    "AI-powered Customer Relationship Management and Intelligence Platform. "
    "This backend currently exposes application metadata and health checks; "
    "database, WooCommerce, and Gemini integrations are not enabled yet."
)
TAGS_METADATA = [
    {
        "name": "meta",
        "description": "Application metadata and operational health checks.",
    }
]


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application.

    Passing explicit settings keeps application construction testable without
    depending on process environment variables or a local ``.env`` file.
    """
    resolved_settings = settings or get_settings()

    application = FastAPI(
        title=resolved_settings.app_name,
        version=APP_VERSION,
        description=API_DESCRIPTION,
        debug=resolved_settings.debug,
        openapi_tags=TAGS_METADATA,
    )

    if resolved_settings.cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=resolved_settings.cors_origins,
            # Credentials cannot be combined safely with a wildcard origin.
            allow_credentials="*" not in resolved_settings.cors_origins,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @application.get(
        "/",
        response_model=RootResponse,
        tags=["meta"],
        summary="API root",
        description="Return application metadata and links to operational endpoints.",
    )
    async def read_root() -> RootResponse:
        return RootResponse(
            name=resolved_settings.app_name,
            version=APP_VERSION,
            environment=resolved_settings.app_env,
            docs_url=application.docs_url or "/docs",
            health_url="/health",
        )

    @application.get(
        "/health",
        response_model=HealthResponse,
        tags=["meta"],
        summary="Health check",
        description=(
            "Return a consistent health response. This endpoint does not require "
            "a database connection or any external service."
        ),
    )
    async def health_check() -> HealthResponse:
        return HealthResponse(
            status="ok",
            service=resolved_settings.app_name,
            version=APP_VERSION,
            environment=resolved_settings.app_env,
        )

    return application


app = create_app()
