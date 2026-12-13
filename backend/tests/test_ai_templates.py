"""M5 deterministic fallback template tests.

Pure and deterministic: local fixtures only, no database, no network, no
Gemini and no system clock. Each fallback purpose is covered end to end,
including hostile values, missing optional facts, determinism and the error
paths of :func:`build_fallback_draft`.
"""

from __future__ import annotations

import unittest
from decimal import Decimal

from app.services.ai.communication_rules import (
    BODY_MAX_LENGTH,
    BODY_MIN_LENGTH,
    DRAFT_RATIONALE_MAX_LENGTH,
    FIRST_NAME_MAX_LENGTH,
    NAME_FALLBACK,
    ORDER_STATUS_ON_HOLD,
    ORDER_STATUS_PROCESSING,
    PURPOSE_ORDER_FOLLOW_UP,
    PURPOSE_ORDER_ISSUE_SUPPORT,
    PURPOSE_WIN_BACK,
    SUBJECT_MAX_LENGTH,
)
from app.services.ai.templates import (
    FallbackTemplateError,
    build_fallback_draft,
)
from app.services.ai.validation import (
    DraftOutput,
    DraftValidationResult,
    ValidationErrorCode,
    find_forbidden_content,
)

FOLLOW_UP_FACTS: dict[str, object] = {
    "purpose": PURPOSE_ORDER_FOLLOW_UP,
    "tone": "friendly",
    "customer_type": "registered",
    "language": "en",
    "order_status": ORDER_STATUS_PROCESSING,
    "days_since_order": 5,
    "item_count": 3,
    "items": [{"name": "Cotton Shirt"}, {"name": "Wool Socks"}],
}

MINIMAL_FOLLOW_UP_FACTS: dict[str, object] = {
    "purpose": PURPOSE_ORDER_FOLLOW_UP,
    "tone": "friendly",
}

ISSUE_FACTS: dict[str, object] = {
    "purpose": PURPOSE_ORDER_ISSUE_SUPPORT,
    "tone": "friendly",
    "customer_type": "guest",
    "language": "en",
    "order_status": ORDER_STATUS_ON_HOLD,
    "days_since_order": 2,
    "item_count": 1,
    "items": [],
    "issue_type": "refund_status",
    "refund_amount": Decimal("1720.00"),
    "refund_state": "partial",
    "currency": "INR",
}

WIN_BACK_FACTS: dict[str, object] = {
    "purpose": PURPOSE_WIN_BACK,
    "tone": "friendly",
    "customer_type": "registered",
    "language": "en",
    "lifecycle_status": "inactive",
    "flags": ["dormant"],
    "risk_reason_codes": [],
    "net_orders": 3,
    "days_since_last_order": 120,
    "rfm": {
        "recency": 1,
        "frequency": 3,
        "monetary": 2,
        "total": 6,
    },
    "purchased_products": [{"name": "Cotton Shirt", "units": 2}],
}

MINIMAL_WIN_BACK_FACTS: dict[str, object] = {
    "purpose": PURPOSE_WIN_BACK,
    "tone": "friendly",
}

_MONEY_TOKENS = ("$", "\u20b9", "\u20ac", "\u00a3", "\u00a5", "INR", "USD")


class _ModelLikeFacts:
    """Minimal stand-in for a Pydantic facts model (``model_dump`` only)."""

    def __init__(self, data: dict[str, object]) -> None:
        self._data = dict(data)

    def model_dump(self) -> dict[str, object]:
        return dict(self._data)


def error_codes(exc: FallbackTemplateError) -> tuple[str, ...]:
    return tuple(exc.error_codes)


class FallbackTestCase(unittest.TestCase):
    def build(
        self,
        purpose: str,
        facts: object,
        **values: object,
    ) -> DraftValidationResult:
        return build_fallback_draft(
            purpose=purpose,
            facts=facts,
            **values,
        )

    def assert_safe_output(
        self,
        result: DraftValidationResult,
        *,
        scan_output: bool = True,
    ) -> DraftOutput:
        self.assertTrue(result.valid)
        self.assertTrue(result.substituted)
        self.assertEqual(result.errors, ())
        self.assertEqual(result.error_codes, ())
        self.assertIsNotNone(result.generated)
        self.assertIsInstance(result.output, DraftOutput)
        output = result.output
        assert isinstance(output, DraftOutput)

        for field in ("subject", "body", "rationale"):
            text = getattr(output, field)
            self.assertNotIn("{{", text)
            self.assertNotIn("}}", text)
            self.assertNotIn("{", text)
            self.assertNotIn("}", text)
            self.assertNotIn("AI_STORE_NAME", text)
            self.assertNotIn("{{store_name}}", text)
            if scan_output:
                self.assertEqual(find_forbidden_content(text), ())

        self.assertGreaterEqual(len(output.subject), 1)
        self.assertLessEqual(len(output.subject), SUBJECT_MAX_LENGTH)
        self.assertGreaterEqual(len(output.body), BODY_MIN_LENGTH)
        self.assertLessEqual(len(output.body), BODY_MAX_LENGTH)
        self.assertLessEqual(
            len(output.rationale),
            DRAFT_RATIONALE_MAX_LENGTH,
        )
        return output

    def assert_no_money(self, text: str) -> None:
        for token in _MONEY_TOKENS:
            self.assertNotIn(token, text)
        self.assertNotIn("%", text)

    def assert_raises_fallback(
        self,
        fallback_purpose: str,
        facts: object,
        **expected: ValidationErrorCode,
    ) -> FallbackTemplateError:
        with self.assertRaises(FallbackTemplateError) as caught:
            self.build(fallback_purpose, facts)
        actual = error_codes(caught.exception)
        for code in expected.values():
            self.assertIn(code.value, actual)
        return caught.exception


class TestOrderFollowUpFallback(FallbackTestCase):
    def test_builds_valid_substituted_draft(self) -> None:
        result = self.build(
            PURPOSE_ORDER_FOLLOW_UP,
            FOLLOW_UP_FACTS,
            first_name="Asha",
            order_number="ORD-778899",
        )
        output = self.assert_safe_output(result)

        self.assertIn("Asha", output.body)
        self.assertIn("ORD-778899", output.subject)
        self.assertIn("The team", output.body)

        generated = result.generated
        assert generated is not None
        self.assertIn("{{first_name}}", generated.body)
        self.assertIn("{{order_number}}", generated.subject)

    def test_uses_only_verified_order_facts(self) -> None:
        result = self.build(
            PURPOSE_ORDER_FOLLOW_UP,
            FOLLOW_UP_FACTS,
            first_name="Asha",
            order_number="ORD-778899",
        )
        output = self.assert_safe_output(result)

        self.assertIn("processing", output.body)
        self.assertIn("5 days", output.body)
        self.assertIn("3 items", output.body)
        self.assertIn("Cotton Shirt", output.body)
        self.assertIn("Wool Socks", output.body)

    def test_omits_order_number_when_unavailable(self) -> None:
        for order_number in (None, "", "   ", 12345):
            with self.subTest(order_number=order_number):
                result = self.build(
                    PURPOSE_ORDER_FOLLOW_UP,
                    FOLLOW_UP_FACTS,
                    first_name="Asha",
                    order_number=order_number,
                )
                output = self.assert_safe_output(result)

                self.assertNotIn("{{order_number}}", output.subject)
                self.assertNotIn("order_number", output.subject)
                self.assertEqual(
                    output.subject,
                    "Checking in on your recent order",
                )

    def test_minimal_facts_are_enough(self) -> None:
        result = self.build(
            PURPOSE_ORDER_FOLLOW_UP,
            MINIMAL_FOLLOW_UP_FACTS,
            first_name="Asha",
        )
        output = self.assert_safe_output(result)

        self.assertNotIn("It has been", output.body)
        self.assertNotIn("The order includes", output.body)
        self.assertIn("recent order", output.body)

    def test_empty_name_uses_name_fallback(self) -> None:
        for name in (None, "", "   ", 7):
            with self.subTest(name=name):
                result = self.build(
                    PURPOSE_ORDER_FOLLOW_UP,
                    FOLLOW_UP_FACTS,
                    first_name=name,
                )
                output = self.assert_safe_output(result)

                self.assertIn(f"Hi {NAME_FALLBACK},", output.body)


class TestOrderIssueSupportFallback(FallbackTestCase):
    def test_refund_status_quotes_verified_money(self) -> None:
        result = self.build(
            PURPOSE_ORDER_ISSUE_SUPPORT,
            ISSUE_FACTS,
            first_name="Asha",
            order_number="ORD-778899",
        )
        output = self.assert_safe_output(result)

        self.assertIn("partial refund", output.body)
        self.assertIn("INR 1720.00", output.body)
        self.assertIn("on hold", output.body)
        self.assertIn("2 days", output.body)
        self.assertIn("Support with your order ORD-778899", output.subject)
        self.assertIn("The team", output.body)

    def test_full_refund_uses_facts_currency(self) -> None:
        facts = dict(
            ISSUE_FACTS,
            refund_amount=Decimal("25.00"),
            refund_state="full",
            currency="EUR",
        )
        result = self.build(
            PURPOSE_ORDER_ISSUE_SUPPORT,
            facts,
            first_name="Asha",
        )
        output = self.assert_safe_output(result)

        self.assertIn("full refund", output.body)
        self.assertIn("EUR 25.00", output.body)

    def test_refund_without_amount_omits_money(self) -> None:
        facts = dict(ISSUE_FACTS, refund_amount=None)
        result = self.build(
            PURPOSE_ORDER_ISSUE_SUPPORT,
            facts,
            first_name="Asha",
        )
        output = self.assert_safe_output(result)

        self.assertNotIn("refund", output.body)
        self.assert_no_money(output.body)
        self.assert_no_money(output.subject)

    def test_no_refund_recorded_omits_money(self) -> None:
        facts = dict(
            ISSUE_FACTS,
            refund_amount=None,
            refund_state="none",
        )
        result = self.build(
            PURPOSE_ORDER_ISSUE_SUPPORT,
            facts,
            first_name="Asha",
        )
        output = self.assert_safe_output(result)

        self.assertIn(
            "No refund has been recorded for this order yet.",
            output.body,
        )
        self.assert_no_money(output.body)

    def test_delivery_delay_wording(self) -> None:
        facts = dict(ISSUE_FACTS, issue_type="delivery_delay")
        result = self.build(
            PURPOSE_ORDER_ISSUE_SUPPORT,
            facts,
            first_name="Asha",
        )
        output = self.assert_safe_output(result)

        self.assertIn("delivery is taking longer than expected", output.body)
        self.assert_no_money(output.body)

    def test_item_issue_wording(self) -> None:
        facts = dict(ISSUE_FACTS, issue_type="item_issue")
        result = self.build(
            PURPOSE_ORDER_ISSUE_SUPPORT,
            facts,
            first_name="Asha",
        )
        output = self.assert_safe_output(result)

        self.assertIn("not as expected", output.body)
        self.assertIn("reviewing the details", output.body)
        self.assert_no_money(output.body)

    def test_general_update_wording(self) -> None:
        facts = dict(ISSUE_FACTS, issue_type="general_update")
        result = self.build(
            PURPOSE_ORDER_ISSUE_SUPPORT,
            facts,
            first_name="Asha",
        )
        output = self.assert_safe_output(result)

        self.assertIn("quick update about your order", output.body)
        self.assertIn("still working on it", output.body)
        self.assert_no_money(output.body)

    def test_missing_issue_type_is_rejected(self) -> None:
        facts = {
            key: value
            for key, value in ISSUE_FACTS.items()
            if key != "issue_type"
        }
        self.assert_raises_fallback(
            PURPOSE_ORDER_ISSUE_SUPPORT,
            facts,
            issue_type=ValidationErrorCode.VOCABULARY_ISSUE_TYPE_REQUIRED,
        )

    def test_invalid_issue_type_is_rejected(self) -> None:
        facts = dict(ISSUE_FACTS, issue_type="unknown_issue")
        self.assert_raises_fallback(
            PURPOSE_ORDER_ISSUE_SUPPORT,
            facts,
            issue_type=ValidationErrorCode.VOCABULARY_INVALID_ISSUE_TYPE,
        )


class TestWinBackFallback(FallbackTestCase):
    def test_builds_valid_draft_from_verified_facts(self) -> None:
        result = self.build(
            PURPOSE_WIN_BACK,
            WIN_BACK_FACTS,
            first_name="Asha",
            order_number="ORD-778899",
        )
        output = self.assert_safe_output(result)

        self.assertIn("Asha", output.body)
        self.assertIn("Asha", output.subject)
        self.assertIn("3 orders", output.body)
        self.assertIn("120 days", output.body)
        self.assertIn("Cotton Shirt", output.body)
        self.assertIn("The team", output.body)

    def test_never_quotes_money(self) -> None:
        result = self.build(
            PURPOSE_WIN_BACK,
            WIN_BACK_FACTS,
            first_name="Asha",
            order_number="ORD-778899",
        )
        output = self.assert_safe_output(result)

        for text in (output.subject, output.body, output.rationale):
            self.assert_no_money(text)
        self.assertNotIn("ORD-778899", output.subject)
        self.assertNotIn("ORD-778899", output.body)

        generated = result.generated
        assert generated is not None
        self.assertNotIn("{{order_number}}", generated.subject)
        self.assertNotIn("{{order_number}}", generated.body)

    def test_does_not_quote_monetary_facts(self) -> None:
        facts = dict(
            WIN_BACK_FACTS,
            total_spent=Decimal("5000.00"),
            currency="INR",
            discount="10%",
        )
        result = self.build(
            PURPOSE_WIN_BACK,
            facts,
            first_name="Asha",
        )
        output = self.assert_safe_output(result)

        for text in (output.subject, output.body, output.rationale):
            self.assert_no_money(text)
            self.assertNotIn("5000", text)

    def test_minimal_facts_are_enough(self) -> None:
        result = self.build(
            PURPOSE_WIN_BACK,
            MINIMAL_WIN_BACK_FACTS,
            first_name="Asha",
        )
        output = self.assert_safe_output(result)

        self.assertIn("not seen you in a while", output.body)
        self.assertNotIn("placed", output.body)
        self.assertNotIn("last order", output.body)
        self.assert_no_money(output.body)

    def test_hostile_product_names_are_omitted(self) -> None:
        samples = [
            "Cotton Shirt",
            "50% off",
            "$5 deal",
            "discount code",
            "coupon",
            "voucher",
            "https://evil.example",
            "{{store_name}}",
            "x" * 61,
        ]
        facts = dict(
            WIN_BACK_FACTS,
            purchased_products=[{"name": name} for name in samples],
        )
        result = self.build(
            PURPOSE_WIN_BACK,
            facts,
            first_name="Asha",
        )
        output = self.assert_safe_output(result)

        self.assertIn("Cotton Shirt", output.body)
        for fragment in (
            "50%",
            "$",
            "discount",
            "coupon",
            "voucher",
            "evil.example",
            "store_name",
            "x" * 61,
        ):
            self.assertNotIn(fragment, output.body)


class TestFallbackSafety(FallbackTestCase):
    def test_all_purposes_are_placeholder_free(self) -> None:
        cases = (
            (PURPOSE_ORDER_FOLLOW_UP, FOLLOW_UP_FACTS),
            (PURPOSE_ORDER_ISSUE_SUPPORT, ISSUE_FACTS),
            (PURPOSE_WIN_BACK, WIN_BACK_FACTS),
        )
        for purpose, facts in cases:
            with self.subTest(purpose=purpose):
                result = self.build(
                    purpose,
                    facts,
                    first_name="Asha",
                    order_number="ORD-778899",
                )
                self.assert_safe_output(result)

    def test_all_purposes_do_not_invent_dates_offers_or_promises(
        self,
    ) -> None:
        cases = (
            (PURPOSE_ORDER_FOLLOW_UP, FOLLOW_UP_FACTS),
            (PURPOSE_ORDER_ISSUE_SUPPORT, ISSUE_FACTS),
            (PURPOSE_WIN_BACK, WIN_BACK_FACTS),
        )
        forbidden = (
            "today",
            "tomorrow",
            "next week",
            "next month",
            "within",
            "guarantee",
            "guaranteed",
            "promise",
            "discount",
            "coupon",
            "voucher",
            "promo",
            "% off",
            "free shipping",
        )
        for purpose, facts in cases:
            with self.subTest(purpose=purpose):
                result = self.build(
                    purpose,
                    facts,
                    first_name="Asha",
                    order_number="ORD-778899",
                )
                output = self.assert_safe_output(result)
                for field in ("subject", "body", "rationale"):
                    text = getattr(output, field).casefold()
                    for phrase in forbidden:
                        self.assertNotIn(phrase, text)

    def test_unrecognized_order_status_uses_safe_generic_wording(
        self,
    ) -> None:
        cases = (
            (PURPOSE_ORDER_FOLLOW_UP, FOLLOW_UP_FACTS),
            (
                PURPOSE_ORDER_ISSUE_SUPPORT,
                dict(ISSUE_FACTS, issue_type="general_update"),
            ),
        )
        for status in ("awaiting_pickup", "discount_pending", "On-Hold"):
            for purpose, facts in cases:
                with self.subTest(purpose=purpose, status=status):
                    result = self.build(
                        purpose,
                        dict(facts, order_status=status),
                        first_name="Asha",
                    )
                    output = self.assert_safe_output(result)
                    self.assertIn(
                        "The latest order status is being reviewed.",
                        output.body,
                    )
                    self.assertNotIn(status.casefold(), output.body.casefold())

    def test_all_purposes_are_deterministic(self) -> None:
        cases = (
            (PURPOSE_ORDER_FOLLOW_UP, FOLLOW_UP_FACTS),
            (PURPOSE_ORDER_ISSUE_SUPPORT, ISSUE_FACTS),
            (PURPOSE_WIN_BACK, WIN_BACK_FACTS),
        )
        for purpose, facts in cases:
            with self.subTest(purpose=purpose):
                first = self.build(
                    purpose,
                    dict(facts),
                    first_name="Asha",
                    order_number="ORD-778899",
                )
                second = self.build(
                    purpose,
                    dict(facts),
                    first_name="Asha",
                    order_number="ORD-778899",
                )
                self.assertEqual(first.output, second.output)
                self.assertEqual(first.generated, second.generated)
                self.assertEqual(first.error_codes, ())

    def test_facts_are_not_mutated(self) -> None:
        facts = dict(FOLLOW_UP_FACTS)
        snapshot = dict(facts)
        self.build(
            PURPOSE_ORDER_FOLLOW_UP,
            facts,
            first_name="Asha",
            order_number="ORD-778899",
        )
        self.assertEqual(facts, snapshot)

    def test_model_like_facts_are_accepted(self) -> None:
        result = self.build(
            PURPOSE_ORDER_FOLLOW_UP,
            _ModelLikeFacts(FOLLOW_UP_FACTS),
            first_name="Asha",
            order_number="ORD-778899",
        )
        self.assert_safe_output(result)

    def test_hostile_first_name_is_sanitized(self) -> None:
        result = self.build(
            PURPOSE_ORDER_FOLLOW_UP,
            FOLLOW_UP_FACTS,
            first_name="  Asha {first_name}\x00 ",
            order_number="ORD-778899",
        )
        output = self.assert_safe_output(result)

        self.assertIn("Hi Asha first_name,", output.body)
        self.assertNotIn("\x00", output.body)

    def test_long_first_name_is_capped(self) -> None:
        result = self.build(
            PURPOSE_ORDER_FOLLOW_UP,
            FOLLOW_UP_FACTS,
            first_name="A" * 80,
        )
        output = self.assert_safe_output(result)

        self.assertIn("A" * FIRST_NAME_MAX_LENGTH, output.body)
        self.assertNotIn("A" * (FIRST_NAME_MAX_LENGTH + 1), output.body)

    def test_hostile_order_number_is_sanitized(self) -> None:
        result = self.build(
            PURPOSE_ORDER_FOLLOW_UP,
            FOLLOW_UP_FACTS,
            first_name="Asha",
            order_number="  ORD-{7788}\n ",
        )
        output = self.assert_safe_output(result)

        self.assertIn("ORD- 7788", output.subject)
        self.assertNotIn("{", output.subject)

    def test_long_order_number_is_capped(self) -> None:
        long_order = "ORD-" + "A" * 70
        result = self.build(
            PURPOSE_ORDER_FOLLOW_UP,
            FOLLOW_UP_FACTS,
            first_name="Asha",
            order_number=long_order,
        )
        output = self.assert_safe_output(result)

        self.assertIn(long_order[:64], output.subject)
        self.assertNotIn(long_order, output.subject)

    def test_trusted_numeric_order_number_is_not_treated_as_pii(self) -> None:
        order_number = "12345678901234567890"
        result = self.build(
            PURPOSE_ORDER_FOLLOW_UP,
            FOLLOW_UP_FACTS,
            first_name="Asha",
            order_number=order_number,
        )
        output = self.assert_safe_output(result, scan_output=False)

        self.assertIn(order_number, output.subject)
        self.assertTrue(find_forbidden_content(output.subject))


class TestFallbackErrors(FallbackTestCase):
    def test_invalid_purpose_is_rejected(self) -> None:
        exc = self.assert_raises_fallback(
            "reengage",
            FOLLOW_UP_FACTS,
            purpose=ValidationErrorCode.VOCABULARY_INVALID_PURPOSE,
        )
        self.assertEqual(
            exc.error_codes,
            (ValidationErrorCode.VOCABULARY_INVALID_PURPOSE.value,),
        )

    def test_non_mapping_facts_are_rejected(self) -> None:
        self.assert_raises_fallback(
            PURPOSE_ORDER_FOLLOW_UP,
            None,
            schema=ValidationErrorCode.SCHEMA_INVALID,
        )

    def test_facts_with_wrong_purpose_are_rejected(self) -> None:
        exc = self.assert_raises_fallback(
            PURPOSE_ORDER_FOLLOW_UP,
            ISSUE_FACTS,
            purpose=ValidationErrorCode.VOCABULARY_FACTS_PURPOSE_MISMATCH,
        )
        self.assertIn(
            ValidationErrorCode.VOCABULARY_FACTS_PURPOSE_MISMATCH.value,
            exc.error_codes,
        )

    def test_error_message_contains_no_customer_values(self) -> None:
        with self.assertRaises(FallbackTemplateError) as caught:
            build_fallback_draft(
                purpose="reengage",
                facts=FOLLOW_UP_FACTS,
                first_name="Asha",
                order_number="ORD-778899",
            )
        message = str(caught.exception)
        self.assertNotIn("Asha", message)
        self.assertNotIn("ORD-778899", message)
        self.assertNotIn("reengage", message)


if __name__ == "__main__":
    unittest.main()
