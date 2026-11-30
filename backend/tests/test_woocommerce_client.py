"""Tests for the WooCommerce client.

* No network and no real credentials: every request goes through ``httpx.MockTransport``.
* Keys below are obvious placeholders.
* Async code is driven with ``asyncio.run`` so these tests do not depend on (or
  conflict with) pytest-asyncio / anyio plugin configuration.
"""

import asyncio
import base64
import logging
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from app.integrations.woocommerce.client import (
    MAX_PER_PAGE,
    WooCommerceClient,
    _parse_retry_after,
    normalize_store_url,
)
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

KEY = "ck_PLACEHOLDER_not_a_real_key_0001"
SECRET = "cs_PLACEHOLDER_not_a_real_secret_0002"
STORE = "https://shop.example.test"
BASIC_B64 = base64.b64encode(f"{KEY}:{SECRET}".encode()).decode()
LOGGER_NAME = "app.integrations.woocommerce"


def run(coro):
    return asyncio.run(coro)


def make_client(handler, **kwargs):
    """Client wired to a mock transport; returns (client, recorded_sleeps)."""
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = WooCommerceClient(
        STORE, KEY, SECRET,
        transport=httpx.MockTransport(handler), sleep=fake_sleep, **kwargs,
    )
    return client, sleeps


def assert_no_secrets(text: str) -> None:
    assert KEY not in text
    assert SECRET not in text
    assert BASIC_B64 not in text
    assert "Authorization" not in text and "authorization" not in text


# --------------------------------------------------------------------------- #
# 1. Successful connection
# --------------------------------------------------------------------------- #


def test_successful_connection_uses_basic_auth_over_https_and_reports_total():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[{"id": 1, "name": "Cashew"}], headers={"X-WP-Total": "42"})

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            return await client.test_connection()

    result = run(scenario())

    assert result.ok is True
    assert result.product_total == 42
    assert result.store_url == STORE
    assert result.api_base_url == f"{STORE}/wp-json/wc/v3/"
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "GET"
    assert request.url.scheme == "https"
    assert request.url.path == "/wp-json/wc/v3/products"
    assert request.url.params["per_page"] == "1"
    assert request.headers["Authorization"] == f"Basic {BASIC_B64}"
    # credentials must never be in the URL
    assert KEY not in str(request.url) and SECRET not in str(request.url)


def test_client_is_read_only_and_only_issues_get_requests():
    methods: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        methods.add(request.method)
        return httpx.Response(200, json=[])

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            await client.test_connection()
            await client.get_products()
            await client.get_customers()
            await client.get_orders()

    run(scenario())
    assert methods == {"GET"}
    public = [n for n in dir(WooCommerceClient) if not n.startswith("_")]
    assert not any(n.startswith(("create", "update", "delete", "post", "put", "patch")) for n in public)


def test_async_context_manager_closes_http_client_and_blocks_reuse():
    client, _ = make_client(lambda request: httpx.Response(200, json=[]))

    async def scenario():
        async with client:
            await client.test_connection()
        assert client._http.is_closed
        await client.aclose()  # idempotent
        with pytest.raises(WooCommerceError):
            await client.test_connection()

    run(scenario())


# --------------------------------------------------------------------------- #
# 2. Authentication failure (and other HTTP status mapping)
# --------------------------------------------------------------------------- #


def test_authentication_failure_401():
    def handler(request):
        return httpx.Response(
            401, json={"code": "woocommerce_rest_authentication_error", "message": "Consumer key is invalid."}
        )

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            await client.test_connection()

    with pytest.raises(WooCommerceAuthenticationError) as info:
        run(scenario())
    assert info.value.status_code == 401
    assert info.value.api_error_code == "woocommerce_rest_authentication_error"
    assert "credentials" in str(info.value).lower()


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (403, WooCommercePermissionError),
        (404, WooCommerceNotFoundError),
        (400, WooCommerceAPIError),
        (500, WooCommerceServerError),
        (503, WooCommerceServerError),
    ],
)
def test_http_error_statuses_map_to_specific_exceptions(status, expected):
    async def scenario():
        client, _ = make_client(lambda request: httpx.Response(status, json={"code": "some_code"}))
        async with client:
            await client.get_products()

    with pytest.raises(expected) as info:
        run(scenario())
    assert info.value.status_code == status
    assert type(info.value) is expected


def test_404_message_mentions_permalinks_hint():
    async def scenario():
        client, _ = make_client(lambda request: httpx.Response(404, text="Not Found"))
        async with client:
            await client.test_connection()

    with pytest.raises(WooCommerceNotFoundError) as info:
        run(scenario())
    assert "permalinks" in str(info.value).lower()


# --------------------------------------------------------------------------- #
# 3. Connection failure and 4. timeout
# --------------------------------------------------------------------------- #


def test_connection_failure():
    def handler(request):
        raise httpx.ConnectError("name resolution failed", request=request)

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            await client.test_connection()

    with pytest.raises(WooCommerceConnectionError) as info:
        run(scenario())
    assert not isinstance(info.value, WooCommerceTimeoutError)
    assert "connect" in str(info.value).lower()


def test_tls_certificate_failure_gets_specific_message():
    def handler(request):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", request=request)

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            await client.test_connection()

    with pytest.raises(WooCommerceConnectionError) as info:
        run(scenario())
    assert "certificate" in str(info.value).lower()


@pytest.mark.parametrize("exc_type", [httpx.ConnectTimeout, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout])
def test_timeouts(exc_type):
    def handler(request):
        raise exc_type("timed out", request=request)

    async def scenario():
        client, _ = make_client(handler, timeout_seconds=0.5)
        async with client:
            await client.get_orders()

    with pytest.raises(WooCommerceTimeoutError) as info:
        run(scenario())
    assert isinstance(info.value, WooCommerceConnectionError)  # timeouts are a kind of connection failure


def test_timeout_is_configurable_and_validated():
    client = WooCommerceClient(STORE, KEY, SECRET, timeout_seconds=7, connect_timeout_seconds=3)
    assert client._http.timeout.read == 7
    assert client._http.timeout.connect == 3
    run(client.aclose())

    for bad in (0, -1):
        with pytest.raises(WooCommerceConfigurationError):
            WooCommerceClient(STORE, KEY, SECRET, timeout_seconds=bad)


# --------------------------------------------------------------------------- #
# 5. Rate limiting (HTTP 429)
# --------------------------------------------------------------------------- #


def test_rate_limit_retries_with_retry_after_then_raises():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "2"}, json={"code": "too_many_requests"})

    async def scenario():
        client, sleeps = make_client(handler)  # default: 2 retries
        async with client:
            try:
                await client.get_orders()
            finally:
                scenario.sleeps = sleeps

    with pytest.raises(WooCommerceRateLimitError) as info:
        run(scenario())
    assert len(calls) == 3  # 1 attempt + 2 retries
    assert scenario.sleeps == [2.0, 2.0]
    assert info.value.retry_after_seconds == 2.0
    assert info.value.status_code == 429
    assert info.value.api_error_code == "too_many_requests"


def test_rate_limit_recovers_when_store_stops_limiting():
    responses = iter([httpx.Response(429), httpx.Response(200, json=[])])

    async def scenario():
        client, sleeps = make_client(lambda request: next(responses))
        async with client:
            page = await client.get_products()
        return page, sleeps

    page, sleeps = run(scenario())
    assert page.items == []
    assert sleeps == [1.0]  # no Retry-After header -> 1s backoff for the first retry


def test_rate_limit_with_long_retry_after_fails_fast_without_sleeping():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "120"})

    async def scenario():
        client, sleeps = make_client(handler, max_retry_after_seconds=30)
        async with client:
            try:
                await client.get_products()
            finally:
                scenario.sleeps = sleeps

    with pytest.raises(WooCommerceRateLimitError) as info:
        run(scenario())
    assert len(calls) == 1
    assert scenario.sleeps == []
    assert info.value.retry_after_seconds == 120.0


def test_rate_limit_retries_can_be_disabled():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429)

    async def scenario():
        client, _ = make_client(handler, max_rate_limit_retries=0)
        async with client:
            await client.get_products()

    with pytest.raises(WooCommerceRateLimitError):
        run(scenario())
    assert len(calls) == 1


def test_parse_retry_after_variants():
    assert _parse_retry_after("5") == 5.0
    assert _parse_retry_after(" 0 ") == 0.0
    assert _parse_retry_after(None) is None
    assert _parse_retry_after("not a date") is None
    past = format_datetime(datetime.now(timezone.utc) - timedelta(hours=1), usegmt=True)
    assert _parse_retry_after(past) == 0.0
    future = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=60), usegmt=True)
    assert 0 < _parse_retry_after(future) <= 60


# --------------------------------------------------------------------------- #
# 6. Pagination
# --------------------------------------------------------------------------- #


def _paged_handler(total_items: int, *, headers: bool = True, seen: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(dict(request.url.params))
        page = int(request.url.params["page"])
        per_page = int(request.url.params["per_page"])
        ids = list(range(1, total_items + 1))[(page - 1) * per_page : page * per_page]
        response_headers = {}
        if headers:
            response_headers = {
                "X-WP-Total": str(total_items),
                "X-WP-TotalPages": str(-(-total_items // per_page)),
            }
        return httpx.Response(200, json=[{"id": i, "name": f"Product {i}"} for i in ids], headers=response_headers)

    return handler


def test_pagination_follows_headers_and_stops_at_last_page():
    seen: list[dict] = []

    async def scenario():
        client, _ = make_client(_paged_handler(5, seen=seen))
        async with client:
            return [page async for page in client.iter_product_pages(per_page=2)]

    pages = run(scenario())
    assert [[p.id for p in page.items] for page in pages] == [[1, 2], [3, 4], [5]]
    assert [page.has_next for page in pages] == [True, True, False]
    assert pages[0].total == 5 and pages[0].total_pages == 3
    assert [(s["page"], s["per_page"]) for s in seen] == [("1", "2"), ("2", "2"), ("3", "2")]  # page 4 never requested


def test_get_single_page_passes_page_and_per_page():
    seen: list[dict] = []

    async def scenario():
        client, _ = make_client(_paged_handler(5, seen=seen))
        async with client:
            return await client.get_products(page=2, per_page=2)

    page = run(scenario())
    assert [p.id for p in page.items] == [3, 4]
    assert page.page == 2 and page.per_page == 2
    assert seen == [{"page": "2", "per_page": "2"}]


def test_pagination_without_headers_stops_on_short_page():
    async def scenario():
        client, _ = make_client(_paged_handler(5, headers=False))
        async with client:
            return [page async for page in client.iter_product_pages(per_page=2)]

    pages = run(scenario())
    assert [len(page.items) for page in pages] == [2, 2, 1]
    assert pages[0].total is None and pages[0].total_pages is None


def test_pagination_without_headers_tolerates_invalid_page_number_after_exact_multiple():
    def handler(request):
        page = int(request.url.params["page"])
        if page > 2:
            return httpx.Response(400, json={"code": "rest_post_invalid_page_number", "message": "x"})
        return httpx.Response(200, json=[{"id": 2 * page - 1}, {"id": 2 * page}])

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            return [page async for page in client.iter_product_pages(per_page=2)]

    assert [len(page.items) for page in run(scenario())] == [2, 2]


def test_pagination_other_400_errors_are_not_swallowed():
    def handler(request):
        if request.url.params["page"] == "1":
            return httpx.Response(200, json=[{"id": 1}, {"id": 2}])
        return httpx.Response(400, json={"code": "rest_invalid_param"})

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            return [page async for page in client.iter_product_pages(per_page=2)]

    with pytest.raises(WooCommerceAPIError) as info:
        run(scenario())
    assert info.value.api_error_code == "rest_invalid_param"


def test_pagination_has_a_runaway_guard():
    def handler(request):
        return httpx.Response(200, json=[{"id": 1}, {"id": 2}], headers={"X-WP-TotalPages": "999999"})

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            return [page async for page in client.iter_product_pages(per_page=2, max_pages=3)]

    with pytest.raises(WooCommerceResponseError) as info:
        run(scenario())
    assert "3 pages" in str(info.value)


@pytest.mark.parametrize(("page", "per_page"), [(0, 10), (-1, 10), (1, 0), (1, MAX_PER_PAGE + 1)])
def test_pagination_arguments_are_validated_before_any_request(page, per_page):
    calls = []

    async def scenario():
        client, _ = make_client(lambda request: calls.append(request) or httpx.Response(200, json=[]))
        async with client:
            await client.get_orders(page=page, per_page=per_page)

    with pytest.raises(ValueError):
        run(scenario())
    assert calls == []


def test_per_page_maximum_is_allowed():
    async def scenario():
        client, _ = make_client(_paged_handler(0))
        async with client:
            return await client.get_customers(per_page=MAX_PER_PAGE)

    assert run(scenario()).items == []


# --------------------------------------------------------------------------- #
# 7. Invalid responses
# --------------------------------------------------------------------------- #


def test_html_response_with_200_is_reported_as_invalid_json():
    async def scenario():
        client, _ = make_client(lambda r: httpx.Response(200, text="<html><body>Blocked by firewall</body></html>"))
        async with client:
            await client.test_connection()

    with pytest.raises(WooCommerceResponseError) as info:
        run(scenario())
    assert "not valid json" in str(info.value).lower()
    assert "Blocked by firewall" not in str(info.value)  # remote text is never echoed


def test_empty_body_is_invalid():
    async def scenario():
        client, _ = make_client(lambda r: httpx.Response(200, content=b""))
        async with client:
            await client.get_products()

    with pytest.raises(WooCommerceResponseError):
        run(scenario())


@pytest.mark.parametrize("raw_body", [b'{"id": 1}', b'"text"', b"7", b"null"])
def test_collection_endpoints_require_a_json_list(raw_body):
    # raw bytes: httpx treats json=None as "no body", which would test a different path
    async def scenario():
        client, _ = make_client(
            lambda r: httpx.Response(200, content=raw_body, headers={"Content-Type": "application/json"})
        )
        async with client:
            await client.get_orders()

    with pytest.raises(WooCommerceResponseError) as info:
        run(scenario())
    assert "list" in str(info.value).lower()


def test_test_connection_rejects_non_list_probe_response():
    async def scenario():
        client, _ = make_client(lambda r: httpx.Response(200, json={"hello": "world"}))
        async with client:
            await client.test_connection()

    with pytest.raises(WooCommerceResponseError):
        run(scenario())


def test_redirects_are_not_followed_and_are_reported():
    calls = []

    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(301, headers={"Location": "https://www.shop.example.test/wp-json/wc/v3/products"})

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            await client.test_connection()

    with pytest.raises(WooCommerceResponseError) as info:
        run(scenario())
    assert info.value.status_code == 301
    assert calls == ["shop.example.test"]  # the Location host was never contacted


def test_invalid_records_are_isolated_and_never_leak_values():
    pii = "jane.doe@example.com"
    payload = [
        {"id": 7, "email": "ok@example.com", "billing": {"first_name": "Ok"}},
        {"id": "not-a-number", "email": pii, "first_name": "Jane", "billing": {"phone": "+91 99999 00000"}},
        "not even an object",
        {"id": 9, "email": pii, "is_paying_customer": {"unexpected": "shape"}},
    ]

    async def scenario():
        client, _ = make_client(lambda r: httpx.Response(200, json=payload))
        async with client:
            return await client.get_customers()

    page = run(scenario())
    assert [c.id for c in page.items] == [7]
    assert page.raw_count == 4
    assert [r.woo_id for r in page.invalid_records] == [None, None, 9]
    assert page.invalid_records[0].problems == ("id: int_parsing",)
    dumped = repr(page)
    for secret_value in (pii, "Jane", "99999", "not-a-number", "unexpected"):
        assert secret_value not in dumped


# --------------------------------------------------------------------------- #
# 8. Credential secrecy
# --------------------------------------------------------------------------- #


def test_repr_and_str_never_contain_credentials():
    client = WooCommerceClient(STORE, KEY, SECRET)
    try:
        for text in (repr(client), str(client)):
            assert_no_secrets(text)
            assert STORE in text
    finally:
        run(client.aclose())


def test_secretstr_credentials_are_accepted():
    client = WooCommerceClient(STORE, SecretStr(KEY), SecretStr(SECRET))
    assert_no_secrets(repr(client))
    run(client.aclose())


@pytest.mark.parametrize(
    "status_and_body",
    [
        (401, {"code": "woocommerce_rest_authentication_error", "message": f"Bad key {KEY} / {SECRET}"}),
        (403, {"code": "forbidden", "message": f"Authorization: Basic {BASIC_B64}"}),
        (500, {"code": KEY, "message": SECRET}),  # hostile/misbehaving server echoing secrets
        (400, {"code": "bad_request", "message": f"{SECRET}"}),
    ],
)
def test_exceptions_never_contain_credentials_even_if_the_server_echoes_them(status_and_body):
    status, body = status_and_body

    async def scenario():
        client, _ = make_client(lambda r: httpx.Response(status, json=body))
        async with client:
            await client.test_connection()

    with pytest.raises(WooCommerceAPIError) as info:
        run(scenario())
    exc = info.value
    for text in (str(exc), repr(exc), repr(exc.args), str(exc.api_error_code)):
        assert_no_secrets(text)
    if body["code"] == KEY:
        assert exc.api_error_code is None  # a code containing a secret is dropped


def test_transport_and_timeout_errors_do_not_leak_credentials():
    def handler(request):
        raise httpx.ConnectError(f"boom {KEY} {SECRET}", request=request)

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            await client.test_connection()

    with pytest.raises(WooCommerceConnectionError) as info:
        run(scenario())
    assert_no_secrets(str(info.value) + repr(info.value))
    assert info.value.__cause__ is None  # raw transport error text is not chained


def test_logs_contain_no_credentials_headers_or_customer_data(caplog):
    email = "private.person@example.com"
    scenarios = iter([
        httpx.Response(200, json=[{"id": 1, "email": email, "first_name": "Private"}], headers={"X-WP-Total": "1"}),
        httpx.Response(200, json=[{"id": "bad", "email": email, "first_name": "Private"}]),
        httpx.Response(429, headers={"Retry-After": "1"}),
        httpx.Response(200, json=[]),
        httpx.Response(401, json={"code": "woocommerce_rest_authentication_error"}),
    ])

    async def scenario():
        client, _ = make_client(lambda r: next(scenarios))
        async with client:
            await client.get_customers()      # ok
            await client.get_customers()      # invalid record -> warning
            await client.get_products()       # 429 then ok
            with pytest.raises(WooCommerceAuthenticationError):
                await client.get_orders()     # 401

    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        run(scenario())

    assert caplog.records, "expected the client to emit some log lines"
    assert_no_secrets(caplog.text)
    assert email not in caplog.text and "Private" not in caplog.text


def test_failure_logs_contain_only_exception_type_names(caplog):
    def handler(request):
        raise httpx.ConnectError(f"internal detail {SECRET}", request=request)

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            with pytest.raises(WooCommerceConnectionError):
                await client.get_products()

    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        run(scenario())
    assert "ConnectError" in caplog.text
    assert_no_secrets(caplog.text)
    assert "internal detail" not in caplog.text


def test_query_values_are_not_logged(caplog):
    async def scenario():
        client, _ = make_client(lambda r: httpx.Response(200, json=[]))
        async with client:
            await client.get_customers(role="customer")

    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        run(scenario())
    assert "customer" not in caplog.text.replace("customers", "")  # endpoint name only, no query values


# --------------------------------------------------------------------------- #
# Configuration and URL validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://shop.example.test", "https://shop.example.test"),
        ("  https://Shop.Example.TEST/  ", "https://shop.example.test"),
        ("https://example.test/shop/", "https://example.test/shop"),
        ("https://example.test:8443", "https://example.test:8443"),
        ("HTTPS://example.test", "https://example.test"),
    ],
)
def test_normalize_store_url_accepts_and_normalises(raw, expected):
    assert normalize_store_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "http://shop.example.test",                       # plain HTTP
        "ftp://shop.example.test",
        "shop.example.test",                               # no scheme
        "https://",
        "https://ck_user:cs_pass@shop.example.test",       # embedded credentials
        "https://shop.example.test?consumer_key=abc",      # query string
        "https://shop.example.test#frag",
        "https://shop.example.test/wp-json/wc/v3",         # API URL, not site URL
        "https://shop .example.test",
        "https://shop.example.test:notaport",
    ],
)
def test_normalize_store_url_rejects_unsafe_or_wrong_urls(raw):
    with pytest.raises(WooCommerceConfigurationError):
        normalize_store_url(raw)


def test_url_validation_errors_do_not_echo_the_value():
    with pytest.raises(WooCommerceConfigurationError) as info:
        WooCommerceClient("https://leaked_user:leaked_pass@shop.example.test", KEY, SECRET)
    assert "leaked_user" not in str(info.value) and "leaked_pass" not in str(info.value)

    with pytest.raises(WooCommerceConfigurationError) as info:
        WooCommerceClient("http://shop.example.test", KEY, SECRET)
    assert "https" in str(info.value)


@pytest.mark.parametrize(("key", "secret"), [("", SECRET), (KEY, ""), ("  ", SECRET), (KEY, "has space"), (None, SECRET)])
def test_missing_or_malformed_credentials_are_rejected_without_echo(key, secret):
    with pytest.raises(WooCommerceConfigurationError) as info:
        WooCommerceClient(STORE, key, secret)
    assert "has space" not in str(info.value)


def test_credentials_with_trailing_newline_are_tolerated():
    client = WooCommerceClient(STORE, KEY + "\n", SECRET + "\n")
    run(client.aclose())


def test_from_settings_reads_attributes_and_requires_all_three():
    settings = SimpleNamespace(
        WOOCOMMERCE_STORE_URL=STORE,
        WOOCOMMERCE_CONSUMER_KEY=SecretStr(KEY),
        WOOCOMMERCE_CONSUMER_SECRET=SecretStr(SECRET),
        WOOCOMMERCE_TIMEOUT_SECONDS=12,
    )
    client = WooCommerceClient.from_settings(settings)
    assert client.store_url == STORE and client._http.timeout.read == 12
    assert_no_secrets(repr(client))
    run(client.aclose())

    incomplete = SimpleNamespace(WOOCOMMERCE_STORE_URL=STORE, WOOCOMMERCE_CONSUMER_KEY=None, WOOCOMMERCE_CONSUMER_SECRET=None)
    with pytest.raises(WooCommerceConfigurationError) as info:
        WooCommerceClient.from_settings(incomplete)
    assert "WOOCOMMERCE_CONSUMER_KEY" in str(info.value)  # names only, never values


# --------------------------------------------------------------------------- #
# Query parameters
# --------------------------------------------------------------------------- #


def test_orders_query_parameters_are_serialised_as_utc():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=[])

    ist = timezone(timedelta(hours=5, minutes=30))

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            await client.get_orders(
                status=["processing", "completed"],
                modified_after=datetime(2026, 11, 20, 10, 0, tzinfo=ist),
                order="asc", orderby="id",
            )

    run(scenario())
    params = seen[0].url.params
    assert params["modified_after"] == "2026-11-20T04:30:00"
    assert params["dates_are_gmt"] == "true"
    assert params["status"] == "processing,completed"
    assert params["order"] == "asc" and params["orderby"] == "id"


def test_naive_modified_after_is_rejected():
    async def scenario():
        client, _ = make_client(lambda r: httpx.Response(200, json=[]))
        async with client:
            await client.get_products(modified_after=datetime(2026, 11, 20, 10, 0))

    with pytest.raises(ValueError, match="timezone-aware"):
        run(scenario())


@pytest.mark.parametrize(
    "kwargs",
    [{"orderby": "date; DROP TABLE"}, {"order": "sideways"}, {"status": "Bad Status"}, {"status": []}],
)
def test_filter_values_are_validated(kwargs):
    async def scenario():
        client, _ = make_client(lambda r: httpx.Response(200, json=[]))
        async with client:
            await client.get_orders(**kwargs)

    with pytest.raises(ValueError):
        run(scenario())


def test_customers_have_no_modified_after_filter():
    """The v3 customers endpoint cannot filter by modification date; the API must not pretend otherwise."""

    async def scenario():
        client, _ = make_client(lambda r: httpx.Response(200, json=[]))
        async with client:
            await client.get_customers(modified_after=datetime.now(timezone.utc))  # type: ignore[call-arg]

    with pytest.raises(TypeError):
        run(scenario())


# --------------------------------------------------------------------------- #
# Store information
# --------------------------------------------------------------------------- #


def test_store_info_calls_public_index_without_credentials_and_reads_currency():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/wp-json/":
            return httpx.Response(200, json={
                "name": "Goa Pantry", "description": "Local goods", "url": STORE,
                "gmt_offset": "5.5", "timezone_string": "Asia/Kolkata",
                "namespaces": ["wp/v2", "wc/v3"],
            })
        assert request.url.path == "/wp-json/wc/v3/settings/general/woocommerce_currency"
        return httpx.Response(200, json={"id": "woocommerce_currency", "value": "inr"})

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            return await client.get_store_info()

    info = run(scenario())
    assert (info.name, info.timezone_string, info.gmt_offset_hours) == ("Goa Pantry", "Asia/Kolkata", 5.5)
    assert info.currency == "INR"
    assert info.wc_rest_api_available is True
    index_request, settings_request = seen
    assert "authorization" not in index_request.headers        # public endpoint: no credentials sent
    assert settings_request.headers["Authorization"] == f"Basic {BASIC_B64}"


def test_store_info_degrades_when_parts_are_unsupported():
    def handler(request):
        if request.url.path == "/wp-json/":
            return httpx.Response(404)
        return httpx.Response(403, json={"code": "woocommerce_rest_cannot_view"})

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            return await client.get_store_info()

    info = run(scenario())
    assert info.store_url == STORE
    assert info.name is None and info.currency is None and info.wc_rest_api_available is None


def test_store_info_still_raises_for_bad_credentials():
    def handler(request):
        if request.url.path == "/wp-json/":
            return httpx.Response(200, json={"name": "x", "namespaces": ["wc/v3"]})
        return httpx.Response(401, json={"code": "woocommerce_rest_authentication_error"})

    async def scenario():
        client, _ = make_client(handler)
        async with client:
            await client.get_store_info()

    with pytest.raises(WooCommerceAuthenticationError):
        run(scenario())


# --------------------------------------------------------------------------- #
# Exception hierarchy
# --------------------------------------------------------------------------- #


def test_exception_hierarchy_supports_coarse_and_fine_handling():
    assert issubclass(WooCommerceTimeoutError, WooCommerceConnectionError)
    for cls in (WooCommerceAuthenticationError, WooCommercePermissionError, WooCommerceNotFoundError,
                WooCommerceRateLimitError, WooCommerceServerError):
        assert issubclass(cls, WooCommerceAPIError)
    for cls in (WooCommerceConfigurationError, WooCommerceConnectionError, WooCommerceAPIError, WooCommerceResponseError):
        assert issubclass(cls, WooCommerceError)