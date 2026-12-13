"""Communication reads and the M6 draft write path (AI Phase 3).

The Phase 3 draft workflow needs these lookups before any Gemini call or
write:

* the open draft for one request ``(customer, purpose, order)`` - used for the
  idempotent "return the existing draft" path;
* every open draft of a customer - used by the communication-options view;
* the latest counted win-back communication inside the seven-day cooldown
  window - used by D15;
* recent purchased line items - optional context for win-back facts.

M6 adds the transaction-scoped advisory lock and the single atomic write that
creates the ``ai_insights`` provenance row and its ``communications`` draft
together (plan E.2/E.3). M7 adds the review-queue reads and the
status/content writes for list, detail, edit and transitions. Row-level
locking is applied only by :meth:`get_for_update`; the service owns the
transaction boundary and commits after the write methods flush. Read methods
never read the system clock: callers pass the exact ``as_of``-derived bounds.
Status vocabularies and the cooldown length come from
:mod:`app.services.ai.communication_rules`, the single source of truth
approved in M1.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    ColumnExpressionArgument,
    func,
    literal,
    select,
)

from app.database.models import AIInsight, Communication, Order, OrderItem
from app.repositories.base import BaseRepository, page_to_offset
from app.services.ai.communication_rules import (
    CHANNEL_EMAIL,
    COMMUNICATION_STATUS_APPROVED,
    COMMUNICATION_STATUS_DISCARDED,
    COMMUNICATION_STATUS_DRAFT,
    COMMUNICATION_STATUS_SENT,
    COOLDOWN_COUNTED_STATUSES,
    DRAFTABLE_ORDER_STATUSES,
    GENERATED_BY_AI,
    OPEN_DRAFT_STATUSES,
    PURPOSE_WIN_BACK,
)

__all__ = ["CommunicationsRepository"]

#: Maximum number of purchased line items loaded for win-back prompt facts.
#: The facts builder deduplicates names and keeps at most three.
_PURCHASED_ITEM_QUERY_LIMIT = 12


def _request_lock_key(
    *,
    customer_id: UUID,
    purpose: str,
    order_id: UUID | None,
) -> int:
    """Return a deterministic signed 64-bit advisory-lock key.

    The key is derived from exactly ``(customer, purpose, order)`` so two
    concurrent requests for the same request identity serialise, while
    different customers or purposes do not block each other.
    """

    material = f"{customer_id}:{purpose}:{order_id or ''}".encode("utf-8")
    digest = hashlib.blake2b(material, digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


class CommunicationsRepository(BaseRepository):
    """Read access plus the M6 draft/provenance write path.

    Constructed per request with the request-scoped ``AsyncSession`` (see
    :class:`~app.repositories.base.BaseRepository`); it never creates a
    session. The write method flushes but never commits or rolls back, so the
    service owns the transaction boundary.
    """

    async def get_open_draft(
        self,
        *,
        customer_id: UUID,
        purpose: str,
        order_id: UUID | None,
    ) -> Communication | None:
        """Return the newest open email draft for one request, or ``None``.

        A request is identified by ``(customer_id, purpose, order_id)``.
        ``order_id=None`` means "no order context" (the win-back case) and
        matches only rows whose ``order_id`` is null. Order-related requests
        always pass their real order id, so a draft for another order can
        never be mistaken for this request.

        Only ``draft`` and ``approved`` rows are open (D15/M1): ``sent``,
        ``failed`` and ``discarded`` rows never satisfy the idempotent
        lookup. The newest row wins, with the UUID as a deterministic
        tie-break for identical timestamps.
        """
        conditions = [
            Communication.customer_id == customer_id,
            Communication.purpose == purpose,
            Communication.channel == CHANNEL_EMAIL,
            Communication.status.in_(OPEN_DRAFT_STATUSES),
        ]
        if order_id is None:
            conditions.append(Communication.order_id.is_(None))
        else:
            conditions.append(Communication.order_id == order_id)

        statement = (
            select(Communication)
            .where(*conditions)
            .order_by(
                Communication.created_at.desc(),
                Communication.id.desc(),
            )
            .limit(1)
        )
        return await self.session.scalar(statement)

    async def list_open_drafts(
        self,
        *,
        customer_id: UUID,
    ) -> Sequence[Communication]:
        """Return every open email draft of one customer, newest first.

        Used by the communication-options response so the operator can see
        which requests already have a reviewable draft. Ordering is
        deterministic: ``created_at DESC, id DESC``. No pagination is
        applied because the Phase 3 review queue is intentionally small.
        """
        statement = (
            select(Communication)
            .where(
                Communication.customer_id == customer_id,
                Communication.channel == CHANNEL_EMAIL,
                Communication.status.in_(OPEN_DRAFT_STATUSES),
            )
            .order_by(
                Communication.created_at.desc(),
                Communication.id.desc(),
            )
        )
        result = await self.session.execute(statement)
        return result.scalars().all()

    async def list(
        self,
        *,
        page: int,
        page_size: int,
        status: str | None = None,
        customer_id: UUID | None = None,
        purpose: str | None = None,
    ) -> tuple[Sequence[Communication], int]:
        """Return one page of email communications plus the total count.

        M7 review queue: ``status``, ``customer_id`` and ``purpose`` are
        optional exact filters. Only email rows are exposed by the Phase 3
        API. Ordering is deterministic: ``created_at DESC, id DESC``.
        ``page`` and ``page_size`` are validated by the API layer.
        """

        conditions: list[ColumnExpressionArgument[bool]] = [
            Communication.channel == CHANNEL_EMAIL,
        ]
        if status is not None:
            conditions.append(Communication.status == status)
        if customer_id is not None:
            conditions.append(Communication.customer_id == customer_id)
        if purpose is not None:
            conditions.append(Communication.purpose == purpose)

        count_result = await self.session.execute(
            select(func.count()).select_from(Communication).where(*conditions)
        )
        total_records = count_result.scalar_one()

        rows_result = await self.session.execute(
            select(Communication)
            .where(*conditions)
            .order_by(
                Communication.created_at.desc(),
                Communication.id.desc(),
            )
            .offset(page_to_offset(page, page_size))
            .limit(page_size)
        )
        return rows_result.scalars().all(), total_records

    async def get(self, communication_id: UUID) -> Communication | None:
        """Return one email communication by id, or ``None``.

        Non-email rows are deliberately invisible to the Phase 3 API.
        """
        return await self.session.scalar(
            select(Communication).where(
                Communication.id == communication_id,
                Communication.channel == CHANNEL_EMAIL,
            )
        )

    async def get_for_update(
        self,
        communication_id: UUID,
    ) -> Communication | None:
        """Load one email communication with a row-level write lock.

        The ``SELECT ... FOR UPDATE`` lock is held until the service commits
        or rolls back, so two concurrent transitions on the same row cannot
        both observe the same source status.
        """
        statement = (
            select(Communication)
            .where(
                Communication.id == communication_id,
                Communication.channel == CHANNEL_EMAIL,
            )
            .with_for_update()
        )
        return await self.session.scalar(statement)

    async def get_latest_counted_win_back_created_at(
        self,
        *,
        customer_id: UUID,
        since: datetime,
        until: datetime,
    ) -> datetime | None:
        """Return the newest counted win-back creation time in a window.

        D15 counts ``draft``, ``approved`` and ``sent`` win-back
        communications created at or after ``as_of - 7 days`` and at or
        before ``as_of``; ``discarded`` (and ``failed``) never count.
        ``since`` and ``until`` are supplied by the service from its single
        injected ``as_of`` value, so this repository never reads the clock.

        The result is a ``datetime`` rather than a row because eligibility
        only needs "does a counted win-back exist in the window?". The
        service applies the exact boundary comparison against the same
        ``as_of``; the SQL bounds are a defensive pre-filter.
        """
        if since > until:
            raise ValueError("since must be earlier than or equal to until")

        statement = select(func.max(Communication.created_at)).where(
            Communication.customer_id == customer_id,
            Communication.purpose == PURPOSE_WIN_BACK,
            Communication.status.in_(COOLDOWN_COUNTED_STATUSES),
            Communication.created_at >= since,
            Communication.created_at <= until,
        )
        return await self.session.scalar(statement)

    async def list_purchased_items(
        self,
        *,
        customer_id: UUID,
        limit: int = _PURCHASED_ITEM_QUERY_LIMIT,
    ) -> Sequence[OrderItem]:
        """Return recent purchased line items for win-back facts.

        Only orders in an approved draftable status count, so cancelled,
        failed, refunded, pending, draft and trashed orders never contribute
        product names. Newest orders come first; the facts builder deduplicates
        names and keeps at most three. This method reads no clock.
        """

        if limit < 1:
            raise ValueError("limit must be positive")

        statement = (
            select(OrderItem)
            .join(Order, OrderItem.order_id == Order.id)
            .where(
                Order.customer_id == customer_id,
                Order.status.in_(DRAFTABLE_ORDER_STATUSES),
            )
            .order_by(
                Order.woo_created_at.desc(),
                OrderItem.id.desc(),
            )
            .limit(limit)
        )
        result = await self.session.execute(statement)
        return result.scalars().all()

    async def get_insight(self, insight_id: UUID) -> AIInsight | None:
        """Return one provenance insight row, or ``None``."""
        return await self.session.get(AIInsight, insight_id)

    async def acquire_request_lock(
        self,
        *,
        customer_id: UUID,
        purpose: str,
        order_id: UUID | None,
    ) -> None:
        """Take the transaction-scoped advisory lock for one draft request.

        Mirrors the order-sync lock: ``pg_advisory_xact_lock`` is released by
        COMMIT or ROLLBACK, including a dropped connection, and works behind
        transaction-mode poolers. It serialises only the same
        ``(customer, purpose, order)`` identity.
        """

        key = _request_lock_key(
            customer_id=customer_id,
            purpose=purpose,
            order_id=order_id,
        )
        await self.session.execute(
            select(func.pg_advisory_xact_lock(literal(key, BigInteger))),
        )

    async def create_ai_draft(
        self,
        *,
        customer_id: UUID,
        order_id: UUID | None,
        purpose: str,
        subject: str,
        body: str,
        rationale: str,
        source: str,
        model_name: str,
        prompt_version: str,
        facts_snapshot: dict[str, Any],
        lint_snapshot: dict[str, Any],
        as_of: datetime,
    ) -> tuple[Communication, AIInsight]:
        """Insert the provenance insight and its draft in one flush pair.

        Both rows are added to the caller's transaction; the service commits
        once after this method returns. The insight captures what was sent to
        Gemini (facts), the generation source, the model and the lint result,
        so ``communications.insight_id`` links the audit trail without a
        migration.
        """

        insight = AIInsight(
            customer_id=customer_id,
            insight_type="engagement_recommendation",
            title=f"{purpose} draft rationale",
            summary=rationale,
            recommendations=[],
            priority=None,
            status="active",
            metrics_snapshot={
                "schema_version": 1,
                "source": source,
                "as_of": as_of.isoformat(),
                "facts": facts_snapshot,
                "lint": lint_snapshot,
            },
            model_name=model_name,
            prompt_version=prompt_version,
            generated_at=as_of,
            created_at=as_of,
            updated_at=as_of,
        )
        self.session.add(insight)
        await self.session.flush()
        await self.session.refresh(insight)

        draft = Communication(
            customer_id=customer_id,
            order_id=order_id,
            insight_id=insight.id,
            channel=CHANNEL_EMAIL,
            purpose=purpose,
            subject=subject,
            body=body,
            status=COMMUNICATION_STATUS_DRAFT,
            generated_by=GENERATED_BY_AI,
            reviewed_by=None,
            reviewed_at=None,
            sent_at=None,
            created_at=as_of,
            updated_at=as_of,
        )
        self.session.add(draft)
        await self.session.flush()
        await self.session.refresh(draft)
        return draft, insight

    async def update_draft_content(
        self,
        draft: Communication,
        *,
        subject: str,
        body: str,
        updated_at: datetime,
    ) -> Communication:
        """Apply a human edit and return the row to ``draft``.

        Editing an approved draft cancels the approval (callers pass the
        resolved subject/body). ``reviewed_by``/``reviewed_at`` are always
        cleared; the database constraint requires both to be present only
        for ``approved``/``sent`` rows.
        """

        draft.subject = subject
        draft.body = body
        draft.status = COMMUNICATION_STATUS_DRAFT
        draft.reviewed_by = None
        draft.reviewed_at = None
        draft.sent_at = None
        draft.updated_at = updated_at
        await self.session.flush()
        await self.session.refresh(draft)
        return draft

    async def approve_draft(
        self,
        draft: Communication,
        *,
        reviewed_by: UUID,
        reviewed_at: datetime,
        updated_at: datetime,
    ) -> Communication:
        """Set the review fields and move a draft to ``approved``."""

        draft.status = COMMUNICATION_STATUS_APPROVED
        draft.reviewed_by = reviewed_by
        draft.reviewed_at = reviewed_at
        draft.sent_at = None
        draft.updated_at = updated_at
        await self.session.flush()
        await self.session.refresh(draft)
        return draft

    async def discard_draft(
        self,
        draft: Communication,
        *,
        updated_at: datetime,
    ) -> Communication:
        """Move a draft or approved row to ``discarded``.

        Reviewer audit fields are intentionally preserved.
        """

        draft.status = COMMUNICATION_STATUS_DISCARDED
        draft.updated_at = updated_at
        await self.session.flush()
        await self.session.refresh(draft)
        return draft

    async def mark_draft_sent(
        self,
        draft: Communication,
        *,
        sent_at: datetime,
        updated_at: datetime,
    ) -> Communication:
        """Record an external human send; reviewer audit fields are kept."""

        draft.status = COMMUNICATION_STATUS_SENT
        draft.sent_at = sent_at
        draft.updated_at = updated_at
        await self.session.flush()
        await self.session.refresh(draft)
        return draft
