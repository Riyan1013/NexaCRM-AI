"""Unit tests for the Phase 3 communication vocabularies and rules (M1).

These tests are pure: no database, no Gemini client, no network and no clock.
They only import :mod:`app.services.ai.communication_rules` and the Phase 1
constants it reuses.

M1 is declarative, so the suites assert the approved tables and limits rather
than an eligibility evaluator (which arrives in M2).
"""

from __future__ import annotations

import inspect
import unittest

from app.services.ai import communication_rules as rules
from app.services.ai.constants import (
    ACTIVE_MAX_DAYS_SINCE_LAST_ORDER,
    DORMANT_DAYS_SINCE_LAST_ORDER,
    FLAG_AT_RISK,
    FLAG_DORMANT,
    LIFECYCLE_ACTIVE,
    LIFECYCLE_INACTIVE,
    LIFECYCLE_NO_NET_VALUE,
    LIFECYCLE_NO_PURCHASE,
    LIFECYCLE_STATUSES,
)

EXPECTED_PURPOSES = {"order_follow_up", "order_issue_support", "win_back"}
EXPECTED_REASON_CODES = {
    "customer_opted_out",
    "guest_purpose_not_allowed",
    "not_inactive_or_at_risk",
    "no_purchase_history",
    "order_required",
    "order_not_found",
    "order_not_draftable",
    "cooldown_active",
    "open_draft_exists",
}
EXPECTED_DRAFTABLE_ORDER_STATUSES = {"processing", "completed", "on-hold"}
EXPECTED_COMMUNICATION_STATUSES = {
    "draft",
    "approved",
    "sent",
    "failed",
    "discarded",
}


class TestPurposesAndCategories(unittest.TestCase):
    """Purpose vocabulary and the order-related/retention partition."""

    def test_purposes_are_exactly_the_approved_three(self) -> None:
        self.assertEqual(set(rules.PURPOSES), EXPECTED_PURPOSES)
        self.assertEqual(len(rules.PURPOSES), len(set(rules.PURPOSES)))

    def test_category_mapping_covers_every_purpose(self) -> None:
        self.assertEqual(set(rules.PURPOSE_CATEGORIES), set(rules.PURPOSES))
        for purpose in rules.PURPOSES:
            self.assertIn(
                rules.PURPOSE_CATEGORIES[purpose],
                {rules.CATEGORY_ORDER_RELATED, rules.CATEGORY_RETENTION},
            )

    def test_order_related_and_retention_partition_the_purposes(self) -> None:
        self.assertEqual(
            rules.ORDER_RELATED_PURPOSES | rules.RETENTION_PURPOSES,
            frozenset(rules.PURPOSES),
        )
        self.assertTrue(
            rules.ORDER_RELATED_PURPOSES.isdisjoint(rules.RETENTION_PURPOSES)
        )

    def test_categories_match_the_sets(self) -> None:
        for purpose in rules.ORDER_RELATED_PURPOSES:
            self.assertEqual(
                rules.PURPOSE_CATEGORIES[purpose],
                rules.CATEGORY_ORDER_RELATED,
            )
        for purpose in rules.RETENTION_PURPOSES:
            self.assertEqual(
                rules.PURPOSE_CATEGORIES[purpose],
                rules.CATEGORY_RETENTION,
            )

    def test_win_back_is_the_only_retention_purpose(self) -> None:
        self.assertEqual(
            rules.RETENTION_PURPOSES,
            frozenset({rules.PURPOSE_WIN_BACK}),
        )


class TestReasonCodes(unittest.TestCase):
    """The closed reason-code vocabulary returned by eligibility and D.1."""

    def test_reason_codes_are_exactly_the_approved_set(self) -> None:
        self.assertEqual(set(rules.REASON_CODES), EXPECTED_REASON_CODES)
        self.assertEqual(len(rules.REASON_CODES), len(set(rules.REASON_CODES)))

    def test_reason_codes_are_lowercase_snake_case(self) -> None:
        for code in rules.REASON_CODES:
            self.assertRegex(code, r"^[a-z][a-z0-9_]*$")

    def test_order_not_draftable_is_available(self) -> None:
        self.assertIn(rules.REASON_ORDER_NOT_DRAFTABLE, rules.REASON_CODES)

    def test_win_back_reason_values_are_known_codes_or_none(self) -> None:
        for reason in rules.WIN_BACK_REASON_BY_LIFECYCLE.values():
            if reason is not None:
                self.assertIn(reason, rules.REASON_CODES)


class TestVocabularies(unittest.TestCase):
    """Channel, order-status, issue-type, tone and communication vocabularies."""

    def test_only_email_is_supported(self) -> None:
        self.assertEqual(rules.SUPPORTED_CHANNELS, ("email",))
        self.assertEqual(rules.DEFAULT_CHANNEL, "email")

    def test_draftable_order_statuses_are_exactly_approved(self) -> None:
        self.assertEqual(
            set(rules.DRAFTABLE_ORDER_STATUSES),
            EXPECTED_DRAFTABLE_ORDER_STATUSES,
        )

    def test_issue_types_are_the_approved_four(self) -> None:
        self.assertEqual(
            set(rules.ISSUE_TYPES),
            {
                "delivery_delay",
                "item_issue",
                "refund_status",
                "general_update",
            },
        )
        self.assertEqual(len(rules.ISSUE_TYPES), len(set(rules.ISSUE_TYPES)))

    def test_tones_are_friendly_and_professional(self) -> None:
        self.assertEqual(set(rules.TONES), {"friendly", "professional"})
        self.assertEqual(rules.DEFAULT_TONE, "friendly")

    def test_communication_statuses_match_the_database_check(self) -> None:
        self.assertEqual(
            set(rules.COMMUNICATION_STATUSES),
            EXPECTED_COMMUNICATION_STATUSES,
        )
        self.assertEqual(
            len(rules.COMMUNICATION_STATUSES),
            len(set(rules.COMMUNICATION_STATUSES)),
        )

    def test_generated_by_values_match_the_database_check(self) -> None:
        self.assertEqual(set(rules.GENERATED_BY_VALUES), {"ai", "human"})


class TestGuestAndOptOutRules(unittest.TestCase):
    """Approved guest restriction and global email opt-out (D14)."""

    def test_guests_receive_only_order_related_purposes(self) -> None:
        self.assertEqual(
            rules.GUEST_ALLOWED_PURPOSES,
            rules.ORDER_RELATED_PURPOSES,
        )
        self.assertNotIn(rules.PURPOSE_WIN_BACK, rules.GUEST_ALLOWED_PURPOSES)

    def test_opt_out_blocks_every_purpose(self) -> None:
        self.assertEqual(
            rules.EMAIL_OPT_OUT_BLOCKED_PURPOSES,
            frozenset(rules.PURPOSES),
        )


class TestWinBackRules(unittest.TestCase):
    """Approved win-back eligibility and the seven-day cooldown (D15)."""

    def test_win_back_requires_inactive_lifecycle_or_at_risk_flag(self) -> None:
        self.assertEqual(
            rules.WIN_BACK_ALLOWED_LIFECYCLES,
            frozenset({LIFECYCLE_INACTIVE}),
        )
        self.assertEqual(
            rules.WIN_BACK_ALLOWED_FLAGS,
            frozenset({FLAG_AT_RISK}),
        )

    def test_dormant_customers_qualify_through_the_inactive_lifecycle(self) -> None:
        # Phase 1 marks a customer inactive after 30 days and dormant after 90,
        # so dormant is a subset of inactive and needs no separate permit.
        self.assertGreater(
            DORMANT_DAYS_SINCE_LAST_ORDER,
            ACTIVE_MAX_DAYS_SINCE_LAST_ORDER,
        )
        self.assertNotIn(FLAG_DORMANT, rules.WIN_BACK_ALLOWED_FLAGS)
        self.assertIn(LIFECYCLE_INACTIVE, rules.WIN_BACK_ALLOWED_LIFECYCLES)

    def test_inactive_lifecycle_has_no_rejection_reason(self) -> None:
        self.assertIsNone(
            rules.WIN_BACK_REASON_BY_LIFECYCLE[LIFECYCLE_INACTIVE]
        )

    def test_no_purchase_maps_to_no_purchase_history(self) -> None:
        self.assertEqual(
            rules.WIN_BACK_REASON_BY_LIFECYCLE[LIFECYCLE_NO_PURCHASE],
            rules.REASON_NO_PURCHASE_HISTORY,
        )

    def test_other_ineligible_lifecycles_map_to_the_generic_reason(self) -> None:
        for lifecycle in (LIFECYCLE_NO_NET_VALUE, LIFECYCLE_ACTIVE):
            self.assertEqual(
                rules.WIN_BACK_REASON_BY_LIFECYCLE[lifecycle],
                rules.REASON_NOT_INACTIVE_OR_AT_RISK,
            )

    def test_reason_mapping_covers_every_phase_one_lifecycle(self) -> None:
        self.assertEqual(
            set(rules.WIN_BACK_REASON_BY_LIFECYCLE),
            set(LIFECYCLE_STATUSES),
        )

    def test_cooldown_is_seven_days(self) -> None:
        self.assertEqual(rules.WIN_BACK_COOLDOWN_DAYS, 7)

    def test_cooldown_counts_draft_approved_and_sent(self) -> None:
        self.assertEqual(
            rules.COOLDOWN_COUNTED_STATUSES,
            frozenset({"draft", "approved", "sent"}),
        )
        self.assertTrue(
            rules.COOLDOWN_COUNTED_STATUSES.isdisjoint(
                rules.COOLDOWN_EXCLUDED_STATUSES
            )
        )

    def test_discarded_drafts_do_not_count(self) -> None:
        self.assertEqual(
            rules.COOLDOWN_EXCLUDED_STATUSES,
            frozenset({"discarded"}),
        )
        self.assertNotIn(
            rules.COMMUNICATION_STATUS_DISCARDED,
            rules.COOLDOWN_COUNTED_STATUSES,
        )

    def test_failed_status_never_counts(self) -> None:
        self.assertNotIn(
            rules.COMMUNICATION_STATUS_FAILED,
            rules.COOLDOWN_COUNTED_STATUSES,
        )

    def test_open_drafts_are_draft_or_approved(self) -> None:
        self.assertEqual(
            rules.OPEN_DRAFT_STATUSES,
            frozenset({"draft", "approved"}),
        )

    def test_open_and_counted_statuses_are_known(self) -> None:
        known = set(rules.COMMUNICATION_STATUSES)
        self.assertTrue(set(rules.OPEN_DRAFT_STATUSES) <= known)
        self.assertTrue(set(rules.COOLDOWN_COUNTED_STATUSES) <= known)
        self.assertTrue(set(rules.COOLDOWN_EXCLUDED_STATUSES) <= known)


class TestPurposeContextRules(unittest.TestCase):
    """Which purposes require, forbid or need extra order context."""

    def test_order_related_purposes_require_an_order(self) -> None:
        self.assertEqual(
            rules.ORDER_REQUIRED_PURPOSES,
            rules.ORDER_RELATED_PURPOSES,
        )

    def test_issue_support_requires_an_issue_type(self) -> None:
        self.assertEqual(
            rules.ISSUE_TYPE_REQUIRED_PURPOSES,
            frozenset({rules.PURPOSE_ORDER_ISSUE_SUPPORT}),
        )

    def test_win_back_forbids_order_context(self) -> None:
        self.assertEqual(
            rules.PURPOSES_FORBIDDING_ORDER_CONTEXT,
            frozenset({rules.PURPOSE_WIN_BACK}),
        )


class TestPlaceholdersAndIdentity(unittest.TestCase):
    """Approved placeholders and the generic store identity (D16)."""

    def test_first_name_is_allowed_for_every_purpose(self) -> None:
        for purpose in rules.PURPOSES:
            self.assertIn(
                rules.PLACEHOLDER_FIRST_NAME,
                rules.PLACEHOLDERS_BY_PURPOSE[purpose],
            )

    def test_order_number_is_allowed_only_for_order_purposes(self) -> None:
        for purpose in rules.ORDER_RELATED_PURPOSES:
            self.assertIn(
                rules.PLACEHOLDER_ORDER_NUMBER,
                rules.PLACEHOLDERS_BY_PURPOSE[purpose],
            )
        self.assertNotIn(
            rules.PLACEHOLDER_ORDER_NUMBER,
            rules.PLACEHOLDERS_BY_PURPOSE[rules.PURPOSE_WIN_BACK],
        )

    def test_placeholder_table_covers_every_purpose(self) -> None:
        self.assertEqual(
            set(rules.PLACEHOLDERS_BY_PURPOSE),
            set(rules.PURPOSES),
        )

    def test_exact_placeholder_syntax(self) -> None:
        self.assertEqual(rules.PLACEHOLDER_FIRST_NAME, "{{first_name}}")
        self.assertEqual(rules.PLACEHOLDER_ORDER_NUMBER, "{{order_number}}")
        self.assertEqual(
            rules.ALLOWED_PLACEHOLDERS,
            frozenset({"{{first_name}}", "{{order_number}}"}),
        )

    def test_generic_store_identity(self) -> None:
        self.assertEqual(rules.STORE_IDENTITY, "The team")

    def test_store_name_placeholder_is_forbidden_not_allowed(self) -> None:
        self.assertEqual(
            rules.FORBIDDEN_STORE_PLACEHOLDER,
            "{{store_name}}",
        )
        self.assertNotIn(
            rules.FORBIDDEN_STORE_PLACEHOLDER,
            rules.ALLOWED_PLACEHOLDERS,
        )

    def test_no_ai_store_name_setting_exists(self) -> None:
        self.assertFalse(hasattr(rules, "AI_STORE_NAME"))

    def test_no_other_string_constant_contains_the_store_placeholder(self) -> None:
        for name, value in vars(rules).items():
            if name == "FORBIDDEN_STORE_PLACEHOLDER":
                continue
            if isinstance(value, str):
                self.assertNotIn("{{store_name}}", value, name)


class TestDraftManagementRules(unittest.TestCase):
    """M7 state-machine vocabulary and stable error codes."""

    def test_transition_actions_are_exactly_the_three_documented(self) -> None:
        self.assertEqual(
            set(rules.TRANSITION_ACTIONS),
            {"approve", "discard", "mark_sent"},
        )

    def test_transition_sources_and_targets(self) -> None:
        self.assertEqual(
            rules.TRANSITION_FROM_STATUSES["approve"],
            frozenset({"draft"}),
        )
        self.assertEqual(
            rules.TRANSITION_FROM_STATUSES["discard"],
            frozenset({"draft", "approved"}),
        )
        self.assertEqual(
            rules.TRANSITION_FROM_STATUSES["mark_sent"],
            frozenset({"approved"}),
        )
        self.assertEqual(
            rules.TRANSITION_TARGET_STATUSES,
            {
                "approve": "approved",
                "discard": "discarded",
                "mark_sent": "sent",
            },
        )

    def test_every_transition_status_is_known(self) -> None:
        known = set(rules.COMMUNICATION_STATUSES)
        for statuses in rules.TRANSITION_FROM_STATUSES.values():
            self.assertTrue(statuses <= known)
        self.assertTrue(
            set(rules.TRANSITION_TARGET_STATUSES.values()) <= known
        )

    def test_editable_statuses_are_draft_and_approved(self) -> None:
        self.assertEqual(
            rules.EDITABLE_COMMUNICATION_STATUSES,
            frozenset({"draft", "approved"}),
        )

    def test_m7_error_codes_are_stable(self) -> None:
        self.assertEqual(
            rules.ERROR_COMMUNICATION_NOT_FOUND,
            "communication_not_found",
        )
        self.assertEqual(
            rules.ERROR_COMMUNICATION_NOT_EDITABLE,
            "communication_not_editable",
        )
        self.assertEqual(rules.ERROR_INVALID_TRANSITION, "invalid_transition")
        self.assertEqual(
            rules.ERROR_DRAFT_FAILED_VALIDATION,
            "draft_failed_validation",
        )

    def test_reviewer_error_code_reuses_the_phase_two_class(self) -> None:
        from app.services.ai.errors import AIReviewerNotConfigured

        self.assertEqual(
            AIReviewerNotConfigured.error_code,
            "ai_reviewer_not_configured",
        )


class TestContentLimits(unittest.TestCase):
    """Approved draft and insight length limits (F.4)."""

    def test_draft_limits(self) -> None:
        self.assertEqual(rules.SUBJECT_MIN_LENGTH, 1)
        self.assertEqual(rules.SUBJECT_MAX_LENGTH, 100)
        self.assertEqual(rules.BODY_MIN_LENGTH, 40)
        self.assertEqual(rules.BODY_MAX_LENGTH, 1200)
        self.assertEqual(rules.DRAFT_RATIONALE_MAX_LENGTH, 300)

    def test_insight_limits(self) -> None:
        self.assertEqual(rules.INSIGHT_HEADLINE_MAX_LENGTH, 100)
        self.assertEqual(rules.INSIGHT_SUMMARY_MAX_LENGTH, 500)
        self.assertEqual(rules.INSIGHT_OBSERVATION_MAX_ITEMS, 4)
        self.assertEqual(rules.INSIGHT_OBSERVATION_TEXT_MAX_LENGTH, 200)
        self.assertEqual(rules.INSIGHT_OBSERVATION_FACTS_MAX_KEYS, 4)
        self.assertEqual(rules.INSIGHT_RECOMMENDED_ACTION_MAX_ITEMS, 3)
        self.assertEqual(rules.INSIGHT_ACTION_RATIONALE_MAX_LENGTH, 200)

    def test_limits_are_positive_and_ordered(self) -> None:
        self.assertGreaterEqual(rules.SUBJECT_MIN_LENGTH, 1)
        self.assertLess(rules.SUBJECT_MIN_LENGTH, rules.SUBJECT_MAX_LENGTH)
        self.assertLess(rules.BODY_MIN_LENGTH, rules.BODY_MAX_LENGTH)
        for limit in (
            rules.DRAFT_RATIONALE_MAX_LENGTH,
            rules.INSIGHT_HEADLINE_MAX_LENGTH,
            rules.INSIGHT_SUMMARY_MAX_LENGTH,
            rules.INSIGHT_OBSERVATION_MAX_ITEMS,
            rules.INSIGHT_OBSERVATION_TEXT_MAX_LENGTH,
            rules.INSIGHT_OBSERVATION_FACTS_MAX_KEYS,
            rules.INSIGHT_RECOMMENDED_ACTION_MAX_ITEMS,
            rules.INSIGHT_ACTION_RATIONALE_MAX_LENGTH,
        ):
            self.assertGreater(limit, 0)

    def test_name_and_product_limits(self) -> None:
        self.assertEqual(rules.PRODUCT_NAME_MAX_LENGTH, 60)
        self.assertGreater(rules.FIRST_NAME_MAX_LENGTH, 0)
        self.assertEqual(rules.NAME_FALLBACK, "there")


class TestValidationConstants(unittest.TestCase):
    """Constants consumed by the M5 validation pipeline."""

    def test_decimal_precisions(self) -> None:
        self.assertEqual(rules.ALLOWED_DECIMAL_PLACES, (0, 1, 2))

    def test_currency_tokens_cover_the_documented_formats(self) -> None:
        for token in ("₹", "Rs.", "INR"):
            self.assertIn(token, rules.CURRENCY_TOKENS)

    def test_commercial_terms_are_closed_vocabulary(self) -> None:
        for term in (
            "discount",
            "coupon",
            "voucher",
            "% off",
            "free shipping",
        ):
            self.assertIn(term, rules.FORBIDDEN_COMMERCIAL_TERMS)

    def test_meta_phrases_are_closed_vocabulary(self) -> None:
        for phrase in ("as an ai", "i cannot"):
            self.assertIn(phrase, rules.FORBIDDEN_META_PHRASES)

    def test_patterns_are_non_empty_strings(self) -> None:
        for pattern in (
            rules.URL_PATTERN,
            rules.EMAIL_PATTERN,
            rules.PHONE_PATTERN,
            rules.STRAY_BRACE_PATTERN,
        ):
            self.assertIsInstance(pattern, str)
            self.assertTrue(pattern.strip())

    def test_prompt_versions(self) -> None:
        self.assertEqual(
            rules.PROMPT_VERSIONS,
            {"draft": "draft_v1", "insight": "insight_v1"},
        )

    def test_insight_actions(self) -> None:
        self.assertEqual(
            set(rules.INSIGHT_ACTIONS),
            {"draft_win_back", "monitor", "no_action"},
        )

    def test_generation_sources(self) -> None:
        self.assertEqual(
            set(rules.GENERATION_SOURCES),
            {"gemini", "deterministic_fallback"},
        )
        self.assertEqual(rules.MODEL_NAME_DETERMINISTIC, "deterministic")

    def test_draft_language_is_english(self) -> None:
        self.assertEqual(rules.DRAFT_LANGUAGE, "en")


class TestDeclarativeModule(unittest.TestCase):
    """M1 must not contain logic; M2 adds the eligibility evaluator."""

    def test_module_defines_no_functions(self) -> None:
        functions = [
            name
            for name, value in inspect.getmembers(rules, inspect.isfunction)
        ]
        self.assertEqual(functions, [])

    def test_module_defines_no_classes(self) -> None:
        classes = [
            name
            for name, value in inspect.getmembers(rules, inspect.isclass)
            if value.__module__ == rules.__name__
        ]
        self.assertEqual(classes, [])


if __name__ == "__main__":
    unittest.main()
