"""M5 validation and substitution unit tests.

Pure and deterministic: local fixtures only, no database, no network, no
Gemini and no system clock. Every pipeline stage is tested directly and
through :func:`validate_draft_output`.
"""

from __future__ import annotations

import unittest
from decimal import Decimal

from app.services.ai.communication_rules import (
    BODY_MAX_LENGTH,
    BODY_MIN_LENGTH,
    DRAFT_RATIONALE_MAX_LENGTH,
    FIRST_NAME_MAX_LENGTH,
    SUBJECT_MAX_LENGTH,
)
from app.services.ai.validation import (
    HARMLESS_NUMBER_WHITELIST,
    ORDER_NUMBER_MAX_LENGTH,
    DraftOutput,
    DraftValidationResult,
    ValidationErrorCode,
    detect_identity_leak,
    find_forbidden_content,
    lint_human_draft,
    sanitize_substitution_value,
    substitute_placeholders,
    validate_draft_output,
    validate_numbers,
    validate_placeholders,
    validate_schema,
    validate_supporting_facts,
    validate_vocabulary,
)


def codes(issues: object) -> tuple[str, ...]:
    return tuple(issue.code.value for issue in issues)  # type: ignore[attr-defined]


def lint_codes(errors: object) -> tuple[str, ...]:
    return tuple(error.value for error in errors)  # type: ignore[attr-defined]


FOLLOW_UP_FACTS: dict[str, object] = {
    "purpose": "order_follow_up",
    "tone": "friendly",
    "customer_type": "registered",
    "language": "en",
    "order_status": "processing",
    "days_since_order": 5,
    "item_count": 3,
    "items": [{"name": "Cotton Shirt"}, {"name": "Wool Socks"}],
    "issue_type": None,
}

ISSUE_FACTS: dict[str, object] = {
    "purpose": "order_issue_support",
    "tone": "friendly",
    "customer_type": "guest",
    "language": "en",
    "order_status": "on-hold",
    "days_since_order": 2,
    "item_count": 1,
    "items": [],
    "issue_type": "refund_status",
    "refund_amount": Decimal("1720.00"),
    "refund_state": "partial",
    "currency": "INR",
}

WIN_BACK_FACTS: dict[str, object] = {
    "purpose": "win_back",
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

FOLLOW_UP_RAW: dict[str, str] = {
    "subject": "A quick check-in on order {{order_number}}",
    "body": (
        "Hi {{first_name}}, we wanted to check in on your order. It has "
        "been 5 days and the current status is processing. The order "
        "includes 3 items, including Cotton Shirt and Wool Socks. If you "
        "have any questions, just reply to this email. Best regards, "
        "The team"
    ),
    "rationale": "Order follow-up using verified facts.",
}

ISSUE_RAW: dict[str, str] = {
    "subject": "Support with order {{order_number}}",
    "body": (
        "Hi {{first_name}}, thank you for reaching out. It has been 2 days "
        "since you placed the order and the status is on hold. A partial "
        "refund of INR 1,720.00 has been recorded. If you need anything "
        "else, reply to this email. Best regards, The team"
    ),
    "rationale": "Issue support using verified facts.",
}

WIN_BACK_RAW: dict[str, str] = {
    "subject": "We would love to see you again, {{first_name}}",
    "body": (
        "Hi {{first_name}}, we have not seen you in a while. It has been "
        "120 days since your last order and you have placed 3 orders with "
        "us. We would be glad to help with items such as Cotton Shirt. "
        "Just reply if you have any questions. Best regards, The team"
    ),
    "rationale": "Win-back using verified facts.",
}


class ValidationTestCase(unittest.TestCase):
    def assert_codes(
        self,
        issues: object,
        *expected: ValidationErrorCode,
    ) -> None:
        actual = codes(issues)
        for code in expected:
            self.assertIn(code.value, actual)


class TestSchema(ValidationTestCase):
    def test_valid_mapping(self) -> None:
        model, errors = validate_schema(FOLLOW_UP_RAW)
        self.assertEqual(errors, ())
        self.assertIsInstance(model, DraftOutput)
        self.assertEqual(model.subject, FOLLOW_UP_RAW["subject"])

    def test_valid_model_is_returned_unchanged(self) -> None:
        model = DraftOutput(
            subject="Hi",
            body="x" * BODY_MIN_LENGTH,
            rationale="note",
        )
        parsed, errors = validate_schema(model)
        self.assertIs(parsed, model)
        self.assertEqual(errors, ())

    def test_missing_each_field(self) -> None:
        for field in ("subject", "body", "rationale"):
            with self.subTest(field=field):
                raw = dict(FOLLOW_UP_RAW)
                raw.pop(field)
                model, errors = validate_schema(raw)
                self.assertIsNone(model)
                self.assertIn(
                    ValidationErrorCode.SCHEMA_MISSING_FIELD.value,
                    codes(errors),
                )

    def test_empty_subject_is_rejected(self) -> None:
        for subject in ("", "   "):
            with self.subTest(subject=subject):
                raw = dict(FOLLOW_UP_RAW, subject=subject)
                _, errors = validate_schema(raw)
                self.assertEqual(
                    codes(errors),
                    (ValidationErrorCode.SUBJECT_EMPTY.value,),
                )

    def test_empty_body_is_rejected(self) -> None:
        for body in ("", "   "):
            with self.subTest(body=body):
                raw = dict(FOLLOW_UP_RAW, body=body)
                _, errors = validate_schema(raw)
                self.assertEqual(
                    codes(errors),
                    (ValidationErrorCode.BODY_EMPTY.value,),
                )

    def test_subject_boundaries(self) -> None:
        cases = (
            ("x", ()),
            ("x" * SUBJECT_MAX_LENGTH, ()),
            (
                "x" * (SUBJECT_MAX_LENGTH + 1),
                (ValidationErrorCode.SUBJECT_TOO_LONG.value,),
            ),
        )
        for subject, expected in cases:
            with self.subTest(length=len(subject)):
                raw = dict(
                    FOLLOW_UP_RAW,
                    subject=subject,
                    body="x" * BODY_MIN_LENGTH,
                    rationale="",
                )
                _, errors = validate_schema(raw)
                self.assertEqual(codes(errors), expected)

    def test_body_boundaries(self) -> None:
        cases = (
            (
                "x" * (BODY_MIN_LENGTH - 1),
                (ValidationErrorCode.BODY_TOO_SHORT.value,),
            ),
            ("x" * BODY_MIN_LENGTH, ()),
            ("x" * BODY_MAX_LENGTH, ()),
            (
                "x" * (BODY_MAX_LENGTH + 1),
                (ValidationErrorCode.BODY_TOO_LONG.value,),
            ),
        )
        for body, expected in cases:
            with self.subTest(length=len(body)):
                raw = dict(
                    FOLLOW_UP_RAW,
                    subject="Hi",
                    body=body,
                    rationale="",
                )
                _, errors = validate_schema(raw)
                self.assertEqual(codes(errors), expected)

    def test_rationale_boundaries(self) -> None:
        for rationale in ("", "x" * DRAFT_RATIONALE_MAX_LENGTH):
            with self.subTest(length=len(rationale)):
                raw = dict(
                    FOLLOW_UP_RAW,
                    body="x" * BODY_MIN_LENGTH,
                    rationale=rationale,
                )
                _, errors = validate_schema(raw)
                self.assertEqual(errors, ())

        raw = dict(
            FOLLOW_UP_RAW,
            body="x" * BODY_MIN_LENGTH,
            rationale="x" * (DRAFT_RATIONALE_MAX_LENGTH + 1),
        )
        _, errors = validate_schema(raw)
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.RATIONALE_TOO_LONG.value,),
        )

    def test_unexpected_field_is_rejected(self) -> None:
        raw = dict(FOLLOW_UP_RAW, supporting_facts=["days_since_order"])
        model, errors = validate_schema(raw)
        self.assertIsNone(model)
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.SCHEMA_UNEXPECTED_FIELD.value,),
        )

    def test_non_string_field_is_rejected(self) -> None:
        raw = dict(FOLLOW_UP_RAW, subject=123)
        model, errors = validate_schema(raw)
        self.assertIsNone(model)
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.SCHEMA_INVALID_FIELD.value,),
        )

    def test_non_mapping_is_rejected(self) -> None:
        for raw in (None, "text", [], 42):
            with self.subTest(raw=raw):
                model, errors = validate_schema(raw)
                self.assertIsNone(model)
                self.assertEqual(
                    codes(errors),
                    (ValidationErrorCode.SCHEMA_INVALID.value,),
                )

    def test_text_is_trimmed(self) -> None:
        raw = {
            "subject": "  Hi  ",
            "body": "  " + "x" * BODY_MIN_LENGTH + "  ",
            "rationale": "  note  ",
        }
        model, errors = validate_schema(raw)
        self.assertEqual(errors, ())
        assert model is not None
        self.assertEqual(model.subject, "Hi")
        self.assertEqual(model.body, "x" * BODY_MIN_LENGTH)
        self.assertEqual(model.rationale, "note")


class TestHumanDraftLint(ValidationTestCase):
    """M7 light lint: no facts/number/PII pipeline, only the safe basics."""

    def test_valid_content_is_trimmed(self) -> None:
        result = lint_human_draft(
            subject="  Hello  ",
            body="  Short human body.  ",
        )

        self.assertTrue(result.valid)
        self.assertEqual(result.subject, "Hello")
        self.assertEqual(result.body, "Short human body.")

    def test_short_body_is_allowed_even_below_the_m5_minimum(self) -> None:
        result = lint_human_draft(subject="Hi", body="Ok.")

        self.assertTrue(result.valid)

    def test_omitted_fields_are_not_validated(self) -> None:
        result = lint_human_draft(body="Only the body changed.")

        self.assertTrue(result.valid)
        self.assertIsNone(result.subject)

    def test_required_fields_are_checked_for_approve(self) -> None:
        result = lint_human_draft(
            subject=None,
            body="Present body.",
            require_subject=True,
        )

        self.assertFalse(result.valid)
        self.assertEqual(
            lint_codes(result.errors),
            ("subject_empty",),
        )

        result = lint_human_draft(
            subject="Present subject",
            body=None,
            require_body=True,
        )

        self.assertFalse(result.valid)
        self.assertEqual(lint_codes(result.errors), ("body_empty",))

    def test_empty_and_whitespace_values_are_rejected(self) -> None:
        result = lint_human_draft(subject="   ", body="\n\t ")

        self.assertFalse(result.valid)
        self.assertEqual(
            lint_codes(result.errors),
            ("subject_empty", "body_empty"),
        )

    def test_length_limits_are_enforced(self) -> None:
        result = lint_human_draft(
            subject="s" * (SUBJECT_MAX_LENGTH + 1),
            body="b" * (BODY_MAX_LENGTH + 1),
        )

        self.assertFalse(result.valid)
        self.assertEqual(
            lint_codes(result.errors),
            ("subject_too_long", "body_too_long"),
        )

        result = lint_human_draft(
            subject="s" * SUBJECT_MAX_LENGTH,
            body="b" * BODY_MAX_LENGTH,
        )

        self.assertTrue(result.valid)

    def test_leftover_template_braces_are_rejected(self) -> None:
        for value in ("{{first_name}}", "Hello }}", "{{unclosed"):
            with self.subTest(value=value):
                result = lint_human_draft(subject="Subject", body=value)
                self.assertFalse(result.valid)
                self.assertIn(
                    "placeholder_stray_brace",
                    lint_codes(result.errors),
                )

    def test_human_content_may_contain_discount_wording(self) -> None:
        result = lint_human_draft(
            subject="A one-time offer",
            body="Use this discount code at checkout if you like.",
        )

        self.assertTrue(result.valid)


class TestVocabulary(ValidationTestCase):
    def test_valid_order_follow_up(self) -> None:
        errors = validate_vocabulary(
            purpose="order_follow_up",
            tone="friendly",
            facts=FOLLOW_UP_FACTS,
        )
        self.assertEqual(errors, ())

    def test_valid_issue_support(self) -> None:
        errors = validate_vocabulary(
            purpose="order_issue_support",
            tone="friendly",
            issue_type="refund_status",
            facts=ISSUE_FACTS,
        )
        self.assertEqual(errors, ())

    def test_valid_win_back(self) -> None:
        errors = validate_vocabulary(
            purpose="win_back",
            tone="friendly",
            facts=WIN_BACK_FACTS,
        )
        self.assertEqual(errors, ())

    def test_invalid_purpose(self) -> None:
        errors = validate_vocabulary(
            purpose="promotion",
            facts=FOLLOW_UP_FACTS,
        )
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.VOCABULARY_INVALID_PURPOSE.value,),
        )

    def test_invalid_tone(self) -> None:
        errors = validate_vocabulary(
            purpose="order_follow_up",
            tone="angry",
            facts=FOLLOW_UP_FACTS,
        )
        self.assert_codes(errors, ValidationErrorCode.VOCABULARY_INVALID_TONE)

    def test_tone_must_match_facts(self) -> None:
        errors = validate_vocabulary(
            purpose="order_follow_up",
            tone="professional",
            facts=FOLLOW_UP_FACTS,
        )
        self.assert_codes(errors, ValidationErrorCode.VOCABULARY_TONE_MISMATCH)

    def test_invalid_issue_type(self) -> None:
        errors = validate_vocabulary(
            purpose="order_issue_support",
            issue_type="not_an_issue",
            facts=ISSUE_FACTS,
        )
        self.assert_codes(
            errors,
            ValidationErrorCode.VOCABULARY_INVALID_ISSUE_TYPE,
        )

    def test_issue_type_is_required(self) -> None:
        errors = validate_vocabulary(
            purpose="order_issue_support",
            facts=ISSUE_FACTS,
        )
        self.assert_codes(
            errors,
            ValidationErrorCode.VOCABULARY_ISSUE_TYPE_REQUIRED,
        )

    def test_issue_type_is_not_allowed_for_follow_up(self) -> None:
        errors = validate_vocabulary(
            purpose="order_follow_up",
            issue_type="general_update",
            facts=FOLLOW_UP_FACTS,
        )
        self.assert_codes(
            errors,
            ValidationErrorCode.VOCABULARY_ISSUE_TYPE_NOT_ALLOWED,
        )

    def test_issue_type_must_match_facts(self) -> None:
        errors = validate_vocabulary(
            purpose="order_issue_support",
            issue_type="general_update",
            facts=ISSUE_FACTS,
        )
        self.assert_codes(
            errors,
            ValidationErrorCode.VOCABULARY_ISSUE_TYPE_MISMATCH,
        )

    def test_facts_purpose_must_match(self) -> None:
        errors = validate_vocabulary(
            purpose="order_follow_up",
            facts=WIN_BACK_FACTS,
        )
        self.assert_codes(
            errors,
            ValidationErrorCode.VOCABULARY_FACTS_PURPOSE_MISMATCH,
        )

    def test_invalid_action(self) -> None:
        errors = validate_vocabulary(
            purpose="win_back",
            action="send_email",
            facts=WIN_BACK_FACTS,
        )
        self.assert_codes(
            errors,
            ValidationErrorCode.VOCABULARY_INVALID_ACTION,
        )

    def test_valid_action(self) -> None:
        errors = validate_vocabulary(
            purpose="win_back",
            action="draft_win_back",
            facts=WIN_BACK_FACTS,
        )
        self.assertEqual(errors, ())

    def test_supporting_facts_known_keys(self) -> None:
        errors = validate_supporting_facts(
            ("days_since_order", "net_orders"),
            FOLLOW_UP_FACTS,
        )
        self.assertEqual(errors, ())

    def test_supporting_facts_unknown_keys(self) -> None:
        errors = validate_supporting_facts(
            ("days_since_order", "invented_key", 42),
            FOLLOW_UP_FACTS,
        )
        self.assertEqual(
            codes(errors),
            (
                ValidationErrorCode.VOCABULARY_UNKNOWN_SUPPORTING_FACT.value,
                ValidationErrorCode.VOCABULARY_UNKNOWN_SUPPORTING_FACT.value,
            ),
        )

    def test_supporting_facts_without_facts(self) -> None:
        errors = validate_supporting_facts(("days_since_order",), None)
        self.assert_codes(
            errors,
            ValidationErrorCode.VOCABULARY_UNKNOWN_SUPPORTING_FACT,
        )


class TestPlaceholders(ValidationTestCase):
    def test_first_name_is_valid_for_every_purpose(self) -> None:
        for purpose in (
            "order_follow_up",
            "order_issue_support",
            "win_back",
        ):
            with self.subTest(purpose=purpose):
                self.assertEqual(
                    validate_placeholders(
                        "Hi {{first_name}}",
                        purpose=purpose,
                    ),
                    (),
                )

    def test_order_number_is_valid_for_order_purposes(self) -> None:
        for purpose in ("order_follow_up", "order_issue_support"):
            with self.subTest(purpose=purpose):
                self.assertEqual(
                    validate_placeholders(
                        "Order {{order_number}}",
                        purpose=purpose,
                    ),
                    (),
                )

    def test_order_number_is_rejected_for_win_back(self) -> None:
        errors = validate_placeholders(
            "Order {{order_number}}",
            purpose="win_back",
        )
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.PLACEHOLDER_NOT_ALLOWED.value,),
        )

    def test_unknown_placeholder_is_rejected(self) -> None:
        for token in ("{{last_name}}", "{{email}}", "{{coupon_code}}"):
            with self.subTest(token=token):
                errors = validate_placeholders(
                    f"Hello {token}",
                    purpose="win_back",
                )
                self.assertEqual(
                    codes(errors),
                    (ValidationErrorCode.PLACEHOLDER_UNKNOWN.value,),
                )

    def test_store_name_placeholder_is_rejected(self) -> None:
        errors = validate_placeholders(
            "Hello {{store_name}}",
            purpose="order_follow_up",
        )
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.PLACEHOLDER_STORE_NAME.value,),
        )

    def test_stray_and_unmatched_braces_are_rejected(self) -> None:
        for text in (
            "Hello {name}",
            "Hello {{first_name}",
            "Hello {{first_name}}}",
            "Hello {{ {{first_name}} }}",
            "Hello }}",
        ):
            with self.subTest(text=text):
                errors = validate_placeholders(
                    text,
                    purpose="order_follow_up",
                )
                self.assertIn(
                    ValidationErrorCode.PLACEHOLDER_STRAY_BRACE.value,
                    codes(errors),
                )

    def test_multiple_valid_placeholders(self) -> None:
        errors = validate_placeholders(
            "{{first_name}}, your order {{order_number}} is ready",
            purpose="order_follow_up",
        )
        self.assertEqual(errors, ())

    def test_invalid_purpose(self) -> None:
        errors = validate_placeholders(
            "{{first_name}}",
            purpose="promotion",
        )
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.VOCABULARY_INVALID_PURPOSE.value,),
        )


class TestNumbers(ValidationTestCase):
    def setUp(self) -> None:
        self.follow_up = {
            "purpose": "order_follow_up",
            "days_since_order": 5,
            "item_count": 3,
            "items": [{"name": "Vitamin B12 5000 IU"}],
        }
        self.refund = {
            "purpose": "order_issue_support",
            "issue_type": "refund_status",
            "refund_amount": Decimal("1720.00"),
            "currency": "INR",
            "days_since_order": 2,
            "item_count": 1,
            "items": [],
        }
        self.win_back = {
            "purpose": "win_back",
            "net_orders": 3,
            "days_since_last_order": 120,
            "purchased_products": [],
        }

    def assert_number_codes(
        self,
        text: str,
        *,
        purpose: str,
        facts: object,
        expected: tuple[str, ...],
    ) -> None:
        errors = validate_numbers(text, purpose=purpose, facts=facts)
        self.assertEqual(codes(errors), expected)

    def test_verified_integers_are_allowed(self) -> None:
        for text in ("5 days", "3 items", "5", "3"):
            with self.subTest(text=text):
                self.assert_number_codes(
                    text,
                    purpose="order_follow_up",
                    facts=self.follow_up,
                    expected=(),
                )

    def test_equivalent_decimals_are_allowed(self) -> None:
        for text in ("5.0", "5.00", "5.0000", "5.000000"):
            with self.subTest(text=text):
                self.assert_number_codes(
                    text,
                    purpose="order_follow_up",
                    facts=self.follow_up,
                    expected=(),
                )

    def test_numbers_inside_fact_strings_are_allowed(self) -> None:
        for text in ("Vitamin B12 5000 IU", "B12", "5000", "5,000"):
            with self.subTest(text=text):
                self.assert_number_codes(
                    text,
                    purpose="order_follow_up",
                    facts=self.follow_up,
                    expected=(),
                )

    def test_invented_numbers_are_rejected(self) -> None:
        for text in ("7 days", "6 items", "1,721", "123456"):
            with self.subTest(text=text):
                self.assert_number_codes(
                    text,
                    purpose="order_follow_up",
                    facts=self.follow_up,
                    expected=(ValidationErrorCode.NUMBER_NOT_ALLOWED.value,),
                )

    def test_unrelated_fact_numbers_do_not_authorize_claims(self) -> None:
        facts = dict(
            self.follow_up,
            refund_amount=Decimal("1720.00"),
            net_orders=42,
            days_since_last_order=99,
            rfm={
                "recency": 1,
                "frequency": 2,
                "monetary": 3,
                "total": 6,
            },
            purchased_products=[{"name": "Widget 77", "units": 8}],
            items=[{"name": "Vitamin B12 5000 IU", "price": 66}],
        )
        for text in ("42", "99", "1720", "77", "8", "6", "66"):
            with self.subTest(text=text):
                self.assert_number_codes(
                    text,
                    purpose="order_follow_up",
                    facts=facts,
                    expected=(
                        ValidationErrorCode.NUMBER_NOT_ALLOWED.value,
                    ),
                )

    def test_win_back_does_not_use_order_fact_numbers(self) -> None:
        facts = dict(
            self.win_back,
            days_since_order=8,
            item_count=9,
            items=[{"name": "Widget 77"}],
            refund_amount=Decimal("7.00"),
            currency="INR",
        )
        for text in ("8", "9", "7", "77"):
            with self.subTest(text=text):
                self.assert_number_codes(
                    text,
                    purpose="win_back",
                    facts=facts,
                    expected=(
                        ValidationErrorCode.NUMBER_NOT_ALLOWED.value,
                    ),
                )

    def test_issue_support_does_not_use_win_back_numbers(self) -> None:
        facts = dict(
            self.refund,
            net_orders=42,
            days_since_last_order=99,
            purchased_products=[{"name": "Widget 77", "units": 8}],
        )
        for text in ("42", "99", "77", "8"):
            with self.subTest(text=text):
                self.assert_number_codes(
                    text,
                    purpose="order_issue_support",
                    facts=facts,
                    expected=(
                        ValidationErrorCode.NUMBER_NOT_ALLOWED.value,
                    ),
                )

    def test_other_issue_types_cannot_quote_plain_refund_amount(self) -> None:
        facts = {
            "purpose": "order_issue_support",
            "issue_type": "general_update",
            "refund_amount": Decimal("1720.00"),
            "currency": "INR",
            "days_since_order": 2,
            "item_count": 1,
            "items": [],
        }
        self.assert_number_codes(
            "1720",
            purpose="order_issue_support",
            facts=facts,
            expected=(ValidationErrorCode.NUMBER_NOT_ALLOWED.value,),
        )

    def test_order_number_in_facts_does_not_authorize_raw_digits(self) -> None:
        facts = dict(self.follow_up, order_number="ORD-778899")
        self.assert_number_codes(
            "ORD-778899",
            purpose="order_follow_up",
            facts=facts,
            expected=(ValidationErrorCode.NUMBER_NOT_ALLOWED.value,),
        )

    def test_negative_numbers_are_rejected(self) -> None:
        self.assert_number_codes(
            "-5 days",
            purpose="order_follow_up",
            facts=self.follow_up,
            expected=(ValidationErrorCode.NUMBER_NOT_ALLOWED.value,),
        )

    def test_harmless_zero_is_allowed(self) -> None:
        self.assertIn(Decimal("0"), HARMLESS_NUMBER_WHITELIST)
        self.assert_number_codes(
            "0 days",
            purpose="order_follow_up",
            facts=self.follow_up,
            expected=(),
        )

    def test_percentages_are_rejected(self) -> None:
        for text in ("50%", "50 percent", "50 per cent", "5 %"):
            with self.subTest(text=text):
                self.assert_number_codes(
                    text,
                    purpose="order_follow_up",
                    facts=self.follow_up,
                    expected=(ValidationErrorCode.NUMBER_PERCENTAGE.value,),
                )

    def test_percentage_is_rejected_even_when_base_number_is_a_fact(self) -> None:
        errors = validate_numbers(
            "5%",
            purpose="order_follow_up",
            facts=self.follow_up,
        )
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.NUMBER_PERCENTAGE.value,),
        )

    def test_money_formats_normalize_for_refund_facts(self) -> None:
        for text in (
            "\u20b91,720.00",
            "Rs. 1720",
            "Rs.1720.00",
            "INR 1720",
            "1720 INR",
            "1,720.00",
            "1720.0000",
        ):
            with self.subTest(text=ascii(text)):
                self.assert_number_codes(
                    text,
                    purpose="order_issue_support",
                    facts=self.refund,
                    expected=(),
                )

    def test_alternate_currency_symbol_from_facts(self) -> None:
        euro_facts = dict(
            self.refund,
            currency="EUR",
        )
        self.assert_number_codes(
            "\u20ac1,720.00",
            purpose="order_issue_support",
            facts=euro_facts,
            expected=(),
        )

    def test_wrong_currency_is_rejected(self) -> None:
        for text in ("$1720", "\u20b91720", "USD 1720"):
            with self.subTest(text=ascii(text)):
                self.assert_number_codes(
                    text,
                    purpose="order_issue_support",
                    facts=dict(self.refund, currency="EUR"),
                    expected=(
                        ValidationErrorCode.NUMBER_CURRENCY_MISMATCH.value,
                    ),
                )

    def test_unsupported_currency_code_is_rejected(self) -> None:
        for text in ("GBP 1720", "1720 GBP", "AUD 1,720.00", "gbp 1720"):
            with self.subTest(text=ascii(text)):
                self.assert_number_codes(
                    text,
                    purpose="order_issue_support",
                    facts=self.refund,
                    expected=(
                        ValidationErrorCode.NUMBER_CURRENCY_MISMATCH.value,
                    ),
                )

    def test_currency_markers_are_normalized(self) -> None:
        usd_facts = dict(self.refund, currency="USD")
        for text in ("usd 1720", "$1720", "1720 usd"):
            with self.subTest(text=ascii(text)):
                self.assert_number_codes(
                    text,
                    purpose="order_issue_support",
                    facts=usd_facts,
                    expected=(),
                )

    def test_currency_from_facts_is_supported(self) -> None:
        facts = dict(self.refund, currency="XAF")
        self.assert_number_codes(
            "XAF 1720",
            purpose="order_issue_support",
            facts=facts,
            expected=(),
        )

    def test_conflicting_currency_markers_are_rejected(self) -> None:
        for text in ("INR 1720 USD", "USD 1720 INR"):
            with self.subTest(text=text):
                self.assert_number_codes(
                    text,
                    purpose="order_issue_support",
                    facts=self.refund,
                    expected=(
                        ValidationErrorCode.NUMBER_CURRENCY_MISMATCH.value,
                    ),
                )

    def test_unsupported_currency_without_refund_facts_is_rejected(
        self,
    ) -> None:
        for text in ("GBP 5", "5 GBP"):
            with self.subTest(text=text):
                self.assert_number_codes(
                    text,
                    purpose="order_follow_up",
                    facts=self.follow_up,
                    expected=(
                        ValidationErrorCode.NUMBER_MONEY_NOT_ALLOWED.value,
                    ),
                )

    def test_invented_refund_amount_is_rejected(self) -> None:
        self.assert_number_codes(
            "\u20b91,721.00",
            purpose="order_issue_support",
            facts=self.refund,
            expected=(ValidationErrorCode.NUMBER_MONEY_NOT_ALLOWED.value,),
        )

    def test_money_is_not_allowed_without_refund_facts(self) -> None:
        for purpose, facts, text in (
            ("order_follow_up", self.follow_up, "\u20b95"),
            ("win_back", self.win_back, "\u20b93"),
            ("win_back", self.win_back, "$120"),
        ):
            with self.subTest(purpose=purpose, text=ascii(text)):
                self.assert_number_codes(
                    text,
                    purpose=purpose,
                    facts=facts,
                    expected=(
                        ValidationErrorCode.NUMBER_MONEY_NOT_ALLOWED.value,
                    ),
                )

    def test_other_issue_types_cannot_quote_money(self) -> None:
        facts = {
            "purpose": "order_issue_support",
            "issue_type": "general_update",
            "refund_amount": None,
            "currency": None,
            "days_since_order": 2,
            "item_count": 1,
            "items": [],
        }
        self.assert_number_codes(
            "INR 1720",
            purpose="order_issue_support",
            facts=facts,
            expected=(ValidationErrorCode.NUMBER_MONEY_NOT_ALLOWED.value,),
        )

    def test_invented_delivery_time_is_rejected(self) -> None:
        self.assert_number_codes(
            "It will arrive in 3 days.",
            purpose="order_follow_up",
            facts=self.follow_up,
            expected=(ValidationErrorCode.NUMBER_NOT_ALLOWED.value,),
        )

    def test_invented_discount_is_rejected(self) -> None:
        errors = validate_numbers(
            "Save 20% off today.",
            purpose="order_follow_up",
            facts=self.follow_up,
        )
        self.assertIn(
            ValidationErrorCode.NUMBER_PERCENTAGE.value,
            codes(errors),
        )

    def test_extra_allowed_values_cover_substitution(self) -> None:
        self.assert_number_codes(
            "Order ORD-778899",
            purpose="order_follow_up",
            facts=self.follow_up,
            expected=(ValidationErrorCode.NUMBER_NOT_ALLOWED.value,),
        )
        errors = validate_numbers(
            "Order ORD-778899",
            purpose="order_follow_up",
            facts=self.follow_up,
            extra_allowed_values=("ORD-778899",),
        )
        self.assertEqual(errors, ())

    def test_invalid_purpose(self) -> None:
        errors = validate_numbers(
            "5",
            purpose="promotion",
            facts=self.follow_up,
        )
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.VOCABULARY_INVALID_PURPOSE.value,),
        )


class TestForbiddenContent(ValidationTestCase):
    def test_url_is_rejected(self) -> None:
        for text in (
            "See https://example.test/order",
            "Visit www.example.test",
        ):
            with self.subTest(text=text):
                errors = find_forbidden_content(text)
                self.assert_codes(errors, ValidationErrorCode.FORBIDDEN_URL)

    def test_email_is_rejected(self) -> None:
        errors = find_forbidden_content("Write to help@example.test")
        self.assert_codes(errors, ValidationErrorCode.FORBIDDEN_EMAIL)

    def test_phone_is_rejected(self) -> None:
        errors = find_forbidden_content("Call +1 555 010 2030")
        self.assert_codes(errors, ValidationErrorCode.FORBIDDEN_PHONE)

    def test_uuid_is_rejected(self) -> None:
        errors = find_forbidden_content(
            "Reference 00000000-0000-4000-8000-000000000101"
        )
        self.assert_codes(
            errors,
            ValidationErrorCode.FORBIDDEN_IDENTIFIER,
        )

    def test_commercial_terms_are_rejected(self) -> None:
        for text in (
            "A special discount for you",
            "Use this coupon",
            "Your voucher is ready",
            "A promo just for you",
            "Enjoy 20% off",
            "Free shipping on us",
            "Discounted items",
        ):
            with self.subTest(text=text):
                errors = find_forbidden_content(text)
                self.assert_codes(
                    errors,
                    ValidationErrorCode.FORBIDDEN_COMMERCIAL_TERM,
                )

    def test_meta_ai_phrases_are_rejected(self) -> None:
        for text in (
            "As an AI, I can help",
            "I cannot do that",
            "I am unable to help",
            "I'm unable to share that",
        ):
            with self.subTest(text=text):
                errors = find_forbidden_content(text)
                self.assert_codes(
                    errors,
                    ValidationErrorCode.FORBIDDEN_META_PHRASE,
                )

    def test_control_characters_are_rejected(self) -> None:
        errors = find_forbidden_content("Hello\x01there")
        self.assert_codes(
            errors,
            ValidationErrorCode.FORBIDDEN_CONTROL_CHARACTER,
        )

    def test_newlines_and_tabs_are_allowed(self) -> None:
        self.assertEqual(find_forbidden_content("Line one\nLine two\tend"), ())

    def test_ordinary_text_is_allowed(self) -> None:
        for text in (
            "As an airline, we understand",
            "This prompt is not for you",
            "The team is here to help",
            "This is the best product",
        ):
            with self.subTest(text=text):
                self.assertEqual(find_forbidden_content(text), ())


class TestIdentityLeak(ValidationTestCase):
    def test_first_name_is_rejected(self) -> None:
        errors = detect_identity_leak(
            "Hi Asha, welcome back",
            first_name="Asha",
        )
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.IDENTITY_LEAK.value,),
        )

    def test_last_name_is_rejected(self) -> None:
        errors = detect_identity_leak(
            "Hello Rao family",
            last_name="Rao",
        )
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.IDENTITY_LEAK.value,),
        )

    def test_extra_identity_names_from_facts_are_rejected(self) -> None:
        errors = detect_identity_leak(
            "Hello Asha",
            extra_names=("Asha",),
        )
        self.assertEqual(
            codes(errors),
            (ValidationErrorCode.IDENTITY_LEAK.value,),
        )

    def test_match_is_case_insensitive(self) -> None:
        errors = detect_identity_leak(
            "Hi aShA",
            first_name="Asha",
        )
        self.assert_codes(errors, ValidationErrorCode.IDENTITY_LEAK)

    def test_placeholder_is_not_rejected(self) -> None:
        errors = detect_identity_leak(
            "Hi {{first_name}}, your order {{order_number}} is ready",
            first_name="Asha",
            last_name="Rao",
        )
        self.assertEqual(errors, ())

    def test_unrelated_text_is_allowed(self) -> None:
        errors = detect_identity_leak(
            "Hi there, we wanted to check in.",
            first_name="Asha",
            last_name="Rao",
        )
        self.assertEqual(errors, ())

    def test_word_boundaries_are_respected(self) -> None:
        errors = detect_identity_leak(
            "The Ashalogical study is unrelated",
            first_name="Asha",
        )
        self.assertEqual(errors, ())

    def test_apostrophe_name_is_detected(self) -> None:
        errors = detect_identity_leak(
            "Thanks O'Brien",
            last_name="O'Brien",
        )
        self.assert_codes(errors, ValidationErrorCode.IDENTITY_LEAK)

    def test_short_name_token_is_detected(self) -> None:
        errors = detect_identity_leak("Hi Al", first_name="Al")
        self.assert_codes(errors, ValidationErrorCode.IDENTITY_LEAK)

    def test_store_identity_tokens_are_ignored(self) -> None:
        for name in ("The", "Team"):
            with self.subTest(name=name):
                errors = detect_identity_leak(
                    "Best regards, The team",
                    first_name=name,
                )
                self.assertEqual(errors, ())

    def test_error_does_not_contain_the_name(self) -> None:
        errors = detect_identity_leak(
            "Hi Asha",
            first_name="Asha",
        )
        rendered = " ".join(
            f"{issue.code.value} {issue.field}" for issue in errors
        )
        self.assertNotIn("Asha", rendered)


class TestSubstitution(ValidationTestCase):
    def test_normal_first_name(self) -> None:
        result = substitute_placeholders(
            "Hi {{first_name}}, welcome",
            purpose="win_back",
            first_name="Asha",
        )
        self.assertEqual(result.text, "Hi Asha, welcome")
        self.assertTrue(result.used_first_name)
        self.assertFalse(result.name_fallback_used)
        self.assertEqual(result.errors, ())

    def test_empty_first_name_becomes_there(self) -> None:
        for value in (None, "", "   "):
            with self.subTest(value=value):
                result = substitute_placeholders(
                    "Hi {{first_name}}",
                    purpose="win_back",
                    first_name=value,
                )
                self.assertEqual(result.text, "Hi there")
                self.assertTrue(result.name_fallback_used)

    def test_name_with_braces_cannot_create_a_template(self) -> None:
        result = substitute_placeholders(
            "Hi {{first_name}}",
            purpose="win_back",
            first_name="{{evil}} and {{first_name}}",
        )
        self.assertNotIn("{{", result.text)
        self.assertNotIn("}}", result.text)
        self.assertIn("evil", result.text)
        self.assertEqual(result.errors, ())

    def test_name_with_control_characters_is_sanitized(self) -> None:
        result = substitute_placeholders(
            "Hi {{first_name}}",
            purpose="win_back",
            first_name="A\x01sha\nRao",
        )
        self.assertNotIn("\x01", result.text)
        self.assertNotIn("\n", result.text)
        self.assertEqual(result.text, "Hi A sha Rao")

    def test_very_long_name_is_truncated(self) -> None:
        result = substitute_placeholders(
            "Hi {{first_name}}",
            purpose="win_back",
            first_name="A" * 80,
        )
        self.assertEqual(result.text, "Hi " + "A" * FIRST_NAME_MAX_LENGTH)

    def test_order_number_is_substituted_for_order_purposes(self) -> None:
        for purpose in ("order_follow_up", "order_issue_support"):
            with self.subTest(purpose=purpose):
                result = substitute_placeholders(
                    "Order {{order_number}}",
                    purpose=purpose,
                    order_number="ORD-778899",
                )
                self.assertEqual(result.text, "Order ORD-778899")
                self.assertTrue(result.used_order_number)
                self.assertEqual(result.errors, ())

    def test_order_number_is_not_substituted_for_win_back(self) -> None:
        result = substitute_placeholders(
            "Order {{order_number}}",
            purpose="win_back",
            order_number="ORD-778899",
        )
        self.assertEqual(result.text, "Order {{order_number}}")
        self.assertFalse(result.used_order_number)
        self.assertEqual(
            codes(result.errors),
            (ValidationErrorCode.PLACEHOLDER_NOT_ALLOWED.value,),
        )

    def test_missing_order_number_is_reported(self) -> None:
        result = substitute_placeholders(
            "Order {{order_number}}",
            purpose="order_follow_up",
            order_number=None,
        )
        self.assertIn("{{order_number}}", result.text)
        self.assertFalse(result.used_order_number)
        self.assertEqual(
            codes(result.errors),
            (
                ValidationErrorCode.SUBSTITUTION_ORDER_NUMBER_UNAVAILABLE.value,
            ),
        )

    def test_store_placeholder_is_reported(self) -> None:
        result = substitute_placeholders(
            "Hello {{store_name}}",
            purpose="order_follow_up",
        )
        self.assertEqual(
            codes(result.errors),
            (ValidationErrorCode.PLACEHOLDER_STORE_NAME.value,),
        )

    def test_unknown_placeholder_is_reported(self) -> None:
        result = substitute_placeholders(
            "Hello {{last_name}}",
            purpose="order_follow_up",
        )
        self.assertEqual(
            codes(result.errors),
            (ValidationErrorCode.PLACEHOLDER_UNKNOWN.value,),
        )

    def test_invalid_purpose_is_reported(self) -> None:
        result = substitute_placeholders(
            "Hi {{first_name}}",
            purpose="promotion",
            first_name="Asha",
        )
        self.assertEqual(
            codes(result.errors),
            (ValidationErrorCode.SUBSTITUTION_INVALID_PURPOSE.value,),
        )
        self.assertEqual(result.text, "Hi {{first_name}}")

    def test_non_string_text_raises(self) -> None:
        with self.assertRaises(TypeError):
            substitute_placeholders(123, purpose="win_back")  # type: ignore[arg-type]

    def test_sanitize_non_string_uses_fallback(self) -> None:
        self.assertEqual(
            sanitize_substitution_value(
                42,
                max_length=10,
                fallback="there",
            ),
            "there",
        )

    def test_very_long_order_number_is_truncated(self) -> None:
        value = "1" * (ORDER_NUMBER_MAX_LENGTH + 20)
        cleaned = sanitize_substitution_value(
            value,
            max_length=ORDER_NUMBER_MAX_LENGTH,
        )
        self.assertEqual(len(cleaned), ORDER_NUMBER_MAX_LENGTH)


class TestValidationResult(ValidationTestCase):
    def test_valid_result(self) -> None:
        model = DraftOutput(
            subject="Hi",
            body="x" * BODY_MIN_LENGTH,
            rationale="",
        )
        result = DraftValidationResult(
            valid=True,
            output=model,
            generated=model,
        )
        self.assertTrue(result)
        self.assertEqual(result.error_codes, ())

    def test_invalid_result(self) -> None:
        _, schema_errors = validate_schema({})
        result = DraftValidationResult(
            valid=False,
            output=None,
            generated=None,
            errors=schema_errors,
        )
        self.assertFalse(result)

    def test_valid_result_requires_output(self) -> None:
        with self.assertRaises(ValueError):
            DraftValidationResult(
                valid=True,
                output=None,
                generated=None,
            )

    def test_invalid_result_forbids_output(self) -> None:
        model = DraftOutput(
            subject="Hi",
            body="x" * BODY_MIN_LENGTH,
            rationale="",
        )
        with self.assertRaises(ValueError):
            DraftValidationResult(
                valid=False,
                output=model,
                generated=model,
                errors=(),
            )

    def test_error_codes_are_deduplicated_in_order(self) -> None:
        from app.services.ai.validation import ValidationIssue

        result = DraftValidationResult(
            valid=False,
            output=None,
            generated=None,
            errors=(
                ValidationIssue(ValidationErrorCode.IDENTITY_LEAK, "subject"),
                ValidationIssue(ValidationErrorCode.IDENTITY_LEAK, "body"),
                ValidationIssue(ValidationErrorCode.FORBIDDEN_URL, "body"),
            ),
        )
        self.assertEqual(
            result.error_codes,
            (
                ValidationErrorCode.IDENTITY_LEAK.value,
                ValidationErrorCode.FORBIDDEN_URL.value,
            ),
        )


class TestPipeline(ValidationTestCase):
    def test_valid_order_follow_up(self) -> None:
        result = validate_draft_output(
            FOLLOW_UP_RAW,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
            tone="friendly",
            first_name="Asha",
            last_name="Rao",
            order_number="ORD-778899",
        )
        self.assertTrue(result.valid)
        self.assertEqual(result.error_codes, ())
        self.assertTrue(result.substituted)
        assert result.output is not None
        assert result.generated is not None
        self.assertIn("Asha", result.output.subject + result.output.body)
        self.assertIn("ORD-778899", result.output.subject)
        self.assertNotIn("{{", result.output.body)
        self.assertNotIn("Asha", result.generated.body)
        self.assertIn("{{first_name}}", result.generated.body)

    def test_valid_issue_support(self) -> None:
        result = validate_draft_output(
            ISSUE_RAW,
            purpose="order_issue_support",
            facts=ISSUE_FACTS,
            tone="friendly",
            issue_type="refund_status",
            first_name="Asha",
            order_number="ORD-778899",
        )
        self.assertTrue(result.valid)
        assert result.output is not None
        self.assertIn("INR 1,720.00", result.output.body)

    def test_valid_win_back(self) -> None:
        result = validate_draft_output(
            WIN_BACK_RAW,
            purpose="win_back",
            facts=WIN_BACK_FACTS,
            tone="friendly",
            first_name="Asha",
            order_number="ORD-778899",
        )
        self.assertTrue(result.valid)
        assert result.output is not None
        self.assertEqual(result.output.subject, "We would love to see you again, Asha")
        self.assertNotIn("ORD-778899", result.output.body)

    def test_substitute_false_keeps_placeholders(self) -> None:
        result = validate_draft_output(
            FOLLOW_UP_RAW,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
            tone="friendly",
            first_name="Asha",
            order_number="ORD-778899",
            substitute=False,
        )
        self.assertTrue(result.valid)
        self.assertFalse(result.substituted)
        assert result.output is not None
        self.assertIn("{{first_name}}", result.output.body)

    def test_invalid_schema_has_no_generated_model(self) -> None:
        raw = dict(FOLLOW_UP_RAW)
        raw.pop("body")
        result = validate_draft_output(
            raw,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
        )
        self.assertFalse(result.valid)
        self.assertIsNone(result.generated)
        self.assertIsNone(result.output)
        self.assertIn(
            ValidationErrorCode.SCHEMA_MISSING_FIELD.value,
            result.error_codes,
        )

    def test_invalid_vocabulary(self) -> None:
        result = validate_draft_output(
            FOLLOW_UP_RAW,
            purpose="promotion",
            facts=FOLLOW_UP_FACTS,
        )
        self.assertFalse(result.valid)
        self.assertIn(
            ValidationErrorCode.VOCABULARY_INVALID_PURPOSE.value,
            result.error_codes,
        )

    def test_store_placeholder_fails(self) -> None:
        raw = dict(FOLLOW_UP_RAW, subject="Hello {{store_name}}")
        result = validate_draft_output(
            raw,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
            tone="friendly",
            first_name="Asha",
            order_number="ORD-778899",
        )
        self.assertFalse(result.valid)
        self.assertIn(
            ValidationErrorCode.PLACEHOLDER_STORE_NAME.value,
            result.error_codes,
        )

    def test_invented_number_fails(self) -> None:
        raw = dict(
            FOLLOW_UP_RAW,
            body=FOLLOW_UP_RAW["body"].replace("5 days", "7 days"),
        )
        result = validate_draft_output(
            raw,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
            tone="friendly",
            first_name="Asha",
            order_number="ORD-778899",
        )
        self.assertFalse(result.valid)
        self.assertIn(
            ValidationErrorCode.NUMBER_NOT_ALLOWED.value,
            result.error_codes,
        )

    def test_forbidden_content_fails(self) -> None:
        raw = dict(
            FOLLOW_UP_RAW,
            body=FOLLOW_UP_RAW["body"].replace(
                "Best regards",
                "Visit https://example.test",
            ),
        )
        result = validate_draft_output(
            raw,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
            tone="friendly",
            first_name="Asha",
            order_number="ORD-778899",
        )
        self.assertFalse(result.valid)
        self.assertIn(
            ValidationErrorCode.FORBIDDEN_URL.value,
            result.error_codes,
        )

    def test_identity_leak_fails(self) -> None:
        raw = dict(
            FOLLOW_UP_RAW,
            body=FOLLOW_UP_RAW["body"].replace("{{first_name}}", "Asha"),
        )
        result = validate_draft_output(
            raw,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
            tone="friendly",
            first_name="Asha",
            last_name="Rao",
            order_number="ORD-778899",
        )
        self.assertFalse(result.valid)
        self.assertIn(
            ValidationErrorCode.IDENTITY_LEAK.value,
            result.error_codes,
        )

    def test_identity_name_in_facts_is_rejected(self) -> None:
        raw = dict(
            FOLLOW_UP_RAW,
            body=FOLLOW_UP_RAW["body"].replace("{{first_name}}", "Asha"),
        )
        cases = (
            dict(FOLLOW_UP_FACTS, first_name="Asha"),
            dict(FOLLOW_UP_FACTS, customer={"first_name": "Asha"}),
        )
        for facts in cases:
            with self.subTest(facts=ascii(facts)):
                result = validate_draft_output(
                    raw,
                    purpose="order_follow_up",
                    facts=facts,
                    tone="friendly",
                    order_number="ORD-778899",
                )
                self.assertFalse(result.valid)
                self.assertIn(
                    ValidationErrorCode.IDENTITY_LEAK.value,
                    result.error_codes,
                )

    def test_facts_identity_does_not_block_trusted_substitution(self) -> None:
        result = validate_draft_output(
            FOLLOW_UP_RAW,
            purpose="order_follow_up",
            facts=dict(FOLLOW_UP_FACTS, first_name="Asha"),
            tone="friendly",
            first_name="Asha",
            order_number="ORD-778899",
        )
        self.assertTrue(result.valid)
        assert result.output is not None
        self.assertIn("Hi Asha,", result.output.body)

    def test_identity_check_can_be_disabled_for_trusted_templates(self) -> None:
        raw = dict(
            FOLLOW_UP_RAW,
            body=FOLLOW_UP_RAW["body"].replace("{{first_name}}", "Asha"),
        )
        result = validate_draft_output(
            raw,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
            tone="friendly",
            first_name="Asha",
            order_number="ORD-778899",
            check_identity=False,
        )
        self.assertTrue(result.valid)

    def test_missing_order_number_fails_after_substitution(self) -> None:
        result = validate_draft_output(
            FOLLOW_UP_RAW,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
            tone="friendly",
            first_name="Asha",
            order_number=None,
        )
        self.assertFalse(result.valid)
        self.assertIsNone(result.output)
        self.assertIn(
            ValidationErrorCode.SUBSTITUTION_ORDER_NUMBER_UNAVAILABLE.value,
            result.error_codes,
        )

    def test_order_number_digits_are_allowed_after_substitution(self) -> None:
        raw = dict(
            FOLLOW_UP_RAW,
            body=FOLLOW_UP_RAW["body"].replace(
                "your order",
                "your order {{order_number}}",
            ),
        )
        result = validate_draft_output(
            raw,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
            tone="friendly",
            first_name="Asha",
            order_number="ORD-778899",
        )
        self.assertTrue(result.valid)
        assert result.output is not None
        self.assertIn("ORD-778899", result.output.body)

    def test_name_digits_are_allowed_after_substitution(self) -> None:
        result = validate_draft_output(
            WIN_BACK_RAW,
            purpose="win_back",
            facts=WIN_BACK_FACTS,
            tone="friendly",
            first_name="R2",
        )
        self.assertTrue(result.valid)
        assert result.output is not None
        self.assertIn("R2", result.output.body)

    def test_substituted_name_is_masked_for_forbidden_scan(self) -> None:
        result = validate_draft_output(
            WIN_BACK_RAW,
            purpose="win_back",
            facts=WIN_BACK_FACTS,
            tone="friendly",
            first_name="Voucher",
        )
        self.assertTrue(result.valid)

    def test_placeholder_in_rationale_is_validated(self) -> None:
        raw = dict(WIN_BACK_RAW, rationale="Hello {{store_name}}")
        result = validate_draft_output(
            raw,
            purpose="win_back",
            facts=WIN_BACK_FACTS,
            tone="friendly",
            first_name="Asha",
        )
        self.assertFalse(result.valid)
        self.assertIn(
            ValidationErrorCode.PLACEHOLDER_STORE_NAME.value,
            result.error_codes,
        )

    def test_deterministic_results(self) -> None:
        def run() -> tuple[object, tuple[str, ...]]:
            result = validate_draft_output(
                FOLLOW_UP_RAW,
                purpose="order_follow_up",
                facts=FOLLOW_UP_FACTS,
                tone="friendly",
                first_name="Asha",
                order_number="ORD-778899",
            )
            assert result.output is not None
            return result.output.model_dump(), result.error_codes

        self.assertEqual(run(), run())

    def test_error_codes_never_contain_customer_values(self) -> None:
        raw = dict(
            FOLLOW_UP_RAW,
            body=FOLLOW_UP_RAW["body"].replace("{{first_name}}", "Asha")
            + " Visit https://example.test",
        )
        result = validate_draft_output(
            raw,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
            tone="friendly",
            first_name="Asha",
            last_name="Rao",
            order_number="ORD-778899",
        )
        rendered = " ".join(result.error_codes)
        for value in ("Asha", "Rao", "ORD-778899", "https://example.test"):
            self.assertNotIn(value, rendered)

    def test_accepts_typed_draft_output(self) -> None:
        model = DraftOutput(**FOLLOW_UP_RAW)
        result = validate_draft_output(
            model,
            purpose="order_follow_up",
            facts=FOLLOW_UP_FACTS,
            tone="friendly",
            first_name="Asha",
            order_number="ORD-778899",
        )
        self.assertTrue(result.valid)

    def test_m4_facts_model_is_supported(self) -> None:
        from app.services.ai.redaction import (
            ItemFacts,
            OrderFollowUpFacts,
        )

        facts = OrderFollowUpFacts(
            tone="friendly",
            customer_type="registered",
            order_status="processing",
            days_since_order=5,
            item_count=3,
            items=(
                ItemFacts(name="Cotton Shirt"),
                ItemFacts(name="Wool Socks"),
            ),
        )
        result = validate_draft_output(
            FOLLOW_UP_RAW,
            purpose="order_follow_up",
            facts=facts,
            tone="friendly",
            first_name="Asha",
            order_number="ORD-778899",
        )
        self.assertTrue(result.valid)


if __name__ == "__main__":
    unittest.main()
