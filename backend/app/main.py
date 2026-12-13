"""FastAPI application entrypoint for NexaCRM AI."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import (
    ai_router,
    analytics_router,
    customers_router,
    orders_router,
    products_router,
    sync_router,
    sync_logs_router,
)
from app.core.config import Settings, get_settings
from app.database.session import create_engine, create_session_factory, get_db
from app.schemas.health import HealthResponse, ReadinessResponse, RootResponse
from app.services.ai.errors import AIError
from app.services.ai.gemini_client import close_gemini_client

APP_VERSION = "0.1.0"
API_DESCRIPTION = (
    "AI-powered Customer Relationship Management and Intelligence Platform. "
    "This backend currently exposes application metadata, health checks, "
    "database readiness, read-only CRM data endpoints, WooCommerce "
    "synchronization triggers protected by the sync API key, the "
    "deterministic Phase 1 AI customer-intelligence segments, and the "
    "Phase 2 AI service status. Gemini is never called unless "
    "AI_ENABLED=true and a provider key is configured."
)
TAGS_METADATA = [
    {
        "name": "meta",
        "description": "Application metadata and operational health checks.",
    },
    {
        "name": "Customers",
        "description": (
            "Read-only customer profiles synchronized from WooCommerce."
        ),
    },
    {
        "name": "Orders",
        "description": (
            "Read-only order history with refund totals and line items."
        ),
    },
    {
        "name": "Products",
        "description": (
            "Read-only product catalog; soft-deleted products are excluded."
        ),
    },
    {
        "name": "Analytics",
        "description": (
            "Read-only sales and customer metrics from database views."
        ),
    },
    {
        "name": "Sync Logs",
        "description": (
            "Read-only WooCommerce synchronization run history."
        ),
    },
    {
        "name": "Sync",
        "description": (
            "WooCommerce synchronization triggers, protected by the "
            "X-Sync-API-Key operator key."
        ),
    },
    {
        "name": "AI",
        "description": (
            "AI customer intelligence: deterministic Phase 1 segments, "
            "profiles and summaries, plus the Phase 2 Gemini service "
            "status. All AI routes are protected by the X-Sync-API-Key "
            "operator key."
        ),
    },
]

# Version 1 API routers in a fixed registration order so the generated
# documentation lists the resources consistently.
API_V1_ROUTERS: tuple[APIRouter, ...] = (
    customers_router,
    orders_router,
    products_router,
    analytics_router,
    sync_logs_router,
    sync_router,
    ai_router,
)

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application.

    Passing explicit settings keeps application construction testable without
    depending on process environment variables or a local ``.env`` file.
    """
    resolved_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        """Initialize and dispose database resources for the app lifecycle."""
        engine = create_engine(resolved_settings)
        application.state.db_engine = engine
        application.state.db_session_factory = create_session_factory(engine)
        try:
            yield
        finally:
            # The Gemini client is created lazily on first use; close it if it
            # exists, but always dispose the database engine.
            try:
                await close_gemini_client(application)
            finally:
                await engine.dispose()
                application.state.db_engine = None
                application.state.db_session_factory = None

    application = FastAPI(
        title=resolved_settings.app_name,
        version=APP_VERSION,
        description=API_DESCRIPTION,
        debug=resolved_settings.debug,
        openapi_tags=TAGS_METADATA,
        lifespan=lifespan,
    )
    # Request-scoped dependencies (the sync operator-key guard, reused by
    # the AI router) read the application settings from here.
    application.state.settings = resolved_settings

    @application.exception_handler(AIError)
    async def ai_error_handler(
        request: Request,
        exc: AIError,
    ) -> JSONResponse:
        """Serialise AI errors with safe fixed text and an error code.

        Phase 1 endpoints keep their existing plain ``HTTPException``
        behaviour; only the new Phase 2 AI exception hierarchy uses this
        handler.
        """
        headers: dict[str, str] = {}
        retry_after = getattr(exc, "retry_after_seconds", None)
        if retry_after:
            headers["Retry-After"] = str(retry_after)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.message,
                "error_code": exc.error_code,
            },
            headers=headers or None,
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

    for api_router in API_V1_ROUTERS:
        application.include_router(
            api_router,
            prefix=resolved_settings.api_v1_prefix,
        )

    @application.get(
        "/",
        response_model=RootResponse,
        tags=["meta"],
        summary="API root",
        description=(
            "Return application metadata and links to operational endpoints. "
            "CRM resources are available under the versioned API prefix "
            f"({resolved_settings.api_v1_prefix}), for example the "
            "customers listing."
        ),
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

    @application.get(
        "/health/ready",
        response_model=ReadinessResponse,
        responses={503: {"model": ReadinessResponse}},
        tags=["meta"],
        summary="Readiness check",
        description=(
            "Execute a lightweight database query. Returns 200 when the database "
            "is available and 503 when it is unavailable. Internal database "
            "errors are not exposed in the response."
        ),
    )
    async def readiness_check(
        db: AsyncSession = Depends(get_db),
    ) -> ReadinessResponse | JSONResponse:
        try:
            await db.execute(text("SELECT 1"))
        except Exception:
            # Broad by design: a readiness probe must never leak driver details.
            # Do not log the exception: it can include connection metadata.
            logger.warning("Database readiness check failed")
            return JSONResponse(
                status_code=503,
                content=ReadinessResponse(
                    status="unavailable",
                    service=resolved_settings.app_name,
                    version=APP_VERSION,
                    environment=resolved_settings.app_env,
                ).model_dump(),
            )

        return ReadinessResponse(
            status="ready",
            service=resolved_settings.app_name,
            version=APP_VERSION,
            environment=resolved_settings.app_env,
        )

    return application


app = create_app()
