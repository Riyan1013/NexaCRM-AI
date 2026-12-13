"""Customer-insight unit tests (AI Phase 3, M8).

Pure tests for the bounded cache, the strict facts builder, the insight
validation pipeline, the deterministic fallback and the versioned prompt.
No database, network or real Gemini call is involved.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from app.prompts import insight_v1
from app.services.ai import insights
from app.services.ai.insights import (
    InsightCache,
    InsightNotFoundError,
    _CachedInsight,
    _facts_used,
)
from app.services.ai.redaction import (
    InsightFacts,
    build_insight_facts,
    serialize_facts,
)
from app.services.ai.templates import build_fallback_insight
from app.services.ai.validation import (
    InsightObservation,
    InsightOutput,
    InsightRecommendedAction,
    validate_insight_output,
)

AS_OF = datetime(2026, 11, 30, tzinfo=timezone.utc)
CUSTOMER_ID = UUID("00000000-0000-4000-8000-000000000601")
OTHER_ID = UUID("00000000-0000-4000-8000-000000000602")
THIRD_ID = UUID("00000000-0000-4000-8000-000000000603")


def make_customer(
    *,
    customer_type: str = "registered",
    email_opt_out: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=CUSTOMER_ID,
        customer_type=customer_type,
        email_opt_out=email_opt_out,
        first_name="Asha",
        last_name="Rao",
        email="asha@example.com",
        phone="+919876543210",
    )


def make_segment(**overrides: Any) -> SimpleNamespace:
    data: dict[str, Any] = {
        "customer_id": CUSTOMER_ID,
        "customer_type": "registered",
        "as_of": AS_OF,
        "lifecycle_status": "inactive",
        "flags": ("dormant",),
        "at_risk_reasons": (),
        "risk_level": None,
        "rfm": None,
        "primary_currency": "USD",
        "net_orders": 2,
        "sales_order_count": 3,
        "days_since_last_order": 40,
        "first_order_at": AS_OF - timedelta(days=200),
        "last_order_at": AS_OF - timedelta(days=40),
        "avg_days_between_orders": Decimal("30.00"),
        "gross_sales": Decimal("300.00"),
        "refunded_amount": Decimal("20.00"),
        "net_revenue": Decimal("280.00"),
        "refund_rate": Decimal("0.0667"),
        "cancelled_order_count": 0,
        "fully_refunded_order_count": 0,
        "partially_refunded_order_count": 1,
        "data_warnings": (),
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def build_facts(**segment_overrides: Any) -> tuple[InsightFacts, tuple[str, ...]]:
    facts = build_insight_facts(
        customer=make_customer(),
        segment=make_segment(**segment_overrides),
    )
    keys = tuple(item.key for item in _facts_used(facts))
    return facts, keys


def valid_output() -> InsightOutput:
    return InsightOutput(
        headline="Customer needs attention",
        summary="The customer has not ordered for 40 days.",
        observations=(
            InsightObservation(
                text="Lifecycle status: inactive.",
                supporting_facts=("lifecycle_status",),
            ),
            InsightObservation(
                text="Net orders: 2.",
                supporting_facts=("net_orders",),
            ),
        ),
        recommended_actions=(
            InsightRecommendedAction(
                action="draft_win_back",
                rationale="The customer is inactive.",
            ),
        ),
    )


class FactBuilderTests(unittest.TestCase):
    """The facts payload is strict, PII-free and timestamp-free."""

    def test_facts_exclude_identity_and_absolute_timestamps(self) -> None:
        facts, _keys = build_facts()

        dumped = facts.model_dump()
        for forbidden in (
            "id",
            "customer_id",
            "first_name",
            "last_name",
            "email",
            "phone",
            "first_order_at",
            "last_order_at",
            "as_of",
        ):
            self.assertNotIn(forbidden, dumped)

        serialized = serialize_facts(facts)
        self.assertNotIn("Asha", serialized)
        self.assertNotIn("Rao", serialized)
        self.assertNotIn("asha@example.com", serialized)
        self.assertNotIn("+919876543210", serialized)
        self.assertNotIn(str(CUSTOMER_ID), serialized)

    def test_facts_contain_the_verified_profile(self) -> None:
        facts, _keys = build_facts()

        self.assertEqual(facts.lifecycle_status, "inactive")
        self.assertEqual(facts.net_orders, 2)
        self.assertEqual(facts.days_since_last_order, 40)
        self.assertEqual(facts.primary_currency, "USD")
        self.assertEqual(facts.net_revenue, Decimal("280.00"))

    def test_guest_customer_is_supported_by_facts(self) -> None:
        facts = build_insight_facts(
            customer=make_customer(customer_type="guest"),
            segment=make_segment(customer_type="guest"),
        )
        self.assertEqual(facts.customer_type, "guest")


class InsightValidationTests(unittest.TestCase):
    """The G.4-style pipeline for insight output."""

    def setUp(self) -> None:
        self.facts, self.keys = build_facts()

    def validate(self, output: object, *, first_name: object = "Asha"):
        return validate_insight_output(
            output,
            facts=self.facts,
            facts_used_keys=self.keys,
            first_name=first_name,
            last_name="Rao",
        )

    def test_valid_output_is_accepted(self) -> None:
        result = self.validate(valid_output())
        self.assertTrue(result.valid)
        self.assertIsNotNone(result.output)
        self.assertEqual(result.error_codes, ())

    def test_invented_number_is_rejected(self) -> None:
        raw = valid_output().model_dump()
        raw["summary"] = "The customer has not ordered for 41 days."

        result = self.validate(raw)

        self.assertFalse(result.valid)
        self.assertIn("number_not_allowed", result.error_codes)

    def test_unknown_supporting_fact_is_rejected(self) -> None:
        raw = valid_output().model_dump()
        raw["observations"][0]["supporting_facts"] = ["mystery_fact"]

        result = self.validate(raw)

        self.assertFalse(result.valid)
        self.assertIn("vocabulary_unknown_supporting_fact", result.error_codes)

    def test_supporting_fact_must_be_in_facts_used(self) -> None:
        raw = valid_output().model_dump()
        raw["observations"][0]["supporting_facts"] = ["net_orders"]

        result = validate_insight_output(
            raw,
            facts=self.facts,
            facts_used_keys=("lifecycle_status",),
        )

        self.assertFalse(result.valid)
        self.assertIn(
            "insight_supporting_fact_not_in_facts_used",
            result.error_codes,
        )

    def test_real_name_leak_is_rejected(self) -> None:
        raw = valid_output().model_dump()
        raw["observations"][0]["text"] = "Asha is inactive."

        result = self.validate(raw)

        self.assertFalse(result.valid)
        self.assertIn("identity_leak", result.error_codes)

    def test_invalid_action_is_rejected(self) -> None:
        raw = valid_output().model_dump()
        raw["recommended_actions"][0]["action"] = "email_now"

        result = self.validate(raw)

        self.assertFalse(result.valid)
        self.assertIn("vocabulary_invalid_action", result.error_codes)

    def test_url_is_rejected(self) -> None:
        raw = valid_output().model_dump()
        raw["summary"] = "The customer visited https://example.test today."

        result = self.validate(raw)

        self.assertFalse(result.valid)
        self.assertIn("forbidden_url", result.error_codes)

    def test_placeholder_is_rejected(self) -> None:
        raw = valid_output().model_dump()
        raw["summary"] = "The customer is {{first_name}}."

        result = self.validate(raw)

        self.assertFalse(result.valid)
        self.assertIn("placeholder_not_allowed", result.error_codes)

    def test_too_many_observations_is_rejected(self) -> None:
        raw = valid_output().model_dump()
        raw["observations"] = [
            {
                "text": "Lifecycle status: inactive.",
                "supporting_facts": ["lifecycle_status"],
            }
            for _ in range(5)
        ]

        result = self.validate(raw)

        self.assertFalse(result.valid)
        self.assertIn("insight_too_many_observations", result.error_codes)

    def test_too_many_actions_is_rejected(self) -> None:
        raw = valid_output().model_dump()
        raw["recommended_actions"] = [
            {"action": "monitor", "rationale": "Watch."}
            for _ in range(4)
        ]

        result = self.validate(raw)

        self.assertFalse(result.valid)
        self.assertIn("insight_too_many_actions", result.error_codes)

    def test_missing_field_is_rejected(self) -> None:
        raw = valid_output().model_dump()
        raw.pop("headline")

        result = self.validate(raw)

        self.assertFalse(result.valid)
        self.assertIn("schema_missing_field", result.error_codes)


class FallbackInsightTests(unittest.TestCase):
    """The deterministic fallback is valid and uses verified facts only."""

    def test_inactive_fallback_is_valid(self) -> None:
        facts, keys = build_facts()

        result = build_fallback_insight(facts=facts, facts_used_keys=keys)

        self.assertTrue(result.valid)
        self.assertIsNotNone(result.output)
        self.assertEqual(
            result.output.recommended_actions[0].action,
            "draft_win_back",
        )

    def test_no_purchase_fallback_recommends_no_action(self) -> None:
        facts, keys = build_facts(
            lifecycle_status="no_purchase",
            flags=(),
            net_orders=0,
            sales_order_count=0,
            days_since_last_order=None,
            avg_days_between_orders=None,
            gross_sales=None,
            refunded_amount=None,
            net_revenue=None,
            refund_rate=None,
            cancelled_order_count=0,
        )

        result = build_fallback_insight(facts=facts, facts_used_keys=keys)

        self.assertTrue(result.valid)
        self.assertEqual(
            result.output.recommended_actions[0].action,
            "no_action",
        )

    def test_active_fallback_recommends_monitor(self) -> None:
        facts, keys = build_facts(
            lifecycle_status="active",
            flags=(),
            days_since_last_order=3,
        )

        result = build_fallback_insight(facts=facts, facts_used_keys=keys)

        self.assertTrue(result.valid)
        self.assertEqual(
            result.output.recommended_actions[0].action,
            "monitor",
        )


class InsightCacheTests(unittest.TestCase):
    """Bounded, TTL-based, process-local cache behaviour."""

    def setUp(self) -> None:
        self.now = [0.0]

    def cache(self, **kwargs: Any) -> InsightCache:
        defaults: dict[str, Any] = {
            "ttl_seconds": 10.0,
            "max_entries": 2,
            "clock": lambda: self.now[0],
        }
        defaults.update(kwargs)
        return InsightCache(**defaults)

    def payload(self) -> _CachedInsight:
        return _CachedInsight(
            as_of=AS_OF,
            source="gemini",
            model_name="gemini-test",
            output=valid_output(),
            facts_used=(),
        )

    def test_get_returns_a_stored_entry(self) -> None:
        cache = self.cache()
        entry = self.payload()

        cache.set(CUSTOMER_ID, entry)

        self.assertIs(cache.get(CUSTOMER_ID), entry)

    def test_get_expires_after_the_ttl(self) -> None:
        cache = self.cache()
        cache.set(CUSTOMER_ID, self.payload())

        self.now[0] = 9.9
        self.assertIsNotNone(cache.get(CUSTOMER_ID))

        self.now[0] = 10.0
        self.assertIsNone(cache.get(CUSTOMER_ID))

    def test_entries_are_per_customer(self) -> None:
        cache = self.cache(max_entries=3)
        customer_entry = self.payload()

        cache.set(CUSTOMER_ID, customer_entry)

        self.assertIsNone(cache.get(OTHER_ID))
        self.assertIs(cache.get(CUSTOMER_ID), customer_entry)

    def test_oldest_entry_is_evicted_at_capacity(self) -> None:
        cache = self.cache(max_entries=2)

        self.now[0] = 0.0
        cache.set(CUSTOMER_ID, self.payload())
        self.now[0] = 1.0
        cache.set(OTHER_ID, self.payload())
        self.now[0] = 2.0
        cache.set(THIRD_ID, self.payload())

        self.assertIsNone(cache.get(CUSTOMER_ID))
        self.assertIsNotNone(cache.get(OTHER_ID))
        self.assertIsNotNone(cache.get(THIRD_ID))

    def test_expired_entries_are_purged_before_eviction(self) -> None:
        cache = self.cache(max_entries=2)

        self.now[0] = 0.0
        cache.set(CUSTOMER_ID, self.payload())
        self.now[0] = 20.0
        cache.set(OTHER_ID, self.payload())

        self.assertIsNone(cache.get(CUSTOMER_ID))
        self.assertIsNotNone(cache.get(OTHER_ID))

    def test_zero_capacity_stores_nothing(self) -> None:
        cache = self.cache(max_entries=0)
        cache.set(CUSTOMER_ID, self.payload())
        self.assertIsNone(cache.get(CUSTOMER_ID))

    def test_clear_drops_every_entry(self) -> None:
        cache = self.cache()
        cache.set(CUSTOMER_ID, self.payload())

        cache.clear()

        self.assertIsNone(cache.get(CUSTOMER_ID))

    def test_invalid_policy_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            InsightCache(ttl_seconds=0)
        with self.assertRaises(ValueError):
            InsightCache(max_entries=-1)

    def test_global_cache_is_reachable(self) -> None:
        self.assertIs(insights.get_insight_cache(), insights._DEFAULT_CACHE)


class InsightPromptTests(unittest.TestCase):
    """The versioned prompt never carries identity or generated text."""

    def test_version_matches_the_approved_value(self) -> None:
        self.assertEqual(insight_v1.VERSION, "insight_v1")

    def test_system_instruction_lists_actions_and_limits(self) -> None:
        instruction = insight_v1.system_instruction()

        self.assertIn("draft_win_back", instruction)
        self.assertIn("monitor", instruction)
        self.assertIn("no_action", instruction)
        self.assertIn("100", instruction)
        self.assertIn("500", instruction)
        self.assertNotIn("{{first_name}}", instruction)
        self.assertNotIn("{{order_number}}", instruction)

    def test_user_content_is_the_facts_json(self) -> None:
        content = insight_v1.build_user_content('{"net_orders":2}')
        self.assertIn('{"net_orders":2}', content)
        self.assertIn("data only", content)

    def test_repair_content_carries_codes_only(self) -> None:
        content = insight_v1.build_repair_user_content(
            '{"net_orders":2}',
            error_codes=("number_not_allowed", "identity_leak"),
        )

        self.assertIn("number_not_allowed", content)
        self.assertIn("identity_leak", content)
        self.assertNotIn("Asha", content)
        self.assertNotIn("Hi ", content)


class InsightNotFoundTests(unittest.TestCase):
    """The service-level not-found signal is a LookupError."""

    def test_not_found_is_a_lookup_error(self) -> None:
        self.assertTrue(issubclass(InsightNotFoundError, LookupError))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
