"""Tests for the WooCommerce payload models (pure parsing, no HTTP)."""

from datetime import timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.integrations.woocommerce.schemas import (
    WooCustomer,
    WooOrder,
    WooPage,
    WooProduct,
    WooSiteIndex,
)

ORDER_PAYLOAD = {
    "id": 5005,
    "number": "5005",
    "status": "completed",
    "currency": "INR",
    "customer_id": 0,
    "total": "1300.00",
    "total_tax": "",
    "shipping_total": "0.00",
    "discount_total": "0.00",
    "payment_method": "razorpay",
    "billing": {"first_name": "Asha", "last_name": "Verma", "email": "asha@example.com", "phone": ""},
    "shipping": None,
    "line_items": [
        {
            "id": 9006, "name": "Organic Cashew 500g", "product_id": 101, "variation_id": 0,
            "quantity": 2, "sku": "CASH-500", "price": 650, "subtotal": "1300.00",
            "total": "1300.00", "total_tax": "0.00", "some_plugin_field": {"ignored": True},
        }
    ],
    "refunds": [{"id": 77, "reason": "damaged", "total": "-650.00"}],
    "date_created_gmt": "2026-11-02T07:45:00",
    "date_modified_gmt": "2026-11-02T08:00:00Z",
    "date_paid_gmt": None,
    "date_completed_gmt": "",
}


def test_order_parsing_handles_woocommerce_quirks():
    order = WooOrder.model_validate(ORDER_PAYLOAD)

    assert order.id == 5005 and order.customer_id == 0  # 0 = guest; mapping is the sync layer's job
    assert order.total == Decimal("1300.00") and isinstance(order.total, Decimal)
    assert order.total_tax == Decimal("0")                # blank string -> 0
    assert order.billing.phone is None                    # blank -> None
    assert order.shipping.first_name is None              # null block -> empty address
    item = order.line_items[0]
    assert item.price == Decimal("650") and isinstance(item.price, Decimal)  # JSON number -> Decimal
    assert item.variation_id == 0
    assert order.refunds[0].total == Decimal("-650.00")
    assert order.refunded_total == Decimal("650.00")      # positive magnitude
    assert order.date_paid_gmt is None and order.date_completed_gmt is None


def test_gmt_timestamps_without_offset_are_utc():
    order = WooOrder.model_validate(ORDER_PAYLOAD)
    assert order.date_created_gmt.isoformat() == "2026-11-02T07:45:00+00:00"
    assert order.date_modified_gmt.tzinfo == timezone.utc


def test_refunded_total_sums_multiple_partial_refunds():
    payload = {**ORDER_PAYLOAD, "refunds": [{"id": 1, "total": "-100.00"}, {"id": 2, "total": "-50.50"}]}
    assert WooOrder.model_validate(payload).refunded_total == Decimal("150.50")
    assert WooOrder.model_validate({**ORDER_PAYLOAD, "refunds": []}).refunded_total == Decimal("0")


@pytest.mark.parametrize(
    "override",
    [
        {"total": "NaN"},
        {"total": "Infinity"},
        {"total": "not money"},
        {"id": "abc"},
        {"id": 0},
        {"date_created_gmt": "garbage"},
        {"customer_id": -3},
    ],
)
def test_invalid_order_values_are_rejected(override):
    with pytest.raises(ValidationError):
        WooOrder.model_validate({**ORDER_PAYLOAD, **override})


def test_product_blank_prices_become_none_and_unknown_fields_are_ignored():
    product = WooProduct.model_validate(
        {"id": 101, "name": "Cashew", "price": "", "regular_price": "650.00", "sale_price": None,
         "categories": None, "stock_quantity": None, "yoast_head": "<big blob>"}
    )
    assert product.price is None and product.sale_price is None
    assert product.regular_price == Decimal("650.00")
    assert product.categories == [] and product.images == []
    assert not hasattr(product, "yoast_head")


def test_models_are_immutable():
    product = WooProduct.model_validate({"id": 1, "name": "x"})
    with pytest.raises(ValidationError):
        product.name = "changed"  # type: ignore[misc]


def test_customer_and_order_repr_do_not_expose_personal_data():
    customer = WooCustomer.model_validate({
        "id": 12, "email": "asha@example.com", "first_name": "Asha", "last_name": "Verma",
        "billing": {"phone": "+91 99999 00000", "city": "Mumbai"},
    })
    order = WooOrder.model_validate(ORDER_PAYLOAD)
    for text in (repr(customer), str(customer), repr(order), str(order)):
        for private in ("asha", "Asha", "Verma", "99999", "Mumbai"):
            assert private not in text
    assert "id=12" in repr(customer)


def test_customer_without_email_is_valid_and_blank_becomes_none():
    customer = WooCustomer.model_validate({"id": 1, "email": "", "billing": None})
    assert customer.email is None and customer.billing.email is None


def test_site_index_parses_offset_string_and_namespaces():
    index = WooSiteIndex.model_validate(
        {"name": "Shop", "gmt_offset": "5.5", "timezone_string": "", "namespaces": ["wp/v2", "wc/v3"], "x": 1}
    )
    assert index.gmt_offset == 5.5 and index.timezone_string is None
    assert "wc/v3" in index.namespaces
    assert WooSiteIndex.model_validate({"gmt_offset": ""}).gmt_offset is None


@pytest.mark.parametrize(
    ("page", "per_page", "total_pages", "raw_count", "expected"),
    [
        (1, 100, 3, 100, True),     # header says more pages
        (3, 100, 3, 100, False),    # last page by header, even though full
        (1, 100, None, 100, True),  # no header, full page
        (1, 100, None, 40, False),  # no header, short page
        (1, 100, 5, 0, False),      # empty page never continues
    ],
)
def test_page_has_next(page, per_page, total_pages, raw_count, expected):
    result = WooPage(items=[], page=page, per_page=per_page, total_pages=total_pages, raw_count=raw_count)
    assert result.has_next is expected