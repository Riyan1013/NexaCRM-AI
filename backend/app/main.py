"""FastAPI application entrypoint for NexaCRM AI."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import (
    analytics_router,
    customers_router,
    orders_router,
    products_router,
    sync_logs_router,
    sync_router,
)
from app.core.config import Settings, get_settings
from app.database.session import create_engine, create_session_factory, get_db
from app.schemas.health import HealthResponse, ReadinessResponse, RootResponse

APP_VERSION = "0.1.0"
API_DESCRIPTION = (
    "AI-powered Customer Relationship Management and Intelligence Platform. "
    "This backend currently exposes application metadata, health checks, "
    "database readiness, read-only CRM data endpoints, and WooCommerce "
    "synchronization endpoints protected by a temporary API key; the Gemini "
    "integrations are not enabled yet."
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
        "name": "Sync",
        "description": (
            "Run WooCommerce synchronization (products, customers, orders) on "
            "demand. Requires the temporary X-Sync-API-Key header."
        ),
    },
    {
        "name": "Sync Logs",
        "description": (
            "Read-only WooCommerce synchronization run history."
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
    sync_router,
    sync_logs_router,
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

    # Expose the resolved settings to dependencies that need them per request
    # (the sync API-key check and WooCommerce client). Set at construction, not
    # in the lifespan, so it is also available when the lifespan does not run.
    application.state.settings = resolved_settings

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