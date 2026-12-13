"""Deterministic communication eligibility tests (AI Phase 3, M2).

The decision function is pure and the service only reads through the
injected communications repository, so these tests need no database, no
Gemini client, no network and no system clock. Async service methods run
through the project's existing ``run_async`` helper.

Test groups
-----------
* ``TestPurposeCategories``          - M1 category carried on results.
* ``TestGlobalOptOut``               - D14 blocks every purpose, including
  order-related and guest cases.
* ``TestGuestRestriction``           - guests get order purposes only.
* ``TestWinBackLifecycle``           - inactive/at-risk gate, reason map,
  dormant is not a separate permit.
* ``TestOrderRules``                 - required/owned/draftable orders.
* ``TestOpenDraftAndCooldown``       - idempotent open draft precedence and
  the exact seven-day D15 boundary.
* ``TestServiceOrchestration``       - repository calls, injected ``as_of``,
  open-draft precedence and no writes.
* ``TestProfileAdapters``            - reuse of the persisted customer row
  and Phase 1 segment/order rows.
* ``TestInputValidation``            - fail-closed inputs.
"""

from __future__ import annotations

import asyncio
import dataclasses
import selectors
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID

from app.services.ai.communication_eligibility import (
    CommunicationEligibilityService,
    CustomerEligibilityProfile,
    EligibilityResult,
    OrderEligibilityProfile,
    evaluate_eligibility,
    win_back_rejection_reason,
)
from app.services.ai.communication_rules import (
    CATEGORY_ORDER_RELATED,
    CATEGORY_RETENTION,
    PURPOSE_ORDER_FOLLOW_UP,
    PURPOSE_ORDER_ISSUE_SUPPORT,
    PURPOSE_WIN_BACK,
    PURPOSES,
    REASON_CODES,
    REASON_COOLDOWN_ACTIVE,
    REASON_CUSTOMER_OPTED_OUT,
    REASON_GUEST_PURPOSE_NOT_ALLOWED,
    REASON_NOT_INACTIVE_OR_AT_RISK,
    REASON_NO_PURCHASE_HISTORY,
    REASON_OPEN_DRAFT_EXISTS,
    REASON_ORDER_NOT_DRAFTABLE,
    REASON_ORDER_NOT_FOUND,
    REASON_ORDER_REQUIRED,
    WIN_BACK_COOLDOWN_DAYS,
)
from app.services.ai.constants import (
    FLAG_AT_RISK,
    FLAG_DORMANT,
    LIFECYCLE_ACTIVE,
    LIFECYCLE_INACTIVE,
    LIFECYCLE_NO_NET_VALUE,
    LIFECYCLE_NO_PURCHASE,
)

AS_OF = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)

CUSTOMER_ID = UUID("00000000-0000-4000-8000-000000000101")
OTHER_CUSTOMER_ID = UUID("00000000-0000-4000-8000-000000000102")
ORDER_ID = UUID("00000000-0000-4000-8000-000000000201")
OTHER_ORDER_ID = UUID("00000000-0000-4000-8000-000000000202")

ORDER_PURPOSES = (PURPOSE_ORDER_FOLLOW_UP, PURPOSE_ORDER_ISSUE_SUPPORT)
DRAFTABLE_STATUSES = ("processing", "completed", "on-hold")
NON_DRAFTABLE_STATUSES = (
    "pending",
    "cancelled",
    "refunded",
    "failed",
    "trash",
    "draft",
    "on_hold",
)


def run_async(coro):
    """Run one coroutine to completion (project async-test convention)."""
    return asyncio.run(
        coro,
        loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
    )


def make_profile(
    *,
    customer_id: UUID = CUSTOMER_ID,
    customer_type: str = "registered",
    email_opt_out: bool = False,
    lifecycle_status: str = LIFECYCLE_ACTIVE,
    flags: frozenset[str] = frozenset(),
) -> CustomerEligibilityProfile:
    return CustomerEligibilityProfile(
        customer_id=customer_id,
        customer_type=customer_type,
        email_opt_out=email_opt_out,
        lifecycle_status=lifecycle_status,
        flags=flags,
    )


def make_order(
    *,
    order_id: UUID = ORDER_ID,
    customer_id: UUID | None = CUSTOMER_ID,
    status: str = "processing",
) -> OrderEligibilityProfile:
    return OrderEligibilityProfile(
        order_id=order_id,
        customer_id=customer_id,
        status=status,
    )


def decide(
    purpose: str,
    *,
    profile: CustomerEligibilityProfile | None = None,
    order: OrderEligibilityProfile | None = None,
    order_id: UUID | None = None,
    open_draft_exists: bool = False,
    last_counted_win_back_at: datetime | None = None,
    as_of: datetime = AS_OF,
) -> EligibilityResult:
    """Call the pure decision with explicit facts (no implicit defaults)."""
    return evaluate_eligibility(
        profile=profile if profile is not None else make_profile(),
        purpose=purpose,
        as_of=as_of,
        order_id=order_id,
        order=order,
        open_draft_exists=open_draft_exists,
        last_counted_win_back_at=last_counted_win_back_at,
    )


def decide_order(
    purpose: str = PURPOSE_ORDER_FOLLOW_UP,
    *,
    profile: CustomerEligibilityProfile | None = None,
    order: OrderEligibilityProfile | None = None,
    order_id: UUID | None = ORDER_ID,
    **kwargs,
) -> EligibilityResult:
    return decide(
        purpose,
        profile=profile,
        order=order if order is not None else make_order(),
        order_id=order_id,
        **kwargs,
    )


def decide_win_back(
    *,
    profile: CustomerEligibilityProfile | None = None,
    **kwargs,
) -> EligibilityResult:
    return decide(
        PURPOSE_WIN_BACK,
        profile=profile
        if profile is not None
        else make_profile(lifecycle_status=LIFECYCLE_INACTIVE),
        order_id=None,
        order=None,
        **kwargs,
    )


class TestPurposeCategories(unittest.TestCase):
    """The result carries the M1 category, never a locally invented one."""

    def test_order_purposes_carry_order_related_category(self) -> None:
        for purpose in ORDER_PURPOSES:
            result = decide_order(purpose)
            self.assertTrue(result.allowed)
            self.assertEqual(result.category, CATEGORY_ORDER_RELATED)

    def test_win_back_carries_retention_category(self) -> None:
        result = decide_win_back()
        self.assertTrue(result.allowed)
        self.assertEqual(result.category, CATEGORY_RETENTION)

    def test_blocked_result_keeps_category_and_reason(self) -> None:
        result = decide_order(order_id=None)
        self.assertFalse(result.allowed)
        self.assertTrue(result.blocked)
        self.assertEqual(result.category, CATEGORY_ORDER_RELATED)
        self.assertEqual(result.reason_code, REASON_ORDER_REQUIRED)


class TestGlobalOptOut(unittest.TestCase):
    """D14: opt-out blocks every purpose, with no order exception."""

    def test_opt_out_blocks_every_purpose(self) -> None:
        profile = make_profile(
            email_opt_out=True,
            lifecycle_status=LIFECYCLE_INACTIVE,
        )
        for purpose in PURPOSES:
            if purpose in ORDER_PURPOSES:
                result = decide_order(purpose, profile=profile)
            else:
                result = decide_win_back(profile=profile)
            self.assertFalse(result.allowed, purpose)
            self.assertEqual(
                result.reason_code,
                REASON_CUSTOMER_OPTED_OUT,
                purpose,
            )

    def test_opt_out_wins_over_a_valid_order(self) -> None:
        result = decide_order(
            profile=make_profile(email_opt_out=True),
            order=make_order(status="completed"),
        )
        self.assertEqual(result.reason_code, REASON_CUSTOMER_OPTED_OUT)

    def test_opt_out_wins_over_guest_restriction(self) -> None:
        profile = make_profile(
            customer_type="guest",
            email_opt_out=True,
            lifecycle_status=LIFECYCLE_INACTIVE,
        )
        result = decide_win_back(profile=profile)
        self.assertEqual(result.reason_code, REASON_CUSTOMER_OPTED_OUT)


class TestGuestRestriction(unittest.TestCase):
    """Guests may receive order-related drafts only."""

    def test_guest_may_use_order_follow_up(self) -> None:
        result = decide_order(
            PURPOSE_ORDER_FOLLOW_UP,
            profile=make_profile(customer_type="guest"),
        )
        self.assertTrue(result.allowed)

    def test_guest_may_use_order_issue_support(self) -> None:
        result = decide_order(
            PURPOSE_ORDER_ISSUE_SUPPORT,
            profile=make_profile(customer_type="guest"),
        )
        self.assertTrue(result.allowed)

    def test_guest_win_back_is_blocked(self) -> None:
        result = decide_win_back(
            profile=make_profile(
                customer_type="guest",
                lifecycle_status=LIFECYCLE_INACTIVE,
            )
        )
        self.assertFalse(result.allowed)
        self.assertEqual(
            result.reason_code,
            REASON_GUEST_PURPOSE_NOT_ALLOWED,
        )

    def test_dormant_guest_is_still_blocked_for_win_back(self) -> None:
        result = decide_win_back(
            profile=make_profile(
                customer_type="guest",
                lifecycle_status=LIFECYCLE_INACTIVE,
                flags=frozenset({FLAG_DORMANT}),
            )
        )
        self.assertEqual(
            result.reason_code,
            REASON_GUEST_PURPOSE_NOT_ALLOWED,
        )

    def test_unknown_customer_type_fails_closed_for_retention(self) -> None:
        result = decide_win_back(
            profile=make_profile(
                customer_type="unknown",
                lifecycle_status=LIFECYCLE_INACTIVE,
            )
        )
        self.assertEqual(
            result.reason_code,
            REASON_GUEST_PURPOSE_NOT_ALLOWED,
        )


class TestWinBackLifecycle(unittest.TestCase):
    """Inactive OR at-risk; no_purchase and other states map to M1 codes."""

    def test_inactive_lifecycle_is_allowed(self) -> None:
        result = decide_win_back(
            profile=make_profile(lifecycle_status=LIFECYCLE_INACTIVE)
        )
        self.assertTrue(result.allowed)
        self.assertIsNone(result.reason_code)

    def test_at_risk_flag_allows_an_active_lifecycle(self) -> None:
        result = decide_win_back(
            profile=make_profile(
                lifecycle_status=LIFECYCLE_ACTIVE,
                flags=frozenset({FLAG_AT_RISK}),
            )
        )
        self.assertTrue(result.allowed)

    def test_active_without_at_risk_is_blocked(self) -> None:
        result = decide_win_back(
            profile=make_profile(lifecycle_status=LIFECYCLE_ACTIVE)
        )
        self.assertEqual(
            result.reason_code,
            REASON_NOT_INACTIVE_OR_AT_RISK,
        )

    def test_no_net_value_maps_to_the_generic_reason(self) -> None:
        result = decide_win_back(
            profile=make_profile(lifecycle_status=LIFECYCLE_NO_NET_VALUE)
        )
        self.assertEqual(
            result.reason_code,
            REASON_NOT_INACTIVE_OR_AT_RISK,
        )

    def test_no_purchase_maps_to_no_purchase_history(self) -> None:
        result = decide_win_back(
            profile=make_profile(lifecycle_status=LIFECYCLE_NO_PURCHASE)
        )
        self.assertEqual(result.reason_code, REASON_NO_PURCHASE_HISTORY)

    def test_dormant_flag_is_not_a_separate_permit(self) -> None:
        # Dormant is always inactive in Phase 1; on an active lifecycle the
        # flag must not grant win-back.
        result = decide_win_back(
            profile=make_profile(
                lifecycle_status=LIFECYCLE_ACTIVE,
                flags=frozenset({FLAG_DORMANT}),
            )
        )
        self.assertEqual(
            result.reason_code,
            REASON_NOT_INACTIVE_OR_AT_RISK,
        )

    def test_dormant_inactive_customer_is_allowed(self) -> None:
        result = decide_win_back(
            profile=make_profile(
                lifecycle_status=LIFECYCLE_INACTIVE,
                flags=frozenset({FLAG_DORMANT}),
            )
        )
        self.assertTrue(result.allowed)

    def test_reason_helper_matches_the_approved_table(self) -> None:
        self.assertIsNone(
            win_back_rejection_reason(
                lifecycle_status=LIFECYCLE_INACTIVE,
                flags=frozenset(),
            )
        )
        self.assertIsNone(
            win_back_rejection_reason(
                lifecycle_status=LIFECYCLE_ACTIVE,
                flags=frozenset({FLAG_AT_RISK}),
            )
        )
        self.assertEqual(
            win_back_rejection_reason(
                lifecycle_status=LIFECYCLE_NO_PURCHASE,
                flags=frozenset(),
            ),
            REASON_NO_PURCHASE_HISTORY,
        )
        for lifecycle in (LIFECYCLE_ACTIVE, LIFECYCLE_NO_NET_VALUE):
            self.assertEqual(
                win_back_rejection_reason(
                    lifecycle_status=lifecycle,
                    flags=frozenset(),
                ),
                REASON_NOT_INACTIVE_OR_AT_RISK,
            )


class TestOrderRules(unittest.TestCase):
    """Order presence, exact ownership and the approved draftable statuses."""

    def test_order_required_when_no_order_id_is_supplied(self) -> None:
        result = decide_order(order_id=None)
        self.assertEqual(result.reason_code, REASON_ORDER_REQUIRED)

    def test_order_not_found_when_the_order_row_is_missing(self) -> None:
        result = decide(
            PURPOSE_ORDER_FOLLOW_UP,
            profile=make_profile(),
            order_id=ORDER_ID,
            order=None,
        )
        self.assertEqual(result.reason_code, REASON_ORDER_NOT_FOUND)

    def test_order_not_found_when_owned_by_another_customer(self) -> None:
        result = decide_order(
            order=make_order(customer_id=OTHER_CUSTOMER_ID)
        )
        self.assertEqual(result.reason_code, REASON_ORDER_NOT_FOUND)

    def test_order_not_found_when_the_identifier_mismatches(self) -> None:
        result = decide_order(
            order=make_order(order_id=OTHER_ORDER_ID)
        )
        self.assertEqual(result.reason_code, REASON_ORDER_NOT_FOUND)

    def test_all_approved_draftable_statuses_are_allowed(self) -> None:
        for status in DRAFTABLE_STATUSES:
            result = decide_order(order=make_order(status=status))
            self.assertTrue(result.allowed, status)

    def test_every_other_order_status_is_not_draftable(self) -> None:
        for status in NON_DRAFTABLE_STATUSES:
            result = decide_order(order=make_order(status=status))
            self.assertFalse(result.allowed, status)
            self.assertEqual(
                result.reason_code,
                REASON_ORDER_NOT_DRAFTABLE,
                status,
            )

    def test_issue_support_uses_the_same_order_rules(self) -> None:
        result = decide_order(
            PURPOSE_ORDER_ISSUE_SUPPORT,
            order=make_order(status="refunded"),
        )
        self.assertEqual(result.reason_code, REASON_ORDER_NOT_DRAFTABLE)

    def test_win_back_ignores_an_irrelevant_order_argument(self) -> None:
        # The options endpoint may pass order_id while evaluating all
        # purposes; win-back must not accidentally become order-gated.
        result = decide_win_back()
        self.assertTrue(result.allowed)
        result_with_order_id = decide(
            PURPOSE_WIN_BACK,
            profile=make_profile(lifecycle_status=LIFECYCLE_INACTIVE),
            order_id=ORDER_ID,
            order=make_order(status="refunded"),
        )
        self.assertTrue(result_with_order_id.allowed)


class TestOpenDraftAndCooldown(unittest.TestCase):
    """Open-draft idempotency precedes the exact seven-day D15 window."""

    def test_open_draft_blocks_an_order_purpose(self) -> None:
        result = decide_order(open_draft_exists=True)
        self.assertEqual(result.reason_code, REASON_OPEN_DRAFT_EXISTS)

    def test_open_draft_blocks_win_back(self) -> None:
        result = decide_win_back(open_draft_exists=True)
        self.assertEqual(result.reason_code, REASON_OPEN_DRAFT_EXISTS)

    def test_open_draft_precedes_the_cooldown(self) -> None:
        result = decide_win_back(
            open_draft_exists=True,
            last_counted_win_back_at=AS_OF,
        )
        self.assertEqual(result.reason_code, REASON_OPEN_DRAFT_EXISTS)

    def test_exactly_seven_days_ago_counts(self) -> None:
        result = decide_win_back(
            last_counted_win_back_at=AS_OF
            - timedelta(days=WIN_BACK_COOLDOWN_DAYS)
        )
        self.assertEqual(result.reason_code, REASON_COOLDOWN_ACTIVE)

    def test_inside_the_window_counts(self) -> None:
        result = decide_win_back(
            last_counted_win_back_at=AS_OF - timedelta(days=1)
        )
        self.assertEqual(result.reason_code, REASON_COOLDOWN_ACTIVE)

    def test_just_outside_the_window_does_not_count(self) -> None:
        result = decide_win_back(
            last_counted_win_back_at=AS_OF
            - timedelta(days=WIN_BACK_COOLDOWN_DAYS)
            - timedelta(microseconds=1)
        )
        self.assertTrue(result.allowed)

    def test_a_future_timestamp_does_not_count(self) -> None:
        result = decide_win_back(
            last_counted_win_back_at=AS_OF + timedelta(days=1)
        )
        self.assertTrue(result.allowed)

    def test_cooldown_only_applies_to_win_back(self) -> None:
        result = decide_order(
            last_counted_win_back_at=AS_OF - timedelta(days=1)
        )
        self.assertTrue(result.allowed)

    def test_blocked_reasons_are_from_the_m1_vocabulary(self) -> None:
        blocked_results = [
            decide_order(order_id=None),
            decide(
                PURPOSE_ORDER_FOLLOW_UP,
                profile=make_profile(),
                order_id=ORDER_ID,
                order=None,
            ),
            decide_order(order=make_order(status="refunded")),
            decide_order(open_draft_exists=True),
            decide_win_back(open_draft_exists=True),
            decide_win_back(
                profile=make_profile(lifecycle_status=LIFECYCLE_ACTIVE)
            ),
            decide_win_back(
                profile=make_profile(lifecycle_status=LIFECYCLE_NO_PURCHASE)
            ),
            decide_win_back(
                last_counted_win_back_at=AS_OF - timedelta(days=1)
            ),
            decide_win_back(
                profile=make_profile(email_opt_out=True)
            ),
        ]
        for result in blocked_results:
            self.assertFalse(result.allowed)
            self.assertIn(result.reason_code, REASON_CODES)


class FakeCommunicationsRepository:
    """Read-only fake recording the two eligibility lookups."""

    def __init__(
        self,
        *,
        open_draft: object | None = None,
        last_win_back_at: datetime | None = None,
    ) -> None:
        self.open_draft = open_draft
        self.last_win_back_at = last_win_back_at
        self.open_draft_calls: list[dict[str, object]] = []
        self.win_back_calls: list[dict[str, object]] = []

    async def get_open_draft(
        self,
        *,
        customer_id: UUID,
        purpose: str,
        order_id: UUID | None,
    ):
        self.open_draft_calls.append(
            {
                "customer_id": customer_id,
                "purpose": purpose,
                "order_id": order_id,
            }
        )
        return self.open_draft

    async def get_latest_counted_win_back_created_at(
        self,
        *,
        customer_id: UUID,
        since: datetime,
        until: datetime,
    ):
        self.win_back_calls.append(
            {
                "customer_id": customer_id,
                "since": since,
                "until": until,
            }
        )
        return self.last_win_back_at


class TestServiceOrchestration(unittest.TestCase):
    """The service reads only the two facts and uses one injected ``as_of``."""

    def test_order_follow_up_queries_the_open_draft_by_order(self) -> None:
        repository = FakeCommunicationsRepository()
        service = CommunicationEligibilityService(repository)
        result = run_async(
            service.evaluate(
                profile=make_profile(),
                purpose=PURPOSE_ORDER_FOLLOW_UP,
                as_of=AS_OF,
                order_id=ORDER_ID,
                order=make_order(),
            )
        )
        self.assertTrue(result.allowed)
        self.assertEqual(
            repository.open_draft_calls,
            [
                {
                    "customer_id": CUSTOMER_ID,
                    "purpose": PURPOSE_ORDER_FOLLOW_UP,
                    "order_id": ORDER_ID,
                }
            ],
        )
        self.assertEqual(repository.win_back_calls, [])

    def test_order_purpose_without_an_order_skips_every_query(self) -> None:
        repository = FakeCommunicationsRepository()
        service = CommunicationEligibilityService(repository)
        result = run_async(
            service.evaluate(
                profile=make_profile(),
                purpose=PURPOSE_ORDER_FOLLOW_UP,
                as_of=AS_OF,
                order_id=None,
                order=None,
            )
        )
        self.assertEqual(result.reason_code, REASON_ORDER_REQUIRED)
        self.assertEqual(repository.open_draft_calls, [])
        self.assertEqual(repository.win_back_calls, [])

    def test_win_back_queries_the_null_order_draft_and_cooldown(self) -> None:
        repository = FakeCommunicationsRepository(
            last_win_back_at=AS_OF - timedelta(days=1)
        )
        service = CommunicationEligibilityService(repository)
        result = run_async(
            service.evaluate(
                profile=make_profile(lifecycle_status=LIFECYCLE_INACTIVE),
                purpose=PURPOSE_WIN_BACK,
                as_of=AS_OF,
            )
        )
        self.assertEqual(result.reason_code, REASON_COOLDOWN_ACTIVE)
        self.assertEqual(
            repository.open_draft_calls,
            [
                {
                    "customer_id": CUSTOMER_ID,
                    "purpose": PURPOSE_WIN_BACK,
                    "order_id": None,
                }
            ],
        )
        self.assertEqual(len(repository.win_back_calls), 1)
        call = repository.win_back_calls[0]
        self.assertEqual(call["customer_id"], CUSTOMER_ID)
        self.assertEqual(
            call["since"],
            AS_OF - timedelta(days=WIN_BACK_COOLDOWN_DAYS),
        )
        self.assertEqual(call["until"], AS_OF)

    def test_win_back_open_draft_skips_the_cooldown_query(self) -> None:
        repository = FakeCommunicationsRepository(
            open_draft=object(),
            last_win_back_at=AS_OF,
        )
        service = CommunicationEligibilityService(repository)
        result = run_async(
            service.evaluate(
                profile=make_profile(lifecycle_status=LIFECYCLE_INACTIVE),
                purpose=PURPOSE_WIN_BACK,
                as_of=AS_OF,
            )
        )
        self.assertEqual(result.reason_code, REASON_OPEN_DRAFT_EXISTS)
        self.assertEqual(repository.win_back_calls, [])

    def test_win_back_with_no_recent_communication_is_allowed(self) -> None:
        repository = FakeCommunicationsRepository()
        service = CommunicationEligibilityService(repository)
        result = run_async(
            service.evaluate(
                profile=make_profile(lifecycle_status=LIFECYCLE_INACTIVE),
                purpose=PURPOSE_WIN_BACK,
                as_of=AS_OF,
            )
        )
        self.assertTrue(result.allowed)
        self.assertEqual(len(repository.win_back_calls), 1)

    def test_opt_out_returns_before_any_communication_query(self) -> None:
        repository = FakeCommunicationsRepository()
        service = CommunicationEligibilityService(repository)
        result = run_async(
            service.evaluate(
                profile=make_profile(email_opt_out=True),
                purpose=PURPOSE_ORDER_FOLLOW_UP,
                as_of=AS_OF,
                order_id=ORDER_ID,
                order=make_order(),
            )
        )
        self.assertEqual(result.reason_code, REASON_CUSTOMER_OPTED_OUT)
        self.assertEqual(repository.open_draft_calls, [])
        self.assertEqual(repository.win_back_calls, [])

    def test_guest_win_back_returns_before_any_communication_query(self) -> None:
        repository = FakeCommunicationsRepository()
        service = CommunicationEligibilityService(repository)
        result = run_async(
            service.evaluate(
                profile=make_profile(
                    customer_type="guest",
                    lifecycle_status=LIFECYCLE_INACTIVE,
                ),
                purpose=PURPOSE_WIN_BACK,
                as_of=AS_OF,
            )
        )
        self.assertEqual(
            result.reason_code,
            REASON_GUEST_PURPOSE_NOT_ALLOWED,
        )
        self.assertEqual(repository.open_draft_calls, [])
        self.assertEqual(repository.win_back_calls, [])

    def test_non_draftable_order_returns_before_any_communication_query(
        self,
    ) -> None:
        repository = FakeCommunicationsRepository()
        service = CommunicationEligibilityService(repository)
        result = run_async(
            service.evaluate(
                profile=make_profile(),
                purpose=PURPOSE_ORDER_FOLLOW_UP,
                as_of=AS_OF,
                order_id=ORDER_ID,
                order=make_order(status="refunded"),
            )
        )
        self.assertEqual(result.reason_code, REASON_ORDER_NOT_DRAFTABLE)
        self.assertEqual(repository.open_draft_calls, [])
        self.assertEqual(repository.win_back_calls, [])

    def test_evaluate_for_customer_reuses_persisted_objects(self) -> None:
        repository = FakeCommunicationsRepository()
        service = CommunicationEligibilityService(repository)
        customer = SimpleNamespace(
            id=CUSTOMER_ID,
            customer_type="guest",
            email_opt_out=False,
        )
        segment = SimpleNamespace(
            lifecycle_status=LIFECYCLE_INACTIVE,
            flags=(),
        )
        order = SimpleNamespace(
            id=ORDER_ID,
            customer_id=CUSTOMER_ID,
            status="completed",
        )

        result = run_async(
            service.evaluate_for_customer(
                customer=customer,
                segment=segment,
                purpose=PURPOSE_ORDER_FOLLOW_UP,
                as_of=AS_OF,
                order=order,
            )
        )

        self.assertTrue(result.allowed)
        self.assertEqual(
            repository.open_draft_calls[0]["order_id"],
            ORDER_ID,
        )
        self.assertEqual(repository.win_back_calls, [])

    def test_evaluate_for_customer_enforces_the_guest_rule(self) -> None:
        repository = FakeCommunicationsRepository()
        service = CommunicationEligibilityService(repository)
        customer = SimpleNamespace(
            id=CUSTOMER_ID,
            customer_type="guest",
            email_opt_out=False,
        )
        segment = SimpleNamespace(
            lifecycle_status=LIFECYCLE_INACTIVE,
            flags=(),
        )

        result = run_async(
            service.evaluate_for_customer(
                customer=customer,
                segment=segment,
                purpose=PURPOSE_WIN_BACK,
                as_of=AS_OF,
            )
        )

        self.assertEqual(
            result.reason_code,
            REASON_GUEST_PURPOSE_NOT_ALLOWED,
        )

    def test_service_rejects_a_naive_as_of_before_any_query(self) -> None:
        repository = FakeCommunicationsRepository()
        service = CommunicationEligibilityService(repository)
        with self.assertRaises(ValueError):
            run_async(
                service.evaluate(
                    profile=make_profile(),
                    purpose=PURPOSE_ORDER_FOLLOW_UP,
                    as_of=datetime(2026, 12, 8, 12, 0),
                    order_id=ORDER_ID,
                    order=make_order(),
                )
            )
        self.assertEqual(repository.open_draft_calls, [])
        self.assertEqual(repository.win_back_calls, [])

    def test_service_rejects_an_unknown_purpose_before_any_query(self) -> None:
        repository = FakeCommunicationsRepository()
        service = CommunicationEligibilityService(repository)
        with self.assertRaises(ValueError):
            run_async(
                service.evaluate(
                    profile=make_profile(),
                    purpose="newsletter",
                    as_of=AS_OF,
                )
            )
        self.assertEqual(repository.open_draft_calls, [])
        self.assertEqual(repository.win_back_calls, [])


class TestProfileAdapters(unittest.TestCase):
    """Adapters reuse the persisted customer row and Phase 1 segment/order."""

    def test_customer_profile_combines_row_and_phase_one_segment(self) -> None:
        customer = SimpleNamespace(
            id=CUSTOMER_ID,
            customer_type="guest",
            email_opt_out=True,
        )
        segment = SimpleNamespace(
            lifecycle_status=LIFECYCLE_INACTIVE,
            flags=(FLAG_AT_RISK, FLAG_DORMANT),
        )
        profile = CustomerEligibilityProfile.from_customer_and_segment(
            customer,
            segment,
        )
        self.assertEqual(profile.customer_id, CUSTOMER_ID)
        self.assertEqual(profile.customer_type, "guest")
        self.assertTrue(profile.email_opt_out)
        self.assertEqual(profile.lifecycle_status, LIFECYCLE_INACTIVE)
        self.assertEqual(
            profile.flags,
            frozenset({FLAG_AT_RISK, FLAG_DORMANT}),
        )

    def test_customer_profile_has_no_pii_fields(self) -> None:
        field_names = {
            field.name for field in dataclasses.fields(CustomerEligibilityProfile)
        }
        self.assertEqual(
            field_names,
            {
                "customer_id",
                "customer_type",
                "email_opt_out",
                "lifecycle_status",
                "flags",
            },
        )

    def test_order_profile_uses_only_identity_and_status(self) -> None:
        order = SimpleNamespace(
            id=ORDER_ID,
            customer_id=CUSTOMER_ID,
            status="on-hold",
            billing_email="should-never-be-read@example.com",
        )
        profile = OrderEligibilityProfile.from_order(order)
        self.assertEqual(profile.order_id, ORDER_ID)
        self.assertEqual(profile.customer_id, CUSTOMER_ID)
        self.assertEqual(profile.status, "on-hold")
        self.assertEqual(
            {field.name for field in dataclasses.fields(OrderEligibilityProfile)},
            {"order_id", "customer_id", "status"},
        )


class TestInputValidation(unittest.TestCase):
    """Invalid inputs fail closed before any decision or query."""

    def test_unknown_purpose_raises(self) -> None:
        with self.assertRaises(ValueError):
            decide("newsletter")

    def test_naive_as_of_raises(self) -> None:
        with self.assertRaises(ValueError):
            decide_order(as_of=datetime(2026, 12, 8, 12, 0))

    def test_non_datetime_as_of_raises_type_error(self) -> None:
        with self.assertRaises(TypeError):
            decide_order(as_of="2026-12-08T12:00:00Z")

    def test_naive_cooldown_timestamp_raises(self) -> None:
        with self.assertRaises(ValueError):
            decide_win_back(
                last_counted_win_back_at=datetime(2026, 12, 8, 12, 0)
            )


if __name__ == "__main__":
    unittest.main()
