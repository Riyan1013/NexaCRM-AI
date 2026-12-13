
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from pydantic import ValidationError

from app.schemas.ai_segments import (
    CustomerProfileMetricsOut,
    CustomerProfileOut,
    CustomerSegmentOut,
    CustomerSegmentPage,
    RfmScoreOut,
    SegmentMetricsOut,
)
from app.schemas.analytics import CustomerMetricsOut
from app.schemas.pagination import MAX_PAGE_SIZE, Page
from app.services.ai.constants import (
    AT_RISK_REASON_CODES,
    CUSTOMER_FLAGS,
    LIFECYCLE_STATUSES,
    RISK_LEVELS,
)
from app.services.ai.segmentation import (
    CurrencyMetrics,
    CustomerMetrics,
    segment_customers,
)

AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)
CUSTOMER_ID = UUID("11111111-1111-4111-8111-111111111111")

# The representative list item of plan Section 8.2, with concrete values.
REPRESENTATIVE_ITEM = {
    "customer_id": "11111111-1111-4111-8111-111111111111",
    "customer_type": "registered",
    "first_name": "Priya",
    "last_name": "Sharma",
    "country": "IN",
    "email_opt_out": False,
    "lifecycle_status": "inactive",
    "flags": ["returning", "at_risk"],
    "at_risk_reasons": ["lapsing_loyal"],
    "risk_level": "medium",
    "rfm": {
        "r": 3,
        "f": 3,
        "m": 3,
        "score": "R3F3M3",
        "total": 9,
        "m_low_confidence": False,
    },
    "metrics": {
        "currency": "INR",
        "net_orders": 3,
        "gross_sales": "4500.0000",
        "refunded_amount": "0.0000",
        "net_revenue": "4500.0000",
        "days_since_last_order": 51,
        "avg_days_between_orders": "50.5",
    },
}


def valid_rfm(**overrides) -> dict:
    """A valid RFM payload; keyword arguments replace individual fields."""
    payload = {
        "r": 3,
        "f": 3,
        "m": 3,
        "score": "R3F3M3",
        "total": 9,
        "m_low_confidence": False,
    }
    payload.update(overrides)
    return payload


def valid_metrics(**overrides) -> dict:
    """A valid metrics payload; keyword arguments replace individual fields."""
    payload = {
        "currency": "INR",
        "net_orders": 3,
        "gross_sales": "4500.0000",
        "refunded_amount": "0.0000",
        "net_revenue": "4500.0000",
        "days_since_last_order": 51,
        "avg_days_between_orders": "50.5",
    }
    payload.update(overrides)
    return payload


def valid_item(**overrides) -> dict:
    """The Section 8.2 representative item; overrides replace sub-payloads."""
    payload = {
        "customer_id": str(CUSTOMER_ID),
        "customer_type": "registered",
        "first_name": "Priya",
        "last_name": "Sharma",
        "country": "IN",
        "email_opt_out": False,
        "lifecycle_status": "inactive",
        "flags": ["returning", "at_risk"],
        "at_risk_reasons": ["lapsing_loyal"],
        "risk_level": "medium",
        "rfm": valid_rfm(),
        "metrics": valid_metrics(),
    }
    payload.update(overrides)
    return payload


def at(year: int, month: int, day: int) -> datetime:
    """Midnight UTC on the given date."""
    return datetime(year, month, day, tzinfo=timezone.utc)


def inr_row(
    *,
    sales_order_count: int = 1,
    gross: str = "1000.0000",
    refunded: str = "0.0000",
    net: str | None = None,
    fully_refunded: int = 0,
    partially_refunded: int = 0,
    cancelled: int = 0,
    first: datetime | None = None,
    last: datetime | None = None,
) -> CurrencyMetrics:
    """One INR ``v_customer_metrics`` row as the repository returns it."""
    return CurrencyMetrics(
        currency="INR",
        sales_order_count=sales_order_count,
        gross_sales=Decimal(gross),
        refunded_amount=Decimal(refunded),
        net_revenue=Decimal(net if net is not None else gross)
        - Decimal(refunded),
        fully_refunded_order_count=fully_refunded,
        partially_refunded_order_count=partially_refunded,
        cancelled_order_count=cancelled,
        first_order_at=first,
        last_order_at=last,
    )


def segment_to_item(segment, **profile_fields) -> CustomerSegmentOut:
    """Map one engine ``CustomerSegment`` to the list item response model.

    This is the mapping the future API layer will perform; the profile
    keyword arguments are the contract fields the repository does not
    supply yet, so they default to ``None`` (see the module docstring of
    ``app.schemas.ai_segments``).
    """
    return CustomerSegmentOut(
        customer_id=segment.customer_id,
        customer_type=segment.customer_type,
        first_name=profile_fields.get("first_name"),
        last_name=profile_fields.get("last_name"),
        country=profile_fields.get("country"),
        email_opt_out=profile_fields.get("email_opt_out"),
        lifecycle_status=segment.lifecycle_status,
        flags=list(segment.flags),
        at_risk_reasons=list(segment.at_risk_reasons),
        risk_level=segment.risk_level,
        rfm=RfmScoreOut(
            r=segment.rfm.recency,
            f=segment.rfm.frequency,
            m=segment.rfm.monetary,
            score=segment.rfm.score,
            total=segment.rfm.total,
            m_low_confidence=segment.rfm.m_low_confidence,
        ),
        metrics=SegmentMetricsOut(
            currency=segment.primary_currency,
            net_orders=segment.net_orders,
            gross_sales=segment.gross_sales,
            refunded_amount=segment.refunded_amount,
            net_revenue=segment.net_revenue,
            days_since_last_order=segment.days_since_last_order,
            avg_days_between_orders=segment.avg_days_between_orders,
        ),
    )


def segment_to_profile(segment, **profile_fields) -> CustomerProfileOut:
    """Map one engine ``CustomerSegment`` to the profile response model."""
    return CustomerProfileOut(
        customer_id=segment.customer_id,
        customer_type=segment.customer_type,
        first_name=profile_fields.get("first_name"),
        last_name=profile_fields.get("last_name"),
        country=profile_fields.get("country"),
        email_opt_out=profile_fields.get("email_opt_out"),
        lifecycle_status=segment.lifecycle_status,
        flags=list(segment.flags),
        at_risk_reasons=list(segment.at_risk_reasons),
        risk_level=segment.risk_level,
        rfm=RfmScoreOut(
            r=segment.rfm.recency,
            f=segment.rfm.frequency,
            m=segment.rfm.monetary,
            score=segment.rfm.score,
            total=segment.rfm.total,
            m_low_confidence=segment.rfm.m_low_confidence,
        ),
        as_of=segment.as_of,
        metrics=CustomerProfileMetricsOut(
            currency=segment.primary_currency,
            net_orders=segment.net_orders,
            gross_sales=segment.gross_sales,
            refunded_amount=segment.refunded_amount,
            net_revenue=segment.net_revenue,
            days_since_last_order=segment.days_since_last_order,
            avg_days_between_orders=segment.avg_days_between_orders,
            sales_order_count=segment.sales_order_count,
            first_order_at=segment.first_order_at,
            last_order_at=segment.last_order_at,
            refund_rate=segment.refund_rate,
            cancelled_order_count=segment.cancelled_order_count,
            fully_refunded_order_count=segment.fully_refunded_order_count,
            partially_refunded_order_count=(
                segment.partially_refunded_order_count
            ),
        ),
        data_warnings=list(segment.data_warnings),
    )


class TestRfmScoreSchema(unittest.TestCase):
    """RFM model: valid scores, permitted range, nullability."""

    def test_valid_rfm_score(self) -> None:
        model = RfmScoreOut(**valid_rfm())
        self.assertEqual(model.r, 3)
        self.assertEqual(model.f, 3)
        self.assertEqual(model.m, 3)
        self.assertEqual(model.score, "R3F3M3")
        self.assertEqual(model.total, 9)
        self.assertFalse(model.m_low_confidence)

    def test_boundary_scores_one_and_five_are_valid(self) -> None:
        model = RfmScoreOut(
            r=1, f=1, m=5, score="R1F1M5", total=7, m_low_confidence=True
        )
        self.assertEqual((model.r, model.f, model.m), (1, 1, 5))

    def test_recency_outside_permitted_range_is_rejected(self) -> None:
        for value in (0, 6, -1, 99):
            with self.assertRaises(ValidationError):
                RfmScoreOut(**valid_rfm(r=value))

    def test_frequency_outside_permitted_range_is_rejected(self) -> None:
        for value in (0, 6, -2):
            with self.assertRaises(ValidationError):
                RfmScoreOut(**valid_rfm(f=value))

    def test_monetary_outside_permitted_range_is_rejected(self) -> None:
        for value in (0, 6, -3):
            with self.assertRaises(ValidationError):
                RfmScoreOut(**valid_rfm(m=value))

    def test_total_outside_permitted_range_is_rejected(self) -> None:
        for value in (2, 16, -9):
            with self.assertRaises(ValidationError):
                RfmScoreOut(**valid_rfm(total=value))

    def test_non_integer_scores_are_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            RfmScoreOut(**valid_rfm(r="three"))
        with self.assertRaises(ValidationError):
            RfmScoreOut(**valid_rfm(f=2.5))
        with self.assertRaises(ValidationError):
            RfmScoreOut(**valid_rfm(m="high"))

    def test_monetary_score_may_be_null(self) -> None:
        model = RfmScoreOut(
            r=4, f=2, m=None, score=None, total=None, m_low_confidence=False
        )
        self.assertIsNone(model.m)
        self.assertIsNone(model.score)
        self.assertIsNone(model.total)

    def test_inconsistent_rfm_score_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            RfmScoreOut(**valid_rfm(score="R4F3M3"))

    def test_inconsistent_rfm_total_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            RfmScoreOut(**valid_rfm(total=10))

    def test_null_monetary_score_requires_null_derived_values(self) -> None:
        with self.assertRaises(ValidationError):
            RfmScoreOut(
                **valid_rfm(m=None, score="R3F3M3", total=9)
            )

    def test_unscored_customer_has_all_components_null(self) -> None:
        model = RfmScoreOut(
            r=None, f=None, m=None, score=None, total=None,
            m_low_confidence=False,
        )
        self.assertIsNone(model.r)
        self.assertIsNone(model.f)
        self.assertIsNone(model.m)

    def test_all_fields_are_required(self) -> None:
        for missing in ("r", "f", "m", "score", "total", "m_low_confidence"):
            payload = valid_rfm()
            del payload[missing]
            with self.assertRaises(ValidationError):
                RfmScoreOut(**payload)


class TestSegmentMetricsSchema(unittest.TestCase):
    """Segment metrics model: Decimal money and count constraints."""

    def test_valid_metrics(self) -> None:
        model = SegmentMetricsOut(**valid_metrics())
        self.assertEqual(model.currency, "INR")
        self.assertEqual(model.net_orders, 3)
        self.assertEqual(model.gross_sales, Decimal("4500.0000"))
        self.assertEqual(model.days_since_last_order, 51)

    def test_monetary_values_are_decimal_not_float(self) -> None:
        model = SegmentMetricsOut(**valid_metrics())
        for name in (
            "gross_sales",
            "refunded_amount",
            "net_revenue",
            "avg_days_between_orders",
        ):
            value = getattr(model, name)
            self.assertIsInstance(value, Decimal, name)

    def test_decimal_scale_is_preserved(self) -> None:
        model = SegmentMetricsOut(**valid_metrics())
        self.assertEqual(model.gross_sales.as_tuple().exponent, -4)
        self.assertEqual(str(model.gross_sales), "4500.0000")

    def test_non_finite_monetary_values_are_rejected(self) -> None:
        for field in (
            "gross_sales",
            "refunded_amount",
            "net_revenue",
            "avg_days_between_orders",
        ):
            for raw in (
                Decimal("NaN"),
                Decimal("Infinity"),
                Decimal("-Infinity"),
                Decimal("sNaN"),
                "NaN",
                "Infinity",
                "-Infinity",
                float("nan"),
                float("inf"),
            ):
                with self.assertRaises(
                    ValidationError,
                    msg=f"{field}={raw!r} must be rejected",
                ):
                    SegmentMetricsOut(**valid_metrics(**{field: raw}))

    def test_negative_monetary_values_are_rejected(self) -> None:
        for field in (
            "gross_sales",
            "refunded_amount",
            "net_revenue",
            "avg_days_between_orders",
        ):
            for raw in (Decimal("-1"), "-0.01", -5):
                with self.assertRaises(
                    ValidationError,
                    msg=f"{field}={raw!r} must be rejected",
                ):
                    SegmentMetricsOut(**valid_metrics(**{field: raw}))

    def test_invalid_counts_are_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            SegmentMetricsOut(**valid_metrics(net_orders=-1))
        with self.assertRaises(ValidationError):
            SegmentMetricsOut(**valid_metrics(net_orders=1.5))
        with self.assertRaises(ValidationError):
            SegmentMetricsOut(
                **valid_metrics(days_since_last_order=-1)
            )

    def test_nullable_fields_accept_none(self) -> None:
        model = SegmentMetricsOut(
            currency=None,
            net_orders=0,
            gross_sales=None,
            refunded_amount=None,
            net_revenue=None,
            days_since_last_order=None,
            avg_days_between_orders=None,
        )
        self.assertIsNone(model.currency)
        self.assertIsNone(model.gross_sales)
        self.assertIsNone(model.days_since_last_order)
        self.assertEqual(model.net_orders, 0)

    def test_all_fields_are_required(self) -> None:
        for missing in (
            "currency",
            "net_orders",
            "gross_sales",
            "refunded_amount",
            "net_revenue",
            "days_since_last_order",
            "avg_days_between_orders",
        ):
            payload = valid_metrics()
            del payload[missing]
            with self.assertRaises(ValidationError):
                SegmentMetricsOut(**payload)


class TestCustomerSegmentSchema(unittest.TestCase):
    """The Section 8.2 list item: UUID, contract fields, nesting."""

    def test_representative_contract_example_is_valid(self) -> None:
        model = CustomerSegmentOut(**REPRESENTATIVE_ITEM)
        self.assertEqual(model.customer_id, CUSTOMER_ID)
        self.assertIsInstance(model.customer_id, UUID)
        self.assertEqual(model.customer_type, "registered")
        self.assertEqual(model.first_name, "Priya")
        self.assertEqual(model.country, "IN")
        self.assertFalse(model.email_opt_out)
        self.assertEqual(model.lifecycle_status, "inactive")
        self.assertEqual(model.flags, ["returning", "at_risk"])
        self.assertEqual(model.at_risk_reasons, ["lapsing_loyal"])
        self.assertEqual(model.risk_level, "medium")
        self.assertEqual(model.rfm.score, "R3F3M3")
        self.assertEqual(model.metrics.net_orders, 3)
        self.assertEqual(model.metrics.gross_sales, Decimal("4500.0000"))
        self.assertEqual(model.metrics.days_since_last_order, 51)

    def test_customer_id_accepts_uuid_instance_and_valid_string(self) -> None:
        for raw in (CUSTOMER_ID, str(CUSTOMER_ID)):
            model = CustomerSegmentOut(**valid_item(customer_id=raw))
            self.assertEqual(model.customer_id, CUSTOMER_ID)

    def test_customer_id_must_be_a_valid_uuid(self) -> None:
        for raw in ("not-a-uuid", "123", 123, "11111111-1111-4111-8111"):
            with self.assertRaises(ValidationError):
                CustomerSegmentOut(**valid_item(customer_id=raw))

    def test_customer_id_is_required(self) -> None:
        payload = valid_item()
        del payload["customer_id"]
        with self.assertRaises(ValidationError):
            CustomerSegmentOut(**payload)

    def test_null_interim_profile_fields_are_accepted(self) -> None:
        payload = valid_item(
            first_name=None, last_name=None, country=None, email_opt_out=None
        )
        model = CustomerSegmentOut(**payload)
        self.assertIsNone(model.first_name)
        self.assertIsNone(model.last_name)
        self.assertIsNone(model.country)
        self.assertIsNone(model.email_opt_out)

    def test_profile_contract_fields_are_required_not_silently_dropped(
        self,
    ) -> None:
        for missing in ("first_name", "last_name", "country", "email_opt_out"):
            payload = valid_item()
            del payload[missing]
            with self.assertRaises(ValidationError):
                CustomerSegmentOut(**payload)

    def test_nullable_customer_type_and_risk_level(self) -> None:
        model = CustomerSegmentOut(
            **valid_item(customer_type=None, risk_level=None)
        )
        self.assertIsNone(model.customer_type)
        self.assertIsNone(model.risk_level)

    def test_flags_and_reasons_accept_tuples_and_empty_lists(self) -> None:
        model = CustomerSegmentOut(
            **valid_item(flags=(), at_risk_reasons=[])
        )
        self.assertEqual(model.flags, [])
        self.assertEqual(model.at_risk_reasons, [])

    def test_nested_models_are_required(self) -> None:
        for missing in ("rfm", "metrics"):
            payload = valid_item()
            del payload[missing]
            with self.assertRaises(ValidationError):
                CustomerSegmentOut(**payload)

    def test_invalid_nested_rfm_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            CustomerSegmentOut(**valid_item(rfm=valid_rfm(r=9)))

    def test_invalid_nested_metrics_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            CustomerSegmentOut(
                **valid_item(metrics=valid_metrics(net_orders=-1))
            )


class TestSegmentEnumValidation(unittest.TestCase):
    """Every constants value is accepted; every other value is rejected."""

    def test_all_lifecycle_statuses_are_accepted(self) -> None:
        for status in LIFECYCLE_STATUSES:
            model = CustomerSegmentOut(**valid_item(lifecycle_status=status))
            self.assertEqual(model.lifecycle_status, status)

    def test_all_flags_are_accepted(self) -> None:
        model = CustomerSegmentOut(**valid_item(flags=list(CUSTOMER_FLAGS)))
        self.assertEqual(model.flags, list(CUSTOMER_FLAGS))

    def test_all_at_risk_reasons_are_accepted(self) -> None:
        model = CustomerSegmentOut(
            **valid_item(at_risk_reasons=list(AT_RISK_REASON_CODES))
        )
        self.assertEqual(model.at_risk_reasons, list(AT_RISK_REASON_CODES))

    def test_all_risk_levels_are_accepted(self) -> None:
        for level in RISK_LEVELS:
            model = CustomerSegmentOut(**valid_item(risk_level=level))
            self.assertEqual(model.risk_level, level)

    def test_all_customer_types_are_accepted(self) -> None:
        for customer_type in ("registered", "guest"):
            model = CustomerSegmentOut(
                **valid_item(customer_type=customer_type)
            )
            self.assertEqual(model.customer_type, customer_type)

    def test_invalid_lifecycle_status_is_rejected(self) -> None:
        for raw in ("bogus", "Active", "active ", "", None):
            with self.assertRaises(ValidationError):
                CustomerSegmentOut(**valid_item(lifecycle_status=raw))

    def test_invalid_flag_is_rejected(self) -> None:
        for raw in ("bogus", "at risk", "AT_RISK"):
            with self.assertRaises(ValidationError):
                CustomerSegmentOut(
                    **valid_item(flags=["returning", raw])
                )

    def test_invalid_at_risk_reason_is_rejected(self) -> None:
        for raw in ("bogus", "churn predicted", "LAPSING_LOYAL"):
            with self.assertRaises(ValidationError):
                CustomerSegmentOut(**valid_item(at_risk_reasons=[raw]))

    def test_invalid_risk_level_is_rejected(self) -> None:
        for raw in ("low", "critical", "medium ", "HIGH"):
            with self.assertRaises(ValidationError):
                CustomerSegmentOut(**valid_item(risk_level=raw))

    def test_invalid_customer_type_is_rejected(self) -> None:
        for raw in ("unknown", "Registered", "lead", 1):
            with self.assertRaises(ValidationError):
                CustomerSegmentOut(**valid_item(customer_type=raw))


class TestPrivacyGuarantees(unittest.TestCase):
    """Responses never contain email addresses or phone numbers."""

    ALL_MODELS = (
        RfmScoreOut,
        SegmentMetricsOut,
        CustomerSegmentOut,
        CustomerProfileMetricsOut,
        CustomerProfileOut,
    )

    FORBIDDEN_FIELD_NAMES = frozenset(
        {"email", "phone", "email_address", "phone_number", "emails",
         "phones", "billing_email", "billing_phone", "email_normalized"}
    )

    def test_no_email_or_phone_fields_in_any_model(self) -> None:
        for model in self.ALL_MODELS:
            for name in model.model_fields:
                self.assertNotIn(
                    name,
                    self.FORBIDDEN_FIELD_NAMES,
                    f"{model.__name__}.{name} must not exist",
                )

    def test_segment_item_field_set_matches_the_contract(self) -> None:
        self.assertEqual(
            set(CustomerSegmentOut.model_fields),
            {
                "customer_id",
                "customer_type",
                "first_name",
                "last_name",
                "country",
                "email_opt_out",
                "lifecycle_status",
                "flags",
                "at_risk_reasons",
                "risk_level",
                "rfm",
                "metrics",
            },
        )

    def test_serialized_item_has_no_email_or_phone_keys(self) -> None:
        model = CustomerSegmentOut(**REPRESENTATIVE_ITEM)

        def walk(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    self.assertNotIn(key, self.FORBIDDEN_FIELD_NAMES)
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)

        walk(model.model_dump(mode="json"))
        walk(model.model_dump())

    def test_email_opt_out_is_a_consent_flag_not_an_address(self) -> None:
        model = CustomerSegmentOut(**REPRESENTATIVE_ITEM)
        self.assertIsInstance(model.email_opt_out, bool)


class TestPaginationEnvelope(unittest.TestCase):
    """Paginated response structure and shared page bounds."""

    def test_page_envelope_structure(self) -> None:
        items = [valid_item(), valid_item()]
        page = CustomerSegmentPage.create(
            items=items, page=2, page_size=20, total_records=41
        )
        self.assertEqual(len(page.items), 2)
        self.assertEqual(page.page, 2)
        self.assertEqual(page.page_size, 20)
        self.assertEqual(page.total_records, 41)
        self.assertEqual(page.total_pages, 3)  # ceil(41 / 20)

    def test_page_alias_is_the_shared_page_generic(self) -> None:
        self.assertTrue(issubclass(CustomerSegmentPage, Page))
        page = CustomerSegmentPage.create(
            items=[], page=1, page_size=20, total_records=0
        )
        self.assertIsInstance(page, Page)
        self.assertEqual(page.total_pages, 0)

    def test_page_items_are_validated(self) -> None:
        with self.assertRaises(ValidationError):
            CustomerSegmentPage.create(
                items=[valid_item(customer_id="not-a-uuid")],
                page=1,
                page_size=20,
                total_records=1,
            )

    def test_page_bounds_are_enforced(self) -> None:
        items = [valid_item()]
        for kwargs in (
            {"page": 0, "page_size": 20, "total_records": 1},
            {"page": 1, "page_size": 0, "total_records": 1},
            {"page": 1, "page_size": MAX_PAGE_SIZE + 1, "total_records": 1},
            {"page": 1, "page_size": 20, "total_records": -1},
            {"page": -1, "page_size": 20, "total_records": 1},
        ):
            with self.assertRaises(ValidationError):
                CustomerSegmentPage(
                    items=items, **kwargs
                )

    def test_empty_page_out_of_range(self) -> None:
        page = CustomerSegmentPage.create(
            items=[], page=99, page_size=20, total_records=0
        )
        self.assertEqual(page.items, [])
        self.assertEqual(page.total_pages, 0)


class TestDecimalSerialization(unittest.TestCase):
    """Decimal serialization follows the existing project convention."""

    def test_json_serialization_matches_existing_analytics_models(self) -> None:
        # The same Decimal value through the new segment item and through
        # the existing v_customer_metrics response model must serialize
        # identically: that is the project's Decimal JSON convention.
        segment = CustomerSegmentOut(**valid_item())
        analytics_row = CustomerMetricsOut(
            customer_id=CUSTOMER_ID,
            currency="INR",
            sales_order_count=3,
            gross_sales=Decimal("4500.0000"),
            refunded_amount=Decimal("0.0000"),
            net_revenue=Decimal("4500.0000"),
            fully_refunded_order_count=0,
            partially_refunded_order_count=0,
            avg_net_order_value=None,
            first_order_at=None,
            last_order_at=None,
            cancelled_order_count=0,
        )
        segment_json = segment.model_dump(mode="json")["metrics"]
        analytics_json = analytics_row.model_dump(mode="json")
        for field in (
            "gross_sales",
            "refunded_amount",
            "net_revenue",
        ):
            self.assertEqual(
                segment_json[field],
                analytics_json[field],
                f"{field} must serialize identically to analytics.py",
            )

    def test_json_renders_amounts_as_strings(self) -> None:
        model = CustomerSegmentOut(**valid_item())
        payload = model.model_dump_json()
        self.assertIn('"gross_sales":"4500.0000"', payload)
        self.assertIn('"avg_days_between_orders":"50.5"', payload)
        self.assertIn('"net_revenue":"4500.0000"', payload)

    def test_python_dump_keeps_decimal_instances(self) -> None:
        model = CustomerSegmentOut(**valid_item())
        dumped = model.model_dump()
        self.assertIsInstance(dumped["metrics"]["gross_sales"], Decimal)
        self.assertEqual(dumped["metrics"]["net_revenue"], Decimal("4500.0000"))
        self.assertEqual(dumped["metrics"]["avg_days_between_orders"], Decimal("50.5"))

    def test_scale_is_preserved_through_serialization(self) -> None:
        model = CustomerSegmentOut(**valid_item())
        payload = model.model_dump_json()
        self.assertNotIn('"gross_sales":"4500"', payload)
        self.assertNotIn('"gross_sales":"4500.00"', payload)


class TestCustomerProfileSchema(unittest.TestCase):
    """The single-customer profile response model."""

    def _profile_payload(self, **overrides) -> dict:
        payload = valid_item()
        payload["as_of"] = AS_OF
        payload["data_warnings"] = []
        payload["metrics"] = {
            **valid_metrics(),
            "sales_order_count": 3,
            "first_order_at": "2026-07-01T00:00:00Z",
            "last_order_at": "2026-10-10T00:00:00Z",
            "refund_rate": "0.0000",
            "cancelled_order_count": 0,
            "fully_refunded_order_count": 0,
            "partially_refunded_order_count": 0,
        }
        payload.update(overrides)
        return payload

    def test_valid_profile(self) -> None:
        model = CustomerProfileOut(**self._profile_payload())
        self.assertEqual(model.as_of, AS_OF)
        self.assertEqual(model.data_warnings, [])
        self.assertEqual(model.metrics.sales_order_count, 3)
        self.assertEqual(model.metrics.currency, "INR")
        self.assertEqual(model.metrics.refund_rate, Decimal("0.0000"))
        self.assertEqual(
            model.metrics.first_order_at, at(2026, 7, 1)
        )
        self.assertEqual(model.metrics.last_order_at, at(2026, 10, 10))
        self.assertEqual(model.lifecycle_status, "inactive")

    def test_profile_rejects_timezone_naive_as_of(self) -> None:
        payload = self._profile_payload()
        payload["as_of"] = datetime(2026, 12, 7, 10, 0, 0)

        with self.assertRaises(ValidationError):
            CustomerProfileOut(**payload)

    def test_profile_accepts_timezone_aware_as_of(self) -> None:
        payload = self._profile_payload()
        payload["as_of"] = datetime(
            2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc
        )

        model = CustomerProfileOut(**payload)
        self.assertEqual(model.as_of.utcoffset().total_seconds(), 0)

    def test_profile_requires_the_extended_metrics_fields(self) -> None:
        for missing in (
            "sales_order_count",
            "first_order_at",
            "last_order_at",
            "refund_rate",
            "cancelled_order_count",
            "fully_refunded_order_count",
            "partially_refunded_order_count",
        ):
            payload = self._profile_payload()
            del payload["metrics"][missing]
            with self.assertRaises(ValidationError):
                CustomerProfileOut(**payload)

    def test_list_item_metrics_are_not_sufficient_for_a_profile(self) -> None:
        payload = self._profile_payload()
        payload["metrics"] = valid_metrics()  # missing extended fields
        with self.assertRaises(ValidationError):
            CustomerProfileOut(**payload)

    def test_profile_requires_as_of_and_data_warnings(self) -> None:
        for missing in ("as_of", "data_warnings"):
            payload = self._profile_payload()
            del payload[missing]
            with self.assertRaises(ValidationError):
                CustomerProfileOut(**payload)

    def test_profile_rejects_negative_counts(self) -> None:
        for field in (
            "sales_order_count",
            "cancelled_order_count",
            "fully_refunded_order_count",
            "partially_refunded_order_count",
        ):
            payload = self._profile_payload()
            payload["metrics"][field] = -1
            with self.assertRaises(ValidationError):
                CustomerProfileOut(**payload)

    def test_profile_rejects_negative_refund_rate(self) -> None:
        payload = self._profile_payload()
        payload["metrics"]["refund_rate"] = "-0.5"
        with self.assertRaises(ValidationError):
            CustomerProfileOut(**payload)

    def test_profile_rejects_non_finite_refund_rate(self) -> None:
        payload = self._profile_payload()
        payload["metrics"]["refund_rate"] = Decimal("Infinity")
        with self.assertRaises(ValidationError):
            CustomerProfileOut(**payload)

    def test_profile_keeps_the_item_privacy_fields(self) -> None:
        model = CustomerProfileOut(**self._profile_payload())
        self.assertIn("email_opt_out", CustomerProfileOut.model_fields)
        self.assertIn("first_name", CustomerProfileOut.model_fields)
        self.assertFalse(hasattr(model, "phone"))
        self.assertFalse(hasattr(model, "email"))

    def test_profile_metrics_is_a_metrics_model(self) -> None:
        model = CustomerProfileOut(**self._profile_payload())
        self.assertIsInstance(model.metrics, CustomerProfileMetricsOut)
        self.assertIsInstance(model.metrics, SegmentMetricsOut)


class TestEngineOutputCompatibility(unittest.TestCase):
    """Section 4.7 worked vectors through the real engine map into schemas."""

    def _cohort(self) -> list[CustomerMetrics]:
        """Vector 2 (the Section 8.2 customer) plus the Section 4.7 cohort.

        Cohort net revenues [100..1000 step 100] with the target at 500:
        n = 10, median 550, target ratio 500/550 -> M = 3 (not low
        confidence). Dates follow Section 4.7 vector 2.
        """
        customers = [
            CustomerMetrics(
                customer_id=CUSTOMER_ID,
                customer_type="registered",
                rows=(
                    inr_row(
                        sales_order_count=3,
                        gross="500.0000",
                        first=at(2026, 7, 1),
                        last=at(2026, 10, 10),
                    ),
                ),
            )
        ]
        for index, net in enumerate(
            (100, 200, 300, 400, 600, 700, 800, 900, 1000), start=1
        ):
            customers.append(
                CustomerMetrics(
                    customer_id=UUID(f"22222222-2222-4222-8222-2222222222{index:02d}"),
                    customer_type="registered",
                    rows=(
                        inr_row(
                            sales_order_count=1,
                            gross=f"{net}.0000",
                            first=at(2026, 11, 29),
                            last=at(2026, 11, 29),
                        ),
                    ),
                )
            )
        return customers

    def test_section_8_point_2_example_through_the_engine(self) -> None:
        (target,) = [
            segment
            for segment in segment_customers(
                self._cohort(), as_of=AS_OF, primary_currency="INR"
            )
            if segment.customer_id == CUSTOMER_ID
        ]
        item = segment_to_item(target)
        self.assertEqual(item.customer_id, CUSTOMER_ID)
        self.assertEqual(item.customer_type, "registered")
        self.assertIsNone(item.first_name)  # not supplied by the repository
        self.assertIsNone(item.email_opt_out)
        self.assertEqual(item.lifecycle_status, "inactive")
        self.assertEqual(item.flags, ["returning", "at_risk"])
        self.assertEqual(item.at_risk_reasons, ["lapsing_loyal"])
        self.assertEqual(item.risk_level, "medium")
        self.assertEqual(item.rfm.r, 3)
        self.assertEqual(item.rfm.f, 3)
        self.assertEqual(item.rfm.m, 3)
        self.assertEqual(item.rfm.score, "R3F3M3")
        self.assertEqual(item.rfm.total, 9)
        self.assertFalse(item.rfm.m_low_confidence)
        self.assertEqual(item.metrics.currency, "INR")
        self.assertEqual(item.metrics.net_orders, 3)
        self.assertEqual(item.metrics.days_since_last_order, 51)
        self.assertEqual(
            item.metrics.avg_days_between_orders, Decimal("50.5")
        )
        payload = item.model_dump_json()
        self.assertIn('"days_since_last_order":51', payload)

    def test_section_8_point_2_customer_serializes_like_the_contract(self) -> None:
        (target,) = [
            segment
            for segment in segment_customers(
                self._cohort(), as_of=AS_OF, primary_currency="INR"
            )
            if segment.customer_id == CUSTOMER_ID
        ]
        payload = segment_to_item(target).model_dump(mode="json")
        self.assertEqual(payload["lifecycle_status"], "inactive")
        self.assertEqual(payload["flags"], ["returning", "at_risk"])
        self.assertEqual(payload["rfm"]["score"], "R3F3M3")
        self.assertEqual(payload["rfm"]["total"], 9)
        self.assertEqual(payload["metrics"]["net_orders"], 3)
        self.assertEqual(payload["metrics"]["days_since_last_order"], 51)
        self.assertIsInstance(payload["metrics"]["gross_sales"], str)
        self.assertEqual(
            payload["metrics"]["avg_days_between_orders"], "50.50"
        )

    def test_profile_through_the_engine(self) -> None:
        (target,) = [
            segment
            for segment in segment_customers(
                self._cohort(), as_of=AS_OF, primary_currency="INR"
            )
            if segment.customer_id == CUSTOMER_ID
        ]
        profile = segment_to_profile(target)
        self.assertEqual(profile.as_of, AS_OF)
        self.assertEqual(profile.metrics.sales_order_count, 3)
        self.assertEqual(profile.metrics.first_order_at, at(2026, 7, 1))
        self.assertEqual(profile.metrics.last_order_at, at(2026, 10, 10))
        self.assertEqual(profile.metrics.net_orders, 3)
        self.assertEqual(profile.data_warnings, [])
        self.assertIsInstance(profile.metrics.refund_rate, Decimal)

    def test_every_section_4_point_7_vector_maps_into_the_item_schema(self) -> None:
        vectors = [
            # (name, rows, expected lifecycle, expected flags, reasons)
            (
                "loyal_active",
                inr_row(
                    sales_order_count=6,
                    gross="6000.0000",
                    first=at(2026, 5, 1),
                    last=at(2026, 11, 25),
                ),
                "active",
                ["returning", "high_value"],
                (),
            ),
            (
                "lapsing_loyal",
                inr_row(
                    sales_order_count=3,
                    gross="500.0000",
                    first=at(2026, 7, 1),
                    last=at(2026, 10, 10),
                ),
                "inactive",
                ["returning", "at_risk"],
                ("lapsing_loyal",),
            ),
            (
                "active_but_overdue",
                inr_row(
                    sales_order_count=4,
                    gross="400.0000",
                    first=at(2026, 10, 25),
                    last=at(2026, 11, 10),
                ),
                "active",
                ["returning", "at_risk"],
                ("cadence_overdue",),
            ),
            (
                "inactive_one_timer",
                inr_row(
                    sales_order_count=1,
                    gross="100.0000",
                    first=at(2026, 9, 15),
                    last=at(2026, 9, 15),
                ),
                "inactive",
                [],
                (),
            ),
            (
                "all_refunded",
                inr_row(
                    sales_order_count=2,
                    gross="2000.0000",
                    refunded="2000.0000",
                    fully_refunded=2,
                    first=at(2026, 10, 1),
                    last=at(2026, 10, 2),
                ),
                "no_net_value",
                [],
                (),
            ),
            (
                "only_cancelled",
                inr_row(
                    sales_order_count=0,
                    gross="0.0000",
                    cancelled=2,
                ),
                "no_purchase",
                [],
                (),
            ),
            (
                "refund_friction",
                inr_row(
                    sales_order_count=2,
                    gross="10000.0000",
                    refunded="3500.0000",
                    first=at(2026, 11, 1),
                    last=at(2026, 11, 20),
                ),
                "active",
                ["returning", "high_value", "at_risk"],
                ("refund_friction",),
            ),
            (
                "dormant",
                inr_row(
                    sales_order_count=3,
                    gross="300.0000",
                    first=at(2026, 1, 5),
                    last=at(2026, 4, 1),
                ),
                "inactive",
                ["returning", "dormant"],
                (),
            ),
            (
                "boundary_30_days",
                inr_row(
                    sales_order_count=1,
                    gross="100.0000",
                    first=at(2026, 10, 31),
                    last=at(2026, 10, 31),
                ),
                "active",
                ["new_customer"],
                (),
            ),
            (
                "boundary_31_days",
                inr_row(
                    sales_order_count=1,
                    gross="100.0000",
                    first=at(2026, 10, 30),
                    last=at(2026, 10, 30),
                ),
                "inactive",
                [],
                (),
            ),
        ]
        customers = [
            CustomerMetrics(
                customer_id=UUID(f"33333333-3333-4333-8333-3333333333{index:02d}"),
                customer_type="registered",
                rows=(rows,),
            )
            for index, (_, rows, _, _, _) in enumerate(vectors, start=10)
        ]
        segments = segment_customers(
            customers, as_of=AS_OF, primary_currency="INR"
        )
        by_id = {segment.customer_id: segment for segment in segments}
        for (name, rows, lifecycle, flags, reasons), customer in zip(
            vectors, customers
        ):
            segment = by_id[customer.customer_id]
            item = segment_to_item(segment)
            profile = segment_to_profile(segment)
            self.assertEqual(
                item.lifecycle_status, lifecycle, name
            )
            self.assertEqual(item.flags, list(flags), name)
            self.assertEqual(item.at_risk_reasons, list(reasons), name)
            if reasons:
                self.assertIsNotNone(item.risk_level, name)
            else:
                self.assertIsNone(item.risk_level, name)
            self.assertEqual(
                profile.lifecycle_status, lifecycle, name
            )
            self.assertEqual(
                profile.metrics.sales_order_count,
                rows.sales_order_count,
                name,
            )

    def test_guest_customer_keeps_its_own_profile_item(self) -> None:
        guest_id = UUID("44444444-4444-4444-8444-444444444444")
        segments = segment_customers(
            [
                CustomerMetrics(
                    customer_id=guest_id,
                    customer_type="guest",
                    rows=(
                        inr_row(
                            sales_order_count=1,
                            gross="250.0000",
                            first=at(2026, 11, 20),
                            last=at(2026, 11, 20),
                        ),
                    ),
                )
            ],
            as_of=AS_OF,
            primary_currency="INR",
        )
        item = segment_to_item(segments[0])
        self.assertEqual(item.customer_type, "guest")
        self.assertEqual(item.customer_id, guest_id)

    def test_customer_without_metrics_rows_maps_to_the_empty_profile(self) -> None:
        segments = segment_customers(
            [CustomerMetrics(customer_id=CUSTOMER_ID)],
            as_of=AS_OF,
            primary_currency="INR",
        )
        item = segment_to_item(segments[0])
        profile = segment_to_profile(segments[0])
        self.assertEqual(item.lifecycle_status, "no_purchase")
        self.assertIsNone(item.customer_type)
        self.assertEqual(item.flags, [])
        self.assertIsNone(item.rfm.r)
        self.assertIsNone(item.rfm.m)
        self.assertIsNone(item.rfm.score)
        self.assertIsNone(item.rfm.total)
        self.assertEqual(item.metrics.net_orders, 0)
        self.assertIsNone(item.metrics.gross_sales)
        self.assertIsNone(item.metrics.days_since_last_order)
        self.assertEqual(profile.metrics.sales_order_count, 0)
        self.assertIsNone(profile.metrics.first_order_at)
        self.assertEqual(profile.data_warnings, [])

    def test_multi_currency_customer_maps_without_currency_mixing(self) -> None:
        customer_id = UUID("55555555-5555-4555-8555-555555555555")
        segments = segment_customers(
            [
                CustomerMetrics(
                    customer_id=customer_id,
                    customer_type="registered",
                    rows=(
                        inr_row(
                            sales_order_count=2,
                            gross="800.0000",
                            first=at(2026, 11, 1),
                            last=at(2026, 11, 20),
                        ),
                        CurrencyMetrics(
                            currency="USD",
                            sales_order_count=3,
                            gross_sales=Decimal("90.0000"),
                            refunded_amount=Decimal("0.0000"),
                            net_revenue=Decimal("90.0000"),
                            first_order_at=at(2026, 11, 5),
                            last_order_at=at(2026, 11, 25),
                        ),
                    ),
                )
            ],
            as_of=AS_OF,
            primary_currency="INR",
        )
        item = segment_to_item(segments[0])
        profile = segment_to_profile(segments[0])
        self.assertEqual(item.metrics.currency, "INR")
        self.assertEqual(item.metrics.net_orders, 5)  # 2 INR + 3 USD
        self.assertEqual(
            item.metrics.gross_sales, Decimal("800.0000")
        )  # INR only, never summed with USD
        self.assertEqual(item.metrics.days_since_last_order, 5)
        self.assertEqual(profile.metrics.sales_order_count, 5)
        self.assertEqual(profile.metrics.last_order_at, at(2026, 11, 25))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
