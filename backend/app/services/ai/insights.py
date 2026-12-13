"""Customer insight generation for AI Phase 3, M8 (plan D.2).

The ``POST /api/v1/ai/customers/{customer_id}/insight`` endpoint returns an
on-demand, non-persisted summary of one customer plus suggested next steps.
This module owns four things:

* the strict facts payload is built by :func:`build_insight_facts` and
  serialized by :mod:`app.services.ai.redaction` (PII-free, no identifiers
  and no absolute timestamps);
* generation uses the existing Phase 2 client with purpose ``insight`` and
  prompt version ``insight_v1``; content failures get exactly one repair and
  then the deterministic fallback;
* every suggested ``draft_win_back`` action is decided by the existing M2
  eligibility service, never by Gemini, and is recomputed on cache hits;
* a small, bounded, process-local cache avoids repeated provider calls.

The endpoint never writes to the database. The read transaction is rolled
back before Gemini runs, following the M6 pattern, so provider latency never
holds a database connection.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.prompts import insight_v1
from app.repositories.ai_metrics import AIMetricsRepository
from app.repositories.communications import CommunicationsRepository
from app.repositories.customers import CustomerRepository
from app.schemas.ai_insights import (
    CustomerInsightOut,
    InsightFactUsedOut,
    InsightObservationOut,
    InsightRecommendedActionOut,
)
from app.services.ai.communication_eligibility import (
    CommunicationEligibilityService,
)
from app.services.ai.communication_rules import (
    INSIGHT_ACTION_DRAFT_WIN_BACK,
    MODEL_NAME_DETERMINISTIC,
    PROMPT_VERSION_INSIGHT,
    PURPOSE_WIN_BACK,
    SOURCE_DETERMINISTIC_FALLBACK,
    SOURCE_GEMINI,
)
from app.services.ai.errors import AIInvalidResponse, AITimeout
from app.services.ai.gemini_client import GeminiClient
from app.services.ai.metrics import AIMetricsService
from app.services.ai.redaction import (
    InsightFacts,
    build_insight_facts,
    serialize_facts,
)
from app.services.ai.templates import (
    FallbackTemplateError,
    build_fallback_insight,
)
from app.services.ai.validation import (
    InsightOutput,
    validate_insight_output,
)

logger = logging.getLogger(__name__)

__all__ = [
    "INSIGHT_CACHE_MAX_ENTRIES",
    "INSIGHT_CACHE_TTL_SECONDS",
    "INSIGHT_GENERATION_DEADLINE_SECONDS",
    "InsightCache",
    "InsightNotFoundError",
    "InsightService",
    "get_insight_cache",
]

#: Short TTL for one cached narrative. Insights are on-demand and the facts
#: behind them change slowly; five minutes keeps a review session cheap
#: without serving noticeably stale content.
INSIGHT_CACHE_TTL_SECONDS = 300.0

#: Hard bound on process-wide cached customers. Each entry stores only the
#: bounded narrative and its fact summary, so this stays small.
INSIGHT_CACHE_MAX_ENTRIES = 256

#: Outer deadline for the first attempt plus one repair. Provider-level
#: timeouts remain the Phase 2 client's responsibility.
INSIGHT_GENERATION_DEADLINE_SECONDS = 45.0

_INSIGHT_PURPOSE = "insight"
_SCHEMA_INVALID_CODE = "schema_invalid"

#: Fixed, backend-owned labels for ``facts_used``. The order follows the
#: strict facts model so the response is deterministic.
_INSIGHT_FACT_LABELS = {
    "customer_type": "Customer type",
    "lifecycle_status": "Lifecycle status",
    "flags": "Customer flags",
    "risk_level": "Risk level",
    "risk_reason_codes": "At-risk reasons",
    "rfm": "RFM scores",
    "net_orders": "Net orders",
    "sales_order_count": "Sales order count",
    "days_since_last_order": "Days since last order",
    "avg_days_between_orders": "Average days between orders",
    "primary_currency": "Primary currency",
    "gross_sales": "Gross sales",
    "refunded_amount": "Refunded amount",
    "net_revenue": "Net revenue",
    "refund_rate": "Refund rate",
    "cancelled_order_count": "Cancelled orders",
    "fully_refunded_order_count": "Fully refunded orders",
    "partially_refunded_order_count": "Partially refunded orders",
    "data_warnings": "Data warnings",
}


class InsightNotFoundError(LookupError):
    """The requested customer id does not exist."""


def _require_aware_as_of(as_of: object) -> None:
    """Reject naive or missing ``as_of`` before any decision or query."""

    if not isinstance(as_of, datetime):
        raise TypeError("as_of must be a datetime")
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError(
            "as_of must be a timezone-aware datetime (UTC recommended)"
        )


def _decimal_text(value: Decimal) -> str:
    """Canonical, human-readable Decimal text without exponent notation."""

    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _value_text(value: object) -> str | None:
    """Render one non-null fact value for ``facts_used``."""

    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (tuple, list, set, frozenset)):
        items = [item for item in value if item not in (None, "")]
        if not items:
            return None
        return ", ".join(str(item) for item in items)
    if isinstance(value, dict):
        recency = value.get("recency")
        frequency = value.get("frequency")
        monetary = value.get("monetary")
        if None in (recency, frequency, monetary):
            return None
        return f"R{recency}F{frequency}M{monetary}"
    return str(value)


def _facts_used(facts: InsightFacts) -> tuple[InsightFactUsedOut, ...]:
    """Build the backend-owned ``facts_used`` list from the exact payload."""

    dumped = facts.model_dump()
    items: list[InsightFactUsedOut] = []
    for key in InsightFacts.model_fields:
        value = _value_text(dumped.get(key))
        if value is None:
            continue
        items.append(
            InsightFactUsedOut(
                key=key,
                label=_INSIGHT_FACT_LABELS[key],
                value=value,
            )
        )
    return tuple(items)


@dataclass(frozen=True, slots=True)
class _GeneratedInsight:
    """One successfully validated narrative before eligibility mapping."""

    output: InsightOutput
    source: str
    model_name: str


@dataclass(frozen=True, slots=True)
class _CachedInsight:
    """Bounded cache payload: narrative plus generation metadata only."""

    as_of: datetime
    source: str
    model_name: str
    output: InsightOutput
    facts_used: tuple[InsightFactUsedOut, ...]


@dataclass(frozen=True, slots=True)
class _CacheEntry:
    stored_at: float
    payload: _CachedInsight


class InsightCache:
    """Bounded, process-local, thread-safe cache with a monotonic TTL.

    The cache is deliberately in memory only: it is never written to disk or
    logs, is cleared on restart, and is not shared across worker processes.
    Only successful 200 payloads are stored; failures and 404s are never
    cached. Entries are keyed by customer id because the prompt version and
    model settings are process configuration.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = INSIGHT_CACHE_TTL_SECONDS,
        max_entries: int = INSIGHT_CACHE_MAX_ENTRIES,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_entries < 0:
            raise ValueError("max_entries must not be negative")
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock or time.monotonic
        self._entries: dict[UUID, _CacheEntry] = {}
        self._lock = threading.Lock()

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    @property
    def max_entries(self) -> int:
        return self._max_entries

    def get(self, customer_id: UUID) -> _CachedInsight | None:
        """Return a live entry, dropping it when the TTL has expired."""

        with self._lock:
            entry = self._entries.get(customer_id)
            if entry is None:
                return None
            if self._clock() - entry.stored_at >= self._ttl_seconds:
                self._entries.pop(customer_id, None)
                return None
            return entry.payload

    def set(self, customer_id: UUID, payload: _CachedInsight) -> None:
        """Store one successful payload, purging expired and oldest entries."""

        if self._max_entries == 0:
            return
        now = self._clock()
        with self._lock:
            self._purge_expired(now)
            self._entries.pop(customer_id, None)
            while len(self._entries) >= self._max_entries:
                oldest_id = min(
                    self._entries,
                    key=lambda key: self._entries[key].stored_at,
                )
                self._entries.pop(oldest_id, None)
            self._entries[customer_id] = _CacheEntry(
                stored_at=now,
                payload=payload,
            )

    def clear(self) -> None:
        """Drop every entry (used by tests and process shutdown)."""

        with self._lock:
            self._entries.clear()

    def _purge_expired(self, now: float) -> None:
        expired = [
            customer_id
            for customer_id, entry in self._entries.items()
            if now - entry.stored_at >= self._ttl_seconds
        ]
        for customer_id in expired:
            self._entries.pop(customer_id, None)


_DEFAULT_CACHE = InsightCache()


def get_insight_cache() -> InsightCache:
    """Return the process-local insight cache singleton."""

    return _DEFAULT_CACHE


class InsightService:
    """Orchestrate one customer insight request (M8).

    The service reads the persisted customer, the Phase 1 profile and the
    communication eligibility facts. It never writes, never migrates and
    never calls Gemini on a cache hit.
    """

    def __init__(
        self,
        session: AsyncSession,
        client: GeminiClient,
        *,
        settings: Settings,
        cache: InsightCache | None = None,
    ) -> None:
        self._session = session
        self._client = client
        self._settings = settings
        self._cache = cache if cache is not None else get_insight_cache()

    async def get_insight(
        self,
        customer_id: UUID,
        *,
        as_of: datetime,
        force_refresh: bool = False,
    ) -> CustomerInsightOut:
        """Return a cached or freshly generated insight for one customer."""

        _require_aware_as_of(as_of)

        # Existence is checked before the cache so a deleted customer can
        # never receive a cached narrative.
        customer = await CustomerRepository(self._session).get(customer_id)
        if customer is None:
            raise InsightNotFoundError()

        if not force_refresh:
            cached = self._cache.get(customer_id)
            if cached is not None:
                return await self._from_cache(
                    cached,
                    customer_id=customer_id,
                    customer=customer,
                    as_of=as_of,
                )

        return await self._generate_uncached(
            customer_id,
            customer=customer,
            as_of=as_of,
        )

    # ------------------------------------------------------------------ #
    # Cache hit
    # ------------------------------------------------------------------ #

    async def _from_cache(
        self,
        cached: _CachedInsight,
        *,
        customer_id: UUID,
        customer: object,
        as_of: datetime,
    ) -> CustomerInsightOut:
        """Serve a cached narrative but recompute live action eligibility."""

        segment = await self._load_segment(customer_id, as_of=as_of)
        actions = await self._resolve_actions(
            cached.output.recommended_actions,
            customer=customer,
            segment=segment,
            as_of=as_of,
        )
        # F.7: log outcome classes only; never a customer id or the narrative.
        logger.info("Insight served from the in-process cache.")
        return CustomerInsightOut(
            customer_id=customer_id,
            as_of=cached.as_of,
            source=cached.source,
            model_name=cached.model_name,
            cache_hit=True,
            headline=cached.output.headline,
            summary=cached.output.summary,
            observations=_observation_out(cached.output),
            recommended_actions=actions,
            facts_used=list(cached.facts_used),
            warnings=[],
        )

    # ------------------------------------------------------------------ #
    # Cache miss / forced refresh
    # ------------------------------------------------------------------ #

    async def _generate_uncached(
        self,
        customer_id: UUID,
        *,
        customer: object,
        as_of: datetime,
    ) -> CustomerInsightOut:
        segment = await self._load_segment(customer_id, as_of=as_of)
        facts = build_insight_facts(customer=customer, segment=segment)
        facts_json = serialize_facts(facts)
        facts_used = _facts_used(facts)
        facts_used_keys = tuple(item.key for item in facts_used)

        # Identity values are captured now; the ORM objects expire when the
        # read transaction ends. They are used only for the server-side
        # identity-leak check and are never sent to Gemini.
        first_name = getattr(customer, "first_name", None)
        last_name = getattr(customer, "last_name", None)

        # Plan E.3 step 1: Gemini runs outside any database transaction.
        await self._session.rollback()

        generated = await self._generate(
            facts=facts,
            facts_json=facts_json,
            facts_used_keys=facts_used_keys,
            first_name=first_name,
            last_name=last_name,
        )

        # A fresh read after provider latency keeps the eligibility decision
        # current without a second Gemini call.
        current_customer = await CustomerRepository(self._session).get(
            customer_id
        )
        if current_customer is None:
            raise InsightNotFoundError()
        current_segment = await self._load_segment(customer_id, as_of=as_of)
        actions = await self._resolve_actions(
            generated.output.recommended_actions,
            customer=current_customer,
            segment=current_segment,
            as_of=as_of,
        )

        self._cache.set(
            customer_id,
            _CachedInsight(
                as_of=as_of,
                source=generated.source,
                model_name=generated.model_name,
                output=generated.output,
                facts_used=facts_used,
            ),
        )

        return CustomerInsightOut(
            customer_id=customer_id,
            as_of=as_of,
            source=generated.source,
            model_name=generated.model_name,
            cache_hit=False,
            headline=generated.output.headline,
            summary=generated.output.summary,
            observations=_observation_out(generated.output),
            recommended_actions=actions,
            facts_used=list(facts_used),
            warnings=[],
        )

    async def _load_segment(self, customer_id: UUID, *, as_of: datetime):
        return await AIMetricsService(
            AIMetricsRepository(self._session),
        ).get_customer_profile(
            customer_id,
            as_of=as_of,
            primary_currency=self._settings.ai_primary_currency,
        )

    # ------------------------------------------------------------------ #
    # Generation
    # ------------------------------------------------------------------ #

    async def _generate(
        self,
        *,
        facts: InsightFacts,
        facts_json: str,
        facts_used_keys: tuple[str, ...],
        first_name: object,
        last_name: object,
    ) -> _GeneratedInsight:
        system_instruction = insight_v1.system_instruction()
        contents = insight_v1.build_user_content(facts_json)

        try:
            async with asyncio.timeout(
                INSIGHT_GENERATION_DEADLINE_SECONDS,
            ):
                first = await self._attempt(
                    contents=contents,
                    system_instruction=system_instruction,
                    facts=facts,
                    facts_used_keys=facts_used_keys,
                    first_name=first_name,
                    last_name=last_name,
                )
                if isinstance(first, _GeneratedInsight):
                    return first

                repair_contents = insight_v1.build_repair_user_content(
                    facts_json,
                    error_codes=first,
                )
                repaired = await self._attempt(
                    contents=repair_contents,
                    system_instruction=system_instruction,
                    facts=facts,
                    facts_used_keys=facts_used_keys,
                    first_name=first_name,
                    last_name=last_name,
                )
                if isinstance(repaired, _GeneratedInsight):
                    return repaired

                return self._fallback(
                    facts=facts,
                    facts_used_keys=facts_used_keys,
                    error_codes=first + repaired,
                )
        except (TimeoutError, asyncio.TimeoutError):
            raise AITimeout() from None

    async def _attempt(
        self,
        *,
        contents: str,
        system_instruction: str,
        facts: InsightFacts,
        facts_used_keys: tuple[str, ...],
        first_name: object,
        last_name: object,
    ) -> _GeneratedInsight | tuple[str, ...]:
        try:
            result = await self._client.generate_structured(
                purpose=_INSIGHT_PURPOSE,
                contents=contents,
                response_model=InsightOutput,
                system_instruction=system_instruction,
                prompt_version=PROMPT_VERSION_INSIGHT,
            )
        except AIInvalidResponse:
            return (_SCHEMA_INVALID_CODE,)

        validation = validate_insight_output(
            result.parsed,
            facts=facts,
            facts_used_keys=facts_used_keys,
            first_name=first_name,
            last_name=last_name,
        )
        if validation.valid and validation.output is not None:
            logger.info(
                "Insight generation completed "
                "(source=%s, model=%s).",
                SOURCE_GEMINI,
                result.model_used,
            )
            return _GeneratedInsight(
                output=validation.output,
                source=SOURCE_GEMINI,
                model_name=result.model_used,
            )
        return validation.error_codes

    def _fallback(
        self,
        *,
        facts: InsightFacts,
        facts_used_keys: tuple[str, ...],
        error_codes: tuple[str, ...],
    ) -> _GeneratedInsight:
        codes = tuple(dict.fromkeys(error_codes))
        logger.warning(
            "Insight generation used the deterministic fallback "
            "(error_codes=%s).",
            ",".join(codes),
        )
        try:
            result = build_fallback_insight(
                facts=facts,
                facts_used_keys=facts_used_keys,
            )
        except FallbackTemplateError:
            raise AIInvalidResponse() from None

        return _GeneratedInsight(
            output=result.output,
            source=SOURCE_DETERMINISTIC_FALLBACK,
            model_name=MODEL_NAME_DETERMINISTIC,
        )

    # ------------------------------------------------------------------ #
    # Deterministic action eligibility
    # ------------------------------------------------------------------ #

    async def _resolve_actions(
        self,
        actions: Iterable[object],
        *,
        customer: object,
        segment: object,
        as_of: datetime,
    ) -> list[InsightRecommendedActionOut]:
        """Attach the live M2 decision to every suggested action."""

        eligibility = CommunicationEligibilityService(
            CommunicationsRepository(self._session),
        )
        resolved: list[InsightRecommendedActionOut] = []

        for action in actions:
            action_value = getattr(action, "action")
            rationale = getattr(action, "rationale")
            allowed = True
            reason_code: str | None = None

            if action_value == INSIGHT_ACTION_DRAFT_WIN_BACK:
                decision = await eligibility.evaluate_for_customer(
                    customer=customer,
                    segment=segment,
                    purpose=PURPOSE_WIN_BACK,
                    as_of=as_of,
                    order=None,
                )
                allowed = decision.allowed
                reason_code = decision.reason_code

            resolved.append(
                InsightRecommendedActionOut(
                    action=action_value,
                    rationale=rationale,
                    allowed=allowed,
                    reason_code=reason_code,
                )
            )

        return resolved


def _observation_out(
    output: InsightOutput,
) -> list[InsightObservationOut]:
    return [
        InsightObservationOut(
            text=observation.text,
            supporting_facts=list(observation.supporting_facts),
        )
        for observation in output.observations
    ]
