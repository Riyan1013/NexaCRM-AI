"""Deterministic communication eligibility (AI Phase 3, M2).

This module answers one question for one customer, purpose and optional
order: *may an AI email draft be created now?* It returns a stable
allowed/blocked decision plus a reason code, with no Gemini call, no
database write and no clock read.

Design
------
The decision is a pure function of trusted data:

* the persisted customer row (``customer_type``, ``email_opt_out``);
* the existing Phase 1 customer segment (``lifecycle_status``, ``flags``);
* the existing order row for order-related purposes;
* whether an open draft already exists for the same request;
* the newest counted win-back communication inside the D15 window;
* the single ``as_of`` instant supplied by the caller.

:func:`evaluate_eligibility` is pure and independently testable.
:class:`CommunicationEligibilityService` is a thin async facade that reads
the two communication facts through
:class:`~app.repositories.communications.CommunicationsRepository` and
delegates every rule to M1's tables. It never reads request payload fields
such as "is_guest" or "opted_out": callers must build the profile from the
persisted customer row and the Phase 1 segment with
:meth:`CustomerEligibilityProfile.from_customer_and_segment`, and wrap an
order loaded through the existing order repository with
:meth:`OrderEligibilityProfile.from_order`.

Approved rules implemented here (M1 is the single source of truth):

* D14 - email opt-out blocks every purpose, including order-related ones.
* guests may receive only the two order-related purposes;
* win-back requires lifecycle ``inactive`` or the Phase 1 ``at_risk`` flag;
  dormant customers qualify through ``inactive`` and are not a separate
  permit;
* ``no_purchase`` maps to ``no_purchase_history``; other ineligible
  lifecycles map to ``not_inactive_or_at_risk``;
* order-related purposes require a draftable order owned by the customer;
* an existing open draft is reported as ``open_draft_exists`` and takes
  precedence over the seven-day cooldown;
* D15 - a counted win-back in the previous seven days blocks a new one.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from app.repositories.communications import CommunicationsRepository
from app.services.ai.communication_rules import (
    DRAFTABLE_ORDER_STATUSES,
    EMAIL_OPT_OUT_BLOCKED_PURPOSES,
    GUEST_ALLOWED_PURPOSES,
    ORDER_REQUIRED_PURPOSES,
    PURPOSE_CATEGORIES,
    PURPOSE_WIN_BACK,
    PURPOSES,
    REASON_COOLDOWN_ACTIVE,
    REASON_CUSTOMER_OPTED_OUT,
    REASON_GUEST_PURPOSE_NOT_ALLOWED,
    REASON_NOT_INACTIVE_OR_AT_RISK,
    REASON_OPEN_DRAFT_EXISTS,
    REASON_ORDER_NOT_DRAFTABLE,
    REASON_ORDER_NOT_FOUND,
    REASON_ORDER_REQUIRED,
    WIN_BACK_ALLOWED_FLAGS,
    WIN_BACK_ALLOWED_LIFECYCLES,
    WIN_BACK_COOLDOWN_DAYS,
    WIN_BACK_REASON_BY_LIFECYCLE,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.database.models import Customer, Order
    from app.services.ai.segmentation import CustomerSegment

__all__ = [
    "CommunicationEligibilityService",
    "CustomerEligibilityProfile",
    "EligibilityResult",
    "OrderEligibilityProfile",
    "evaluate_eligibility",
    "win_back_rejection_reason",
]

#: The persisted customer type that is eligible for retention purposes.
_REGISTERED_CUSTOMER_TYPE = "registered"


@dataclass(frozen=True, slots=True)
class CustomerEligibilityProfile:
    """Trusted, PII-free customer inputs for one eligibility decision.

    Build this from the persisted :class:`~app.database.models.Customer` row
    and the existing Phase 1 :class:`~app.services.ai.segmentation.CustomerSegment`;
    never from a request body. The structure deliberately carries no email,
    name or phone: eligibility needs only the customer's type, consent flag,
    lifecycle and flags.
    """

    customer_id: UUID
    customer_type: str
    email_opt_out: bool
    lifecycle_status: str
    flags: frozenset[str] = frozenset()

    @classmethod
    def from_customer_and_segment(
        cls,
        customer: "Customer",
        segment: "CustomerSegment",
    ) -> "CustomerEligibilityProfile":
        """Combine the persisted consent/type with the Phase 1 segment.

        ``customer_type`` and ``email_opt_out`` come from the customer row
        (authoritative for the guest rule and D14). ``lifecycle_status`` and
        ``flags`` come from the Phase 1 segmentation engine, so no lifecycle
        or at-risk rule is reimplemented here.
        """
        return cls(
            customer_id=customer.id,
            customer_type=customer.customer_type,
            email_opt_out=bool(customer.email_opt_out),
            lifecycle_status=segment.lifecycle_status,
            flags=frozenset(segment.flags),
        )


@dataclass(frozen=True, slots=True)
class OrderEligibilityProfile:
    """Trusted order inputs for an order-related eligibility decision.

    Wrap an order loaded through the existing order repository with
    :meth:`from_order`. Only the identifiers and status are needed; no
    monetary or personal order data enters eligibility.
    """

    order_id: UUID
    customer_id: UUID | None
    status: str

    @classmethod
    def from_order(cls, order: "Order") -> "OrderEligibilityProfile":
        """Take the approved order context from a persisted order row."""
        return cls(
            order_id=order.id,
            customer_id=order.customer_id,
            status=order.status,
        )


@dataclass(frozen=True, slots=True)
class EligibilityResult:
    """One deterministic eligibility decision.

    ``allowed`` is the final decision. ``reason_code`` is ``None`` when
    allowed and one of the closed M1 reason codes when blocked. ``category``
    is the M1 purpose category (``order_related`` or ``retention``).
    """

    purpose: str
    category: str
    allowed: bool
    reason_code: str | None

    @property
    def blocked(self) -> bool:
        """Whether this purpose is blocked."""
        return not self.allowed


def _require_aware_as_of(as_of: object) -> None:
    """Reject naive/invalid ``as_of`` values before any decision or query.

    The Phase 1 engine uses the same convention: the caller reads the clock
    once at the router boundary and passes a timezone-aware instant down.
    """
    if not isinstance(as_of, datetime):
        raise TypeError("as_of must be a datetime")
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError(
            "as_of must be a timezone-aware datetime (UTC recommended)"
        )


def _require_known_purpose(purpose: str) -> None:
    """Fail closed on a purpose outside the approved M1 vocabulary."""
    if purpose not in PURPOSES:
        raise ValueError(f"purpose must be one of {PURPOSES}")


def win_back_rejection_reason(
    *,
    lifecycle_status: str,
    flags: Iterable[str],
) -> str | None:
    """Return the M1 win-back lifecycle reason, or ``None`` when eligible.

    The approved rule is "lifecycle ``inactive`` **or** the Phase 1
    ``at_risk`` flag". Dormant is a subset of inactive in Phase 1 and is
    therefore not a separate permit. When neither applies, M1's lifecycle
    map supplies ``no_purchase_history`` for ``no_purchase`` and the generic
    ``not_inactive_or_at_risk`` for every other ineligible lifecycle.
    """
    if lifecycle_status in WIN_BACK_ALLOWED_LIFECYCLES:
        return None
    if WIN_BACK_ALLOWED_FLAGS.intersection(flags):
        return None
    return WIN_BACK_REASON_BY_LIFECYCLE.get(
        lifecycle_status,
        REASON_NOT_INACTIVE_OR_AT_RISK,
    )


def evaluate_eligibility(
    *,
    profile: CustomerEligibilityProfile,
    purpose: str,
    as_of: datetime,
    order_id: UUID | None = None,
    order: OrderEligibilityProfile | None = None,
    open_draft_exists: bool = False,
    last_counted_win_back_at: datetime | None = None,
) -> EligibilityResult:
    """Decide whether one AI email draft is allowed at ``as_of``.

    This function is pure: it receives already-loaded facts and returns the
    decision. It performs no I/O, reads no clock and writes nothing.

    Precedence is deliberate and matches the approved plan:

    1. D14 global email opt-out (all purposes);
    2. guest restriction (retention purposes only);
    3. win-back lifecycle/at-risk gate;
    4. order presence, ownership and draftable status for order purposes;
    5. an existing open draft (reported instead of generating a duplicate);
    6. D15 seven-day win-back cooldown.

    Step 5 precedes step 6, as required for an existing open win-back draft.
    """
    _require_aware_as_of(as_of)
    _require_known_purpose(purpose)

    category = PURPOSE_CATEGORIES[purpose]

    def blocked(reason_code: str) -> EligibilityResult:
        return EligibilityResult(
            purpose=purpose,
            category=category,
            allowed=False,
            reason_code=reason_code,
        )

    # D14: opt-out is global. It is checked first so no purpose can expose
    # an order-related exception.
    if profile.email_opt_out and purpose in EMAIL_OPT_OUT_BLOCKED_PURPOSES:
        return blocked(REASON_CUSTOMER_OPTED_OUT)

    # Guests may receive order-related drafts only. Any non-registered
    # profile is treated as a guest for this gate, so unknown data fails
    # closed for retention purposes.
    if (
        profile.customer_type != _REGISTERED_CUSTOMER_TYPE
        and purpose not in GUEST_ALLOWED_PURPOSES
    ):
        return blocked(REASON_GUEST_PURPOSE_NOT_ALLOWED)

    # Registered win-back needs an inactive lifecycle or the at_risk flag.
    if purpose == PURPOSE_WIN_BACK:
        win_back_reason = win_back_rejection_reason(
            lifecycle_status=profile.lifecycle_status,
            flags=profile.flags,
        )
        if win_back_reason is not None:
            return blocked(win_back_reason)

    # Order-related purposes need a real, owned, draftable order.
    if purpose in ORDER_REQUIRED_PURPOSES:
        if order_id is None:
            return blocked(REASON_ORDER_REQUIRED)
        if (
            order is None
            or order.order_id != order_id
            or order.customer_id != profile.customer_id
        ):
            return blocked(REASON_ORDER_NOT_FOUND)
        if order.status not in DRAFTABLE_ORDER_STATUSES:
            return blocked(REASON_ORDER_NOT_DRAFTABLE)

    # An open draft for this exact request is idempotent, not a new draft.
    # It takes precedence over the win-back cooldown check.
    if open_draft_exists:
        return blocked(REASON_OPEN_DRAFT_EXISTS)

    # D15: count draft/approved/sent win-back communications in the
    # preceding seven days. Exactly seven days ago still counts; anything
    # older (or in the future relative to ``as_of``) does not.
    if purpose == PURPOSE_WIN_BACK and last_counted_win_back_at is not None:
        if (
            last_counted_win_back_at.tzinfo is None
            or last_counted_win_back_at.utcoffset() is None
        ):
            raise ValueError(
                "last_counted_win_back_at must be timezone-aware"
            )
        window_start = as_of - timedelta(days=WIN_BACK_COOLDOWN_DAYS)
        if window_start <= last_counted_win_back_at <= as_of:
            return blocked(REASON_COOLDOWN_ACTIVE)

    return EligibilityResult(
        purpose=purpose,
        category=category,
        allowed=True,
        reason_code=None,
    )


class CommunicationEligibilityService:
    """Async facade over the pure eligibility decision.

    The service owns exactly two reads - the matching open draft and, for a
    win-back without an open draft, the latest counted win-back inside the
    D15 window. Customer, order and Phase 1 segment loading stay in the
    existing repositories/service and are adapted by the caller; this keeps
    the decision independently testable and avoids duplicating those rules.

    It never writes, never calls Gemini and never reads the system clock.
    """

    def __init__(self, communications: CommunicationsRepository) -> None:
        self._communications = communications

    async def evaluate_for_customer(
        self,
        *,
        customer: "Customer",
        segment: "CustomerSegment",
        purpose: str,
        as_of: datetime,
        order: "Order | None" = None,
    ) -> EligibilityResult:
        """Evaluate using the persisted customer, Phase 1 segment and order.

        This is the convenience entry point for the M3 options endpoint: the
        router loads the customer with the existing customer repository, the
        Phase 1 profile with ``AIMetricsService.get_customer_profile`` and the
        optional order with the existing order repository, then passes those
        trusted objects here. The adapters copy only the fields eligibility
        needs, so no lifecycle, risk, consent, guest or order rule is
        reimplemented.

        Retention purposes ignore the optional order: the options endpoint
        evaluates all purposes against one optional ``order_id`` query
        parameter, while the M3 draft-creation route separately rejects a
        win-back request that carries order context.
        """
        profile = CustomerEligibilityProfile.from_customer_and_segment(
            customer,
            segment,
        )
        order_profile = (
            OrderEligibilityProfile.from_order(order)
            if order is not None
            else None
        )
        order_id = order.id if order is not None else None
        return await self.evaluate(
            profile=profile,
            purpose=purpose,
            as_of=as_of,
            order_id=order_id,
            order=order_profile,
        )

    async def evaluate(
        self,
        *,
        profile: CustomerEligibilityProfile,
        purpose: str,
        as_of: datetime,
        order_id: UUID | None = None,
        order: OrderEligibilityProfile | None = None,
    ) -> EligibilityResult:
        """Read the communication facts and return the eligibility decision.

        ``profile`` must be built from trusted persisted/Phase 1 data (see
        :meth:`CustomerEligibilityProfile.from_customer_and_segment`).
        ``order`` must be the wrapped order loaded by the existing order
        repository when ``order_id`` is supplied. A single ``as_of`` drives
        both the cooldown query bounds and the decision.
        """
        # Run the deterministic gates first: opt-out (D14), guest
        # restriction, win-back lifecycle and order presence/ownership/
        # status. A blocked request needs no communication lookup at all.
        # The same pure function runs again after the two communication
        # facts are read, so the rules live in exactly one place.
        precheck = evaluate_eligibility(
            profile=profile,
            purpose=purpose,
            as_of=as_of,
            order_id=order_id,
            order=order,
        )
        if not precheck.allowed:
            return precheck

        open_draft = None
        if purpose in ORDER_REQUIRED_PURPOSES:
            # The precheck above already guaranteed an order id for order
            # purposes, so this lookup always has a request identity.
            open_draft = await self._communications.get_open_draft(
                customer_id=profile.customer_id,
                purpose=purpose,
                order_id=order_id,
            )
        else:
            # Retention purposes carry no order context.
            open_draft = await self._communications.get_open_draft(
                customer_id=profile.customer_id,
                purpose=purpose,
                order_id=None,
            )

        last_counted_win_back_at = None
        if purpose == PURPOSE_WIN_BACK and open_draft is None:
            last_counted_win_back_at = (
                await self._communications.get_latest_counted_win_back_created_at(
                    customer_id=profile.customer_id,
                    since=as_of
                    - timedelta(days=WIN_BACK_COOLDOWN_DAYS),
                    until=as_of,
                )
            )

        return evaluate_eligibility(
            profile=profile,
            purpose=purpose,
            as_of=as_of,
            order_id=order_id,
            order=order,
            open_draft_exists=open_draft is not None,
            last_counted_win_back_at=last_counted_win_back_at,
        )
