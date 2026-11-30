"""Asynchronous, read-only client for the WooCommerce REST API v3.

Usage::

    async with WooCommerceClient(store_url, consumer_key, consumer_secret) as client:
        await client.test_connection()
        async for page in client.iter_order_pages(modified_after=last_watermark):
            ...  # persist page.items, record page.invalid_records

Scope and guarantees
--------------------
* **Read-only by construction.** The client only ever issues ``GET`` requests; it has
  no write methods. Create the WooCommerce API key with *Read* permission. The client
  cannot verify a key's permission level (that would require attempting a write).
* **HTTPS only.** Credentials are sent with HTTP Basic Auth, so the store URL must be
  ``https://``. Redirects are never followed (a redirect could move credentials to a
  different origin); they are reported as a configuration problem instead.
* **Credential secrecy.** Consumer key/secret live only in the ``httpx`` auth object
  and in private attributes used for redaction checks. They are never logged, never
  placed in exception messages, never part of ``repr()``, and never in URLs.
* **No payload logging.** Logs contain the HTTP method, endpoint name, status code
  and timing only. Query values, bodies and customer data are never logged.
* **No hidden retries** except bounded handling of HTTP 429 (see below).

Rate limiting
-------------
WooCommerce itself does not rate limit, but hosts, CDNs and security plugins commonly
answer ``429``. The client honours ``Retry-After`` and retries up to
``max_rate_limit_retries`` times, but only when the requested wait is at most
``max_retry_after_seconds``. Otherwise it raises :class:`WooCommerceRateLimitError`
immediately (carrying ``retry_after_seconds``) so the caller can decide what to do.
"""

import asyncio
import email.utils
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Self, TypeVar
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from app.integrations.woocommerce.exceptions import (
    WooCommerceAPIError,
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
from app.integrations.woocommerce.schemas import (
    ConnectionTestResult,
    StoreInfo,
    WooCustomer,
    WooInvalidRecord,
    WooOrder,
    WooPage,
    WooProduct,
    WooSiteIndex,
)

logger = logging.getLogger(__name__)

API_PATH = "/wp-json/wc/v3/"
SITE_INDEX_PATH = "/wp-json/"
MAX_PER_PAGE = 100  # WooCommerce / WordPress REST maximum
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RATE_LIMIT_RETRIES = 2
DEFAULT_MAX_RETRY_AFTER_SECONDS = 30.0
DEFAULT_MAX_PAGES = 1000
USER_AGENT = "NexaCRM-AI/0.1 (+woocommerce-readonly-client)"

_MAX_PROBLEMS_PER_RECORD = 5
_ERROR_CODE_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,100}$")
_FILTER_TOKEN_RE = re.compile(r"^[a-z0-9_\-]{1,40}$")
_CURRENCY_RE = re.compile(r"^[A-Za-z]{3}$")

M = TypeVar("M", bound=BaseModel)


# --------------------------------------------------------------------------- #
# Validation helpers (module level so they can be tested directly)
# --------------------------------------------------------------------------- #


def normalize_store_url(store_url: str) -> str:
    """Validate and normalise the store's site address.

    Returns the address without a trailing slash, e.g. ``https://shop.example.com``
    or ``https://example.com/shop`` for WordPress installed in a subdirectory.

    Raises :class:`WooCommerceConfigurationError`. Error messages never echo the
    supplied value, because it may (incorrectly) contain embedded credentials.
    """
    if not isinstance(store_url, str) or not store_url.strip():
        raise WooCommerceConfigurationError("The WooCommerce store URL is required.")

    raw = store_url.strip()
    if any(ch.isspace() or ord(ch) < 32 for ch in raw):
        raise WooCommerceConfigurationError("The WooCommerce store URL must not contain whitespace.")

    try:
        parts = urlsplit(raw)
        port = parts.port  # may raise ValueError for an invalid port
    except ValueError:
        raise WooCommerceConfigurationError("The WooCommerce store URL is not a valid URL.") from None

    if parts.scheme.lower() != "https":
        raise WooCommerceConfigurationError(
            "The WooCommerce store URL must start with https://. API credentials are sent with "
            "HTTP Basic Auth and must never travel over plain HTTP."
        )
    if not parts.hostname:
        raise WooCommerceConfigurationError("The WooCommerce store URL has no host name.")
    if parts.username is not None or parts.password is not None:
        raise WooCommerceConfigurationError(
            "The WooCommerce store URL must not contain embedded credentials."
        )
    if parts.query or parts.fragment:
        raise WooCommerceConfigurationError(
            "The WooCommerce store URL must not contain a query string or fragment."
        )

    path = parts.path.rstrip("/")
    if "wp-json" in path.lower():
        raise WooCommerceConfigurationError(
            "Use the store's site address (for example https://shop.example.com), "
            "not a /wp-json/ REST API URL."
        )

    host = parts.hostname.lower()
    netloc = f"[{host}]" if ":" in host else host  # IPv6 literal
    if port is not None:
        netloc = f"{netloc}:{port}"
    return f"https://{netloc}{path}"


def _credential_value(value: str | SecretStr | None, label: str) -> str:
    """Extract a credential as ``str`` and check it is usable. Never echoes the value."""
    raw = value.get_secret_value() if isinstance(value, SecretStr) else value
    if not isinstance(raw, str) or not raw.strip():
        raise WooCommerceConfigurationError(f"The WooCommerce {label} is required.")
    cleaned = raw.strip()  # tolerate a trailing newline from environment files
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise WooCommerceConfigurationError(f"The WooCommerce {label} must not contain whitespace.")
    return cleaned


def _parse_retry_after(value: str | None) -> float | None:
    """Parse a ``Retry-After`` header (delta-seconds or HTTP-date) into seconds."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max((when - datetime.now(timezone.utc)).total_seconds(), 0.0)


def _int_header(headers: httpx.Headers, name: str) -> int | None:
    value = headers.get(name)
    if value is None:
        return None
    try:
        number = int(value.strip())
    except ValueError:
        return None
    return number if number >= 0 else None


def _validate_pagination(page: int, per_page: int) -> None:
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise ValueError("page must be an integer >= 1")
    if isinstance(per_page, bool) or not isinstance(per_page, int) or not 1 <= per_page <= MAX_PER_PAGE:
        raise ValueError(f"per_page must be an integer between 1 and {MAX_PER_PAGE}")


def _validate_token(value: str, name: str) -> str:
    if not isinstance(value, str) or not _FILTER_TOKEN_RE.match(value):
        raise ValueError(f"{name} must be a short lowercase token (letters, digits, '_' or '-')")
    return value


def _common_query(order: str | None, orderby: str | None) -> dict[str, str]:
    query: dict[str, str] = {}
    if order is not None:
        if order not in ("asc", "desc"):
            raise ValueError("order must be 'asc' or 'desc'")
        query["order"] = order
    if orderby is not None:
        query["orderby"] = _validate_token(orderby, "orderby")
    return query


def _modified_after_query(modified_after: datetime | None) -> dict[str, str]:
    """Build ``modified_after`` + ``dates_are_gmt`` so the store reads the value as UTC."""
    if modified_after is None:
        return {}
    if modified_after.tzinfo is None or modified_after.utcoffset() is None:
        raise ValueError("modified_after must be a timezone-aware datetime")
    as_utc = modified_after.astimezone(timezone.utc)
    return {
        "modified_after": as_utc.strftime("%Y-%m-%dT%H:%M:%S"),
        "dates_are_gmt": "true",
    }


def _summarise_validation_error(exc: ValidationError) -> tuple[str, ...]:
    """Reduce a Pydantic error to ``"field.path: error_type"`` strings.

    Pydantic's own message contains the offending *values* (which may be customer
    data), so only the location and the error type are kept.
    """
    problems: list[str] = []
    for error in exc.errors()[:_MAX_PROBLEMS_PER_RECORD]:
        location = ".".join(str(part) for part in error.get("loc", ())) or "<record>"
        problems.append(f"{location}: {error.get('type', 'invalid')}")
    return tuple(problems)


def _safe_woo_id(raw: Any) -> int | None:
    if isinstance(raw, dict):
        value = raw.get("id")
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #


class WooCommerceClient:
    """Async read-only client for one WooCommerce store.

    Use as an async context manager so the underlying HTTP connection pool is always
    closed. The ``transport`` argument is a test seam (``httpx.MockTransport``).
    """

    def __init__(
        self,
        store_url: str,
        consumer_key: str | SecretStr,
        consumer_secret: str | SecretStr,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        max_rate_limit_retries: int = DEFAULT_MAX_RATE_LIMIT_RETRIES,
        max_retry_after_seconds: float = DEFAULT_MAX_RETRY_AFTER_SECONDS,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if timeout_seconds <= 0 or connect_timeout_seconds <= 0:
            raise WooCommerceConfigurationError("Timeouts must be greater than zero.")
        if max_rate_limit_retries < 0 or max_retry_after_seconds < 0:
            raise WooCommerceConfigurationError("Retry settings must not be negative.")

        self._store_url = normalize_store_url(store_url)
        key = _credential_value(consumer_key, "consumer key")
        secret = _credential_value(consumer_secret, "consumer secret")

        # Kept privately ONLY so error text can be checked for accidental echoes.
        self._secrets: tuple[str, ...] = (key, secret)

        self._api_base_url = f"{self._store_url}{API_PATH}"
        self._site_index_url = f"{self._store_url}{SITE_INDEX_PATH}"
        self._max_rate_limit_retries = max_rate_limit_retries
        self._max_retry_after_seconds = max_retry_after_seconds
        self._sleep = sleep or asyncio.sleep
        self._closed = False

        self._http = httpx.AsyncClient(
            base_url=self._api_base_url,
            auth=httpx.BasicAuth(username=key, password=secret),
            timeout=httpx.Timeout(timeout_seconds, connect=min(connect_timeout_seconds, timeout_seconds)),
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            follow_redirects=False,
            transport=transport,
        )


    @classmethod
    def from_settings(cls, settings: object, **overrides: Any) -> Self:
        """Build a client from application settings.

        Supports the application's lowercase Pydantic Settings attributes
        and uppercase environment-style attributes for compatibility.
        """
        store_url = getattr(
            settings,
            "woocommerce_store_url",
            getattr(settings, "WOOCOMMERCE_STORE_URL", None),
        )
        key = getattr(
            settings,
            "woocommerce_consumer_key",
            getattr(settings, "WOOCOMMERCE_CONSUMER_KEY", None),
        )
        secret = getattr(
            settings,
            "woocommerce_consumer_secret",
            getattr(settings, "WOOCOMMERCE_CONSUMER_SECRET", None),
        )

        if not store_url or not key or not secret:
            raise WooCommerceConfigurationError(
                "WooCommerce is not configured. Set WOOCOMMERCE_STORE_URL, "
                "WOOCOMMERCE_CONSUMER_KEY and WOOCOMMERCE_CONSUMER_SECRET."
            )

        options: dict[str, Any] = {}

        timeout = getattr(
            settings,
            "woocommerce_timeout_seconds",
            getattr(settings, "WOOCOMMERCE_TIMEOUT_SECONDS", None),
        )
        if timeout is not None:
            options["timeout_seconds"] = float(timeout)

        options.update(overrides)

        return cls(str(store_url), key, secret, **options)


    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the HTTP connection pool. Safe to call more than once."""
        if not self._closed:
            self._closed = True
            await self._http.aclose()

    def __repr__(self) -> str:  # never include credentials
        return f"WooCommerceClient(store_url={self._store_url!r})"

    __str__ = __repr__

    @property
    def store_url(self) -> str:
        return self._store_url

    @property
    def api_base_url(self) -> str:
        return self._api_base_url

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    async def test_connection(self) -> ConnectionTestResult:
        """Verify the URL, credentials and read access with one cheap authenticated request.

        Returns a result on success; raises a :class:`WooCommerceError` subclass on
        failure (see ``exceptions.py``), so callers can map each failure precisely.
        """
        started = time.perf_counter()
        data, headers = await self._request_json("products", {"page": 1, "per_page": 1})
        if not isinstance(data, list):
            raise WooCommerceResponseError(
                "The store's products endpoint returned an unexpected response. "
                "Check that the URL points to a WooCommerce store."
            )
        return ConnectionTestResult(
            store_url=self._store_url,
            api_base_url=self._api_base_url,
            product_total=_int_header(headers, "X-WP-Total"),
            elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
        )

    async def get_store_info(self) -> StoreInfo:
        """Return best-effort store details (name, timezone, currency).

        Two independent sources, each optional ("where supported"):

        * the public WordPress root index ``/wp-json/`` (called *without* credentials);
          some security plugins hide it, in which case those fields stay ``None``;
        * ``settings/general/woocommerce_currency`` (needs a key allowed to read
          settings; a 403/404 leaves ``currency`` as ``None``).

        Invalid credentials (401), rate limiting, server errors, timeouts and
        connection failures still raise: they are real failures, not "unsupported".
        """
        index: WooSiteIndex | None = None
        try:
            data, _ = await self._request_json(
                self._site_index_url, send_credentials=False, log_name="wp-json/"
            )
            index = WooSiteIndex.model_validate(data)
        except ValidationError:
            index = None  # not a WordPress index document; degrade quietly
        except (WooCommerceAuthenticationError, WooCommercePermissionError,
                WooCommerceNotFoundError, WooCommerceResponseError):
            index = None

        currency: str | None = None
        try:
            data, _ = await self._request_json("settings/general/woocommerce_currency")
            value = data.get("value") if isinstance(data, dict) else None
            if isinstance(value, str) and _CURRENCY_RE.match(value.strip()):
                currency = value.strip().upper()
        except (WooCommercePermissionError, WooCommerceNotFoundError, WooCommerceResponseError):
            currency = None

        return StoreInfo(
            store_url=self._store_url,
            name=index.name if index else None,
            description=index.description if index else None,
            site_url=index.url if index else None,
            timezone_string=index.timezone_string if index else None,
            gmt_offset_hours=index.gmt_offset if index else None,
            currency=currency,
            wc_rest_api_available=("wc/v3" in index.namespaces) if index else None,
        )

    async def get_products(
        self,
        *,
        page: int = 1,
        per_page: int = MAX_PER_PAGE,
        status: str | None = None,
        modified_after: datetime | None = None,
        order: str | None = None,
        orderby: str | None = None,
    ) -> WooPage[WooProduct]:
        """One page of products. ``status='any'`` includes drafts and trashed products."""
        filters = _common_query(order, orderby)
        if status is not None:
            filters["status"] = _validate_token(status, "status")
        filters.update(_modified_after_query(modified_after))
        return await self._fetch_page("products", WooProduct, page, per_page, filters)

    async def get_customers(
        self,
        *,
        page: int = 1,
        per_page: int = MAX_PER_PAGE,
        role: str | None = None,
        order: str | None = None,
        orderby: str | None = None,
    ) -> WooPage[WooCustomer]:
        """One page of registered customers.

        The v3 customers endpoint has **no** ``modified_after`` filter, so customers
        cannot be fetched incrementally by change date. Guest buyers are not listed at
        all; they exist only inside orders.
        """
        filters = _common_query(order, orderby)
        if role is not None:
            filters["role"] = _validate_token(role, "role")
        return await self._fetch_page("customers", WooCustomer, page, per_page, filters)

    async def get_orders(
        self,
        *,
        page: int = 1,
        per_page: int = MAX_PER_PAGE,
        status: str | Sequence[str] | None = None,
        modified_after: datetime | None = None,
        order: str | None = None,
        orderby: str | None = None,
    ) -> WooPage[WooOrder]:
        """One page of orders (default status filter on the store is ``any``)."""
        filters = _common_query(order, orderby)
        if status is not None:
            statuses = [status] if isinstance(status, str) else list(status)
            if not statuses:
                raise ValueError("status must not be an empty list")
            filters["status"] = ",".join(_validate_token(s, "status") for s in statuses)
        filters.update(_modified_after_query(modified_after))
        return await self._fetch_page("orders", WooOrder, page, per_page, filters)

    async def iter_product_pages(
        self,
        *,
        per_page: int = MAX_PER_PAGE,
        start_page: int = 1,
        max_pages: int = DEFAULT_MAX_PAGES,
        status: str | None = None,
        modified_after: datetime | None = None,
        order: str | None = None,
        orderby: str | None = None,
    ) -> AsyncIterator[WooPage[WooProduct]]:
        """Yield successive pages of products until the collection is exhausted."""

        async def fetch(page: int) -> WooPage[WooProduct]:
            return await self.get_products(
                page=page, per_page=per_page, status=status,
                modified_after=modified_after, order=order, orderby=orderby,
            )

        async for result in self._iter_pages(fetch, start_page, max_pages):
            yield result

    async def iter_customer_pages(
        self,
        *,
        per_page: int = MAX_PER_PAGE,
        start_page: int = 1,
        max_pages: int = DEFAULT_MAX_PAGES,
        role: str | None = None,
        order: str | None = None,
        orderby: str | None = None,
    ) -> AsyncIterator[WooPage[WooCustomer]]:
        """Yield successive pages of registered customers."""

        async def fetch(page: int) -> WooPage[WooCustomer]:
            return await self.get_customers(
                page=page, per_page=per_page, role=role, order=order, orderby=orderby
            )

        async for result in self._iter_pages(fetch, start_page, max_pages):
            yield result

    async def iter_order_pages(
        self,
        *,
        per_page: int = MAX_PER_PAGE,
        start_page: int = 1,
        max_pages: int = DEFAULT_MAX_PAGES,
        status: str | Sequence[str] | None = None,
        modified_after: datetime | None = None,
        order: str | None = None,
        orderby: str | None = None,
    ) -> AsyncIterator[WooPage[WooOrder]]:
        """Yield successive pages of orders until the collection is exhausted."""

        async def fetch(page: int) -> WooPage[WooOrder]:
            return await self.get_orders(
                page=page, per_page=per_page, status=status,
                modified_after=modified_after, order=order, orderby=orderby,
            )

        async for result in self._iter_pages(fetch, start_page, max_pages):
            yield result

    # ------------------------------------------------------------------ #
    # Pagination
    # ------------------------------------------------------------------ #

    async def _iter_pages(
        self,
        fetch: Callable[[int], Awaitable[WooPage[M]]],
        start_page: int,
        max_pages: int,
    ) -> AsyncIterator[WooPage[M]]:
        if max_pages < 1:
            raise ValueError("max_pages must be >= 1")
        page_number = start_page
        for _ in range(max_pages):
            try:
                result = await fetch(page_number)
            except WooCommerceAPIError as exc:
                # Without pagination headers we may request one page too many; WordPress
                # answers 400 "...invalid_page_number". That simply means "no more data".
                if (
                    page_number > start_page
                    and exc.status_code == 400
                    and "invalid_page_number" in (exc.api_error_code or "")
                ):
                    return
                raise
            yield result
            if not result.has_next:
                return
            page_number += 1
        raise WooCommerceResponseError(
            f"Stopped after {max_pages} pages without reaching the end of the collection."
        )

    async def _fetch_page(
        self,
        resource: str,
        model: type[M],
        page: int,
        per_page: int,
        filters: Mapping[str, str],
    ) -> WooPage[M]:
        _validate_pagination(page, per_page)
        query: dict[str, Any] = {"page": page, "per_page": per_page, **filters}
        data, headers = await self._request_json(resource, query)

        if not isinstance(data, list):
            raise WooCommerceResponseError(
                f"Expected a JSON list from the '{resource}' endpoint but received {type(data).__name__}."
            )

        items: list[M] = []
        invalid: list[WooInvalidRecord] = []
        for raw in data:
            try:
                items.append(model.model_validate(raw))
            except ValidationError as exc:
                # Not re-raised: the exception text would contain the offending values.
                invalid.append(
                    WooInvalidRecord(
                        resource=resource,
                        woo_id=_safe_woo_id(raw),
                        problems=_summarise_validation_error(exc),
                    )
                )
        if invalid:
            logger.warning(
                "WooCommerce %s page %d: %d of %d records failed validation",
                resource, page, len(invalid), len(data),
            )

        return WooPage(
            items=items,
            invalid_records=invalid,
            page=page,
            per_page=per_page,
            total=_int_header(headers, "X-WP-Total"),
            total_pages=_int_header(headers, "X-WP-TotalPages"),
            raw_count=len(data),
        )

    # ------------------------------------------------------------------ #
    # HTTP plumbing
    # ------------------------------------------------------------------ #

    async def _request_json(
        self,
        target: str,
        params: Mapping[str, Any] | None = None,
        *,
        send_credentials: bool = True,
        log_name: str | None = None,
    ) -> tuple[Any, httpx.Headers]:
        """GET ``target`` and return ``(decoded_json, response_headers)``.

        ``target`` is relative to the ``/wp-json/wc/v3/`` base, or an absolute URL on
        the same store. All failures are converted to :class:`WooCommerceError` subclasses.
        """
        if self._closed:
            raise WooCommerceError("The WooCommerce client has been closed.")

        name = log_name or target
        extra: dict[str, Any] = {} if send_credentials else {"auth": None}
        attempt = 0

        while True:
            started = time.perf_counter()
            try:
                response = await self._http.get(target, params=params, **extra)
            except httpx.TimeoutException as exc:
                logger.warning("WooCommerce GET %s failed: %s", name, type(exc).__name__)
                raise WooCommerceTimeoutError(
                    "The WooCommerce store did not respond in time. Try again, or increase the timeout."
                ) from None
            except httpx.InvalidURL:
                raise WooCommerceConfigurationError("The WooCommerce store URL is not usable.") from None
            except httpx.DecodingError:
                raise WooCommerceResponseError(
                    "The store's response could not be decoded."
                ) from None
            except httpx.TransportError as exc:
                # Only the exception TYPE is logged (never its text or the request).
                logger.warning("WooCommerce GET %s failed: %s", name, type(exc).__name__)
                if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                    raise WooCommerceConnectionError(
                        "The store's TLS certificate could not be verified. Check the certificate "
                        "(it must be valid, not self-signed) and the store URL."
                    ) from None
                raise WooCommerceConnectionError(
                    "Could not connect to the WooCommerce store. Check the store URL, DNS, "
                    "TLS certificate and network access."
                ) from None
            except httpx.HTTPError:
                raise WooCommerceError("The request to the WooCommerce store failed.") from None

            logger.debug(
                "WooCommerce GET %s -> %d (%.0f ms)",
                name, response.status_code, (time.perf_counter() - started) * 1000,
            )

            if response.status_code == 429:
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                delay = retry_after if retry_after is not None else min(2.0**attempt, self._max_retry_after_seconds)
                if attempt < self._max_rate_limit_retries and delay <= self._max_retry_after_seconds:
                    attempt += 1
                    logger.warning(
                        "WooCommerce rate limited on %s; retry %d/%d in %.1fs",
                        name, attempt, self._max_rate_limit_retries, delay,
                    )
                    await self._sleep(delay)
                    continue
                raise WooCommerceRateLimitError(
                    "The store is rate limiting requests (HTTP 429). Wait and try again later.",
                    retry_after_seconds=retry_after,
                    api_error_code=self._extract_api_error_code(response),
                )

            self._raise_for_status(response)
            return self._decode_json(response), response.headers

    def _raise_for_status(self, response: httpx.Response) -> None:
        status = response.status_code
        if 200 <= status < 300:
            return

        code = self._extract_api_error_code(response)

        if 300 <= status < 400:
            raise WooCommerceResponseError(
                f"The store answered with a redirect (HTTP {status}). Use the final https:// "
                "address exactly as WordPress serves it (check 'www' and any subfolder).",
                status_code=status,
            )
        if status == 401:
            raise WooCommerceAuthenticationError(
                "WooCommerce rejected the API credentials (HTTP 401). Check that the consumer key "
                "and secret are correct, not revoked, and belong to this store.",
                status_code=status, api_error_code=code,
            )
        if status == 403:
            raise WooCommercePermissionError(
                "Access was forbidden (HTTP 403). The API key's user may lack permission, or a "
                "firewall or security plugin blocked the request.",
                status_code=status, api_error_code=code,
            )
        if status == 404:
            raise WooCommerceNotFoundError(
                "The WooCommerce REST endpoint was not found (HTTP 404). Check the store URL, that "
                "WooCommerce is installed and active, and that WordPress permalinks are not 'Plain'.",
                status_code=status, api_error_code=code,
            )
        if status >= 500:
            raise WooCommerceServerError(
                f"The WooCommerce store reported a server error (HTTP {status}). Try again later.",
                status_code=status, api_error_code=code,
            )
        raise WooCommerceAPIError(
            f"The WooCommerce store rejected the request (HTTP {status}).",
            status_code=status, api_error_code=code,
        )

    @staticmethod
    def _decode_json(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:  # includes JSONDecodeError and UnicodeDecodeError
            raise WooCommerceResponseError(
                "The store returned a response that is not valid JSON. The URL may not be a "
                "WooCommerce store, or a firewall/security plugin may be blocking REST API access.",
                status_code=response.status_code,
            ) from None

    def _extract_api_error_code(self, response: httpx.Response) -> str | None:
        """Return the store's ``code`` field only if it looks like a plain identifier."""
        try:
            payload = response.json()
        except ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        code = payload.get("code")
        if not isinstance(code, str) or not _ERROR_CODE_RE.match(code):
            return None
        if any(secret in code for secret in self._secrets):
            return None
        return code