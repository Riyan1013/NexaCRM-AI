"""Version 1 API routers.

Each module in this package exposes a ready-to-mount ``APIRouter`` with its
own resource prefix and OpenAPI tag. The application factory mounts these
routers under the configured ``api_v1_prefix`` (integration happens in a
later increment; this package only defines the routes).
"""

from __future__ import annotations

from app.api.v1.ai import router as ai_router
from app.api.v1.analytics import router as analytics_router
from app.api.v1.customers import router as customers_router
from app.api.v1.orders import router as orders_router
from app.api.v1.products import router as products_router
from app.api.v1.sync import router as sync_router
from app.api.v1.sync_logs import router as sync_logs_router

__all__ = [
    "ai_router",
    "analytics_router",
    "customers_router",
    "orders_router",
    "products_router",
    "sync_router",
    "sync_logs_router",
]
