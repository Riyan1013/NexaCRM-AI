"""Exceptions raised by the WooCommerce integration.

Safety contract
---------------
Nothing in this module (or raised by the client) carries credentials,
Authorization headers, request/response bodies, query values, or customer data.
Messages are fixed, human-readable strings written by us. The only remote-derived
value an exception may expose is ``api_error_code`` (a short, pattern-checked
WooCommerce/WordPress error identifier such as ``woocommerce_rest_cannot_view``),
which is safe to log and to show to an administrator.

Hierarchy::

    WooCommerceError
    ├── WooCommerceConfigurationError      bad store URL / missing credentials
    ├── WooCommerceConnectionError         DNS, TLS, refused, reset, network down
    │   └── WooCommerceTimeoutError        connect/read/write timeout
    ├── WooCommerceAPIError                the store answered with an HTTP error
    │   ├── WooCommerceAuthenticationError     401  (bad / unknown / revoked keys)
    │   ├── WooCommercePermissionError         403  (authenticated, not allowed / blocked)
    │   ├── WooCommerceNotFoundError           404  (wrong URL, no WooCommerce, plain permalinks)
    │   ├── WooCommerceRateLimitError          429  (too many requests)
    │   └── WooCommerceServerError             5xx  (store or host failure)
    └── WooCommerceResponseError           2xx/3xx but unusable: not JSON, wrong shape, redirect
"""

from __future__ import annotations


class WooCommerceError(Exception):
    """Base class for every error raised by the WooCommerce integration."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        api_error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        #: HTTP status code when the store produced a response, otherwise ``None``.
        self.status_code = status_code
        #: Sanitised WooCommerce/WordPress error identifier, if the store sent one.
        self.api_error_code = api_error_code

    def __str__(self) -> str:
        return self.message


class WooCommerceConfigurationError(WooCommerceError):
    """The integration is not configured correctly (before any request is made)."""


class WooCommerceConnectionError(WooCommerceError):
    """The store could not be reached (DNS, TLS, connection refused/reset, ...)."""


class WooCommerceTimeoutError(WooCommerceConnectionError):
    """The store did not respond within the configured timeout."""


class WooCommerceAPIError(WooCommerceError):
    """The store responded with an HTTP error status."""


class WooCommerceAuthenticationError(WooCommerceAPIError):
    """HTTP 401: the consumer key/secret was rejected."""


class WooCommercePermissionError(WooCommerceAPIError):
    """HTTP 403: authenticated but not allowed, or blocked by a firewall/security plugin."""


class WooCommerceNotFoundError(WooCommerceAPIError):
    """HTTP 404: the REST endpoint does not exist at this URL."""


class WooCommerceRateLimitError(WooCommerceAPIError):
    """HTTP 429: the store (or its host/CDN) is rate limiting this client."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
        status_code: int | None = 429,
        api_error_code: str | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code, api_error_code=api_error_code)
        #: Seconds the store asked us to wait (``Retry-After``), if it said.
        self.retry_after_seconds = retry_after_seconds


class WooCommerceServerError(WooCommerceAPIError):
    """HTTP 5xx: the store or its hosting failed to process the request."""


class WooCommerceResponseError(WooCommerceError):
    """The response was received but cannot be used.

    Examples: body is not valid JSON (often an HTML page from a firewall or a
    non-WooCommerce site), JSON has the wrong top-level shape, or the store
    answered with a redirect.
    """