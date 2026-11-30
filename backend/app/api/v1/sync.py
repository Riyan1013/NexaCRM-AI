

from __future__ import annotations

import hashlib
import hmac
import logging
import math
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request, Security, status
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.integrations.woocommerce.client import WooCommerceClient
from app.integrations.woocommerce.exceptions import (
    WooCommerceAuthenticationError,
    WooCommerceConfigurationError,
    WooCommerceConnectionError,
    WooCommerceError,
    WooCommerceNotFoundError,
    WooCommercePermissionError,
    WooCommerceRateLimitError,
    WooCommerceResponseError,
    WooCommerceServerError,
    WooCommerceTimeoutError,
)
from app.schemas.sync import (
    CustomerSyncOut,
    OrderSyncOut,
    ProductSyncOut,
    SyncErrorOut,
    SyncErrorResponse,
    SyncRunStatus,
)

from app.services.woocommerce.customers import (
    CustomerSyncResult,
    CustomerSyncService,
)
from app.services.woocommerce.orders import (
    OrderSyncConcurrencyError,
    OrderSyncResult,
    OrderSyncService,
)
from app.services.woocommerce.products import (
    ProductSyncResult,
    ProductSyncService,
)

from app.services.sync_logging import resolve_sync_status

logger = logging.getLogger(__name__)

SYNC_API_KEY_HEADER = "X-Sync-API-Key"

#: At most this many rejected records are listed in a response (``error_count``
#: always carries the true total). Keeps responses small after a bad run.
MAX_ERRORS_RETURNED = 50

#: PostgreSQL SQLSTATE "lock_not_available", raised when ``lock_timeout`` expires.
_LOCK_NOT_AVAILABLE_SQLSTATE = "55P03"

T = TypeVar("T")
SyncResult = ProductSyncResult | CustomerSyncResult | OrderSyncResult

_api_key_header = APIKeyHeader(
    name=SYNC_API_KEY_HEADER,
    auto_error=False,  # the dependency below produces the (uniform) error itself
    description="Temporary shared secret, configured on the server as NEXACRM_SYNC_API_KEY.",
)


# --------------------------------------------------------------------------- #
# Temporary API-key protection
# --------------------------------------------------------------------------- #


def get_sync_settings(request: Request) -> Settings:
    """Return the settings the application was created with.

    ``create_app`` stores them on ``app.state`` (the same pattern as the database
    session factory), so an application built with explicit settings is protected
    by *those* settings and not by whatever the process environment holds. Falls
    back to the cached environment settings if the application did not set them.
    """
    settings = getattr(request.app.state, "settings", None)
    return settings if settings is not None else get_settings()


def _keys_match(provided: str, expected: str) -> bool:
    """Compare two keys in constant time, regardless of length or characters.

    Both values are hashed first so the comparison always runs over two
    equal-length digests: this does not leak the expected key's length, and it
    avoids ``compare_digest``'s ``TypeError`` for non-ASCII ``str`` input.
    """
    provided_digest = hashlib.sha256(provided.encode("utf-8")).digest()
    expected_digest = hashlib.sha256(expected.encode("utf-8")).digest()
    return hmac.compare_digest(provided_digest, expected_digest)


async def require_sync_api_key(
    settings: Settings = Depends(get_sync_settings),
    provided_key: str | None = Security(_api_key_header),
) -> None:
    """Allow the request only if it carries the configured sync API key.

    * Server has no key configured (unset or blank) -> 503, regardless of the header.
    * Header missing, empty or different           -> 401 (same answer for all three).

    Runs before any database session is opened or any WooCommerce call is made.
    The submitted key is never logged or echoed.
    """
    configured = getattr(settings, "nexacrm_sync_api_key", None)
    expected = configured.get_secret_value() if configured is not None else ""

    if not expected:
        logger.error("Sync API request denied: NEXACRM_SYNC_API_KEY is not configured.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Synchronization is unavailable: the sync API key is not configured.",
        )

    if not provided_key or not _keys_match(provided_key, expected):
        logger.warning("Sync API request denied: missing or invalid API key.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid sync API key.",
        )


router = APIRouter(
    prefix="/sync",
    tags=["Sync"],
    # Router-level dependencies run before each endpoint's own dependencies, so an
    # unauthenticated request never reaches get_db or WooCommerce.
    dependencies=[Depends(require_sync_api_key)],
)

_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {
        "model": SyncErrorResponse,
        "description": "The X-Sync-API-Key header is missing or wrong.",
    },
    409: {
        "model": SyncErrorResponse,
        "description": "Another synchronization is already running (database lock timeout).",
    },
    500: {
        "model": SyncErrorResponse,
        "description": "Unexpected synchronization or database failure. Details are not exposed.",
    },
    502: {
        "model": SyncErrorResponse,
        "description": "WooCommerce rejected the request or returned an unusable response.",
    },
    503: {
        "model": SyncErrorResponse,
        "description": (
            "The sync API key or WooCommerce credentials are not configured, "
            "or WooCommerce is rate limiting the application."
        ),
    },
    504: {
        "model": SyncErrorResponse,
        "description": "WooCommerce did not respond in time.",
    },
}


# --------------------------------------------------------------------------- #
# Error mapping
# --------------------------------------------------------------------------- #


def _error_response(
    status_code: int,
    error_code: str,
    detail: str,
    *,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail, "error_code": error_code},
        headers=headers,
    )


def _is_lock_timeout(exc: SQLAlchemyError) -> bool:
    """True when the database driver reports ``lock_not_available`` (SQLSTATE 55P03)."""
    driver_error = getattr(exc, "orig", None)
    return getattr(driver_error, "sqlstate", None) == _LOCK_NOT_AVAILABLE_SQLSTATE


def _failure_response(entity: str, exc: Exception) -> JSONResponse:
    """Translate a failed run into a safe HTTP response.

    Only the exception *class* is used (and logged). ``str(exc)`` is never read,
    because database errors can embed bound parameters (customer data) and
    upstream errors can embed remote text.
    """
    logger.warning(
        "WooCommerce %s sync request failed (%s).", entity, type(exc).__name__
    )

    if isinstance(exc, WooCommerceConfigurationError):
        return _error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "woocommerce_not_configured",
            "WooCommerce is not configured correctly. Check the store URL "
            "(it must use https) and the API credentials.",
        )
    if isinstance(exc, WooCommerceAuthenticationError):
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "woocommerce_authentication_failed",
            "WooCommerce rejected the configured API credentials.",
        )
    if isinstance(exc, WooCommercePermissionError):
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "woocommerce_access_denied",
            "WooCommerce denied access. The API key may lack permission, "
            "or a firewall blocked the request.",
        )
    if isinstance(exc, WooCommerceRateLimitError):
        headers = None
        retry_after = exc.retry_after_seconds
        if retry_after is not None and retry_after > 0:
            headers = {"Retry-After": str(math.ceil(retry_after))}
        return _error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "woocommerce_rate_limited",
            "WooCommerce is rate limiting requests. Try again later.",
            headers=headers,
        )
    if isinstance(exc, WooCommerceNotFoundError):
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "woocommerce_endpoint_not_found",
            "The WooCommerce REST API was not found. Check the store URL and "
            "that WooCommerce is active with pretty permalinks enabled.",
        )
    if isinstance(exc, WooCommerceServerError):
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "woocommerce_server_error",
            "The WooCommerce store reported a server error. Try again later.",
        )
    if isinstance(exc, WooCommerceResponseError):
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "woocommerce_invalid_response",
            "WooCommerce returned a response that could not be used.",
        )
    # Timeouts are a subclass of connection errors: test the specific one first.
    if isinstance(exc, WooCommerceTimeoutError):
        return _error_response(
            status.HTTP_504_GATEWAY_TIMEOUT,
            "woocommerce_timeout",
            "WooCommerce did not respond in time.",
        )
    if isinstance(exc, WooCommerceConnectionError):
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "woocommerce_unreachable",
            "The WooCommerce store could not be reached.",
        )
    if isinstance(exc, WooCommerceError):
        return _error_response(
            status.HTTP_502_BAD_GATEWAY,
            "woocommerce_error",
            "WooCommerce rejected the request.",
        )
    if isinstance(exc, OrderSyncConcurrencyError):
        return _error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "sync_concurrency_unsafe",
            "The synchronization cannot run safely with the current database settings.",
        )
    if isinstance(exc, SQLAlchemyError):
        if _is_lock_timeout(exc):
            return _error_response(
                status.HTTP_409_CONFLICT,
                "sync_already_running",
                "Another synchronization is already running. Try again when it has finished.",
            )
        return _error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "database_error",
            "The synchronization failed because of a database error.",
        )
    return _error_response(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        "sync_failed",
        "The synchronization failed unexpectedly.",
    )


async def _run_sync(
    entity: str,
    settings: Settings,
    runner: Callable[[WooCommerceClient], Awaitable[T]],
) -> T | JSONResponse:
    """Build the WooCommerce client, run one service, always close the client.

    Returns the service's result, or a ready-made error response. The service
    has already rolled back and recorded the failure in ``sync_logs`` before it
    re-raises, so nothing further is written here.
    """
    try:
        client = WooCommerceClient.from_settings(settings)
    except WooCommerceConfigurationError as exc:
        return _failure_response(entity, exc)

    try:
        async with client:
            return await runner(client)
    except Exception as exc:  # noqa: BLE001 - every failure maps to a safe response
        return _failure_response(entity, exc)


# --------------------------------------------------------------------------- #
# Result -> response conversion (explicit field lists: nothing leaks by accident)
# --------------------------------------------------------------------------- #


def _run_fields(
    result: SyncResult,
    *,
    run_status: SyncRunStatus,
    woo_id: Callable[[Any], int | None],
) -> dict[str, Any]:
    errors: Sequence[Any] = result.errors
    completed_at = result.completed_at
    duration = (
        (completed_at - result.started_at).total_seconds()
        if completed_at is not None
        else None
    )
    return {
        "status": run_status,
        "successful": result.successful,
        "started_at": result.started_at,
        "completed_at": completed_at,
        "duration_seconds": duration,
        "pages_processed": result.pages_processed,
        "records_received": result.records_received,
        "records_skipped": result.records_skipped,
        "invalid_records": result.invalid_records,
        "error_count": len(errors),
        "errors": [
            SyncErrorOut(woo_id=woo_id(error), message=error.message)
            for error in errors[:MAX_ERRORS_RETURNED]
        ],
        "errors_truncated": len(errors) > MAX_ERRORS_RETURNED,
    }


def _product_response(result: ProductSyncResult) -> ProductSyncOut:
    run_status = resolve_sync_status(
        created=result.products_created,
        updated=result.products_updated,
        failed=result.invalid_records,
    )
    return ProductSyncOut(
        **_run_fields(result, run_status=run_status, woo_id=lambda e: e.woo_product_id),
        products_fetched=result.products_fetched,
        products_created=result.products_created,
        products_updated=result.products_updated,
    )


def _customer_response(result: CustomerSyncResult) -> CustomerSyncOut:
    run_status = resolve_sync_status(
        created=result.customers_created,
        updated=result.customers_updated,
        failed=result.invalid_records,
    )
    return CustomerSyncOut(
        **_run_fields(result, run_status=run_status, woo_id=lambda e: e.woo_customer_id),
        customers_fetched=result.customers_fetched,
        customers_created=result.customers_created,
        customers_updated=result.customers_updated,
    )


def _order_response(result: OrderSyncResult) -> OrderSyncOut:
    run_status = resolve_sync_status(
        created=result.orders_created,
        updated=result.orders_updated,
        failed=result.invalid_records,
    )
    return OrderSyncOut(
        **_run_fields(result, run_status=run_status, woo_id=lambda e: e.woo_order_id),
        orders_fetched=result.orders_fetched,
        orders_created=result.orders_created,
        orders_updated=result.orders_updated,
        items_created=result.items_created,
        items_updated=result.items_updated,
        items_deleted=result.items_deleted,
        guests_created=result.guests_created,
        guests_reused=result.guests_reused,
        orders_ambiguous_guest=result.orders_ambiguous_guest,
        orders_unlinked=result.orders_unlinked,
        orders_relinked=result.orders_relinked,
        orders_link_preserved=result.orders_link_preserved,
    )


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #


@router.post(
    "/products",
    response_model=ProductSyncOut,
    responses=_ERROR_RESPONSES,
    summary="Synchronize products",
    description=(
        "Import all products from WooCommerce (read-only; WooCommerce is never "
        "modified) and wait for the run to finish. A 200 response means the run "
        "completed: check `status`, because records that fail validation are "
        "skipped and reported (`partial` or `failed`). Requires the "
        "`X-Sync-API-Key` header."
    ),
)
async def sync_products(
    settings: Settings = Depends(get_sync_settings),
    session: AsyncSession = Depends(get_db),
) -> ProductSyncOut | JSONResponse:
    """Run the product synchronization."""
    outcome = await _run_sync(
        "products",
        settings,
        lambda client: ProductSyncService(session, client).sync_products(),
    )
    if isinstance(outcome, JSONResponse):
        return outcome
    return _product_response(outcome)


@router.post(
    "/customers",
    response_model=CustomerSyncOut,
    responses=_ERROR_RESPONSES,
    summary="Synchronize customers",
    description=(
        "Import all registered customers from WooCommerce (read-only) and wait "
        "for the run to finish. Guest buyers are not listed by WooCommerce here; "
        "they are created from orders by the order synchronization. NexaCRM-owned "
        "customer fields are never overwritten. Requires the `X-Sync-API-Key` header."
    ),
)
async def sync_customers(
    settings: Settings = Depends(get_sync_settings),
    session: AsyncSession = Depends(get_db),
) -> CustomerSyncOut | JSONResponse:
    """Run the registered-customer synchronization."""
    outcome = await _run_sync(
        "customers",
        settings,
        lambda client: CustomerSyncService(session, client).sync_customers(),
    )
    if isinstance(outcome, JSONResponse):
        return outcome
    return _customer_response(outcome)


@router.post(
    "/orders",
    response_model=OrderSyncOut,
    responses=_ERROR_RESPONSES,
    summary="Synchronize orders",
    description=(
        "Import all orders and their line items from WooCommerce (read-only) and "
        "wait for the run to finish. Order runs are serialized by a database lock: "
        "a second concurrent run waits and, if the lock cannot be obtained in "
        "time, receives 409. Run products and customers first so orders can link "
        "to them. Requires the `X-Sync-API-Key` header."
    ),
)
async def sync_orders(
    settings: Settings = Depends(get_sync_settings),
    session: AsyncSession = Depends(get_db),
) -> OrderSyncOut | JSONResponse:
    """Run the order synchronization."""
    outcome = await _run_sync(
        "orders",
        settings,
        lambda client: OrderSyncService(session, client).sync_orders(),
    )
    if isinstance(outcome, JSONResponse):
        return outcome
    return _order_response(outcome)
