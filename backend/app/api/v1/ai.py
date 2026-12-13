"""AI Customer Intelligence API routes (Phases 1, 2 and 3).

Deterministic, read-only endpoints over the customer-intelligence engine:

* ``GET /ai/segments/summary``       - cohort counts, thresholds, freshness.
* ``GET /ai/segments/customers``     - filterable, sortable, paginated list.
* ``GET /ai/customers/{id}/profile`` - deterministic single-customer profile.

Phase 2 adds the operational status endpoint:

* ``GET /ai/status``                 - enabled/configured flags, models,
  cached model availability, daily budget and sync freshness.

Phase 3 adds the communication-options endpoint (M3), the draft-creation
endpoint (M6) and the draft-management endpoints (M7):

* ``GET /ai/customers/{id}/communication-options`` - deterministic
  per-purpose email-draft eligibility plus existing open drafts.
* ``POST /ai/communications/drafts`` - create one AI email draft with
  provenance, or return the existing open draft idempotently.
* ``GET /ai/communications`` - paginated email review queue.
* ``GET /ai/communications/{id}`` - one email communication.
* ``PATCH /ai/communications/{id}`` - light-linted human edit.
* ``POST /ai/communications/{id}/transition`` - approve, discard or
  record an external human send. Nothing is ever sent by the application.

Every number in the segment endpoints is produced by the segmentation engine
(:mod:`app.services.ai.segmentation`) through :class:`AIMetricsService`;
this module performs no business calculation of its own: thresholds are
read from :mod:`app.services.ai.constants`, the monetary-cohort
statistics come from the engine's own :func:`build_monetary_cohort`, and
the counts simply aggregate engine outputs. The status endpoint performs
only a cached ``models.get`` availability probe; it never generates content,
and no Gemini generation endpoint is exposed in Phase 2.

The summary's data-freshness warning is derived, not duplicated: when
the latest customer or order sync run is running, partial, failed or
abandoned, the summary carries exactly one
``"data_may_be_incomplete"`` warning (never two when both entities are
affected, and none when no run exists or every latest run succeeded).

Authentication reuses the operator-key dependency of the sync router
(approved decision D1): the whole router is protected by
``require_sync_api_key``, GET endpoints included, so every request fails
closed (503 when the key is not configured, 401 when it is missing or
wrong) before any database access.

Privacy: responses expose no email addresses and no phone numbers. The
approved contract's ``first_name``, ``last_name``, ``country`` and
``email_opt_out`` fields are returned as ``null`` until the repository
supplies the profile columns (see the module docstring of
:mod:`app.schemas.ai_segments`); no values are fabricated. Guest-link
candidates appear only as a count and are never used to merge customers.

``as_of`` is injected as a timezone-aware UTC instant (the calculation
path never reads the system clock); ``Decimal`` money and the shared
pagination envelope follow the project conventions.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.sync import get_sync_settings, require_sync_api_key
from app.core.config import Settings
from app.database.session import get_db
from app.repositories.ai_metrics import AIMetricsRepository
from app.repositories.analytics import AnalyticsRepository
from app.repositories.communications import CommunicationsRepository
from app.repositories.customers import CustomerRepository
from app.repositories.orders import OrderRepository
from app.repositories.sync_logs import SyncLogFilters, SyncLogRepository
from app.schemas.ai_communications import (
    CommunicationDraftCreateRequest,
    CommunicationDraftCreationOut,
    CommunicationDraftOut,
    CommunicationDraftPage,
    CommunicationDraftUpdateRequest,
    CommunicationOpenDraftOut,
    CommunicationOptionOut,
    CommunicationOptionsOut,
    CommunicationPurpose,
    CommunicationStatus,
    CommunicationTransitionRequest,
)
from app.schemas.ai_insights import (
    CustomerInsightOut,
    CustomerInsightRequest,
)
from app.schemas.ai_segments import (
    CustomerProfileMetricsOut,
    CustomerProfileOut,
    CustomerSegmentOut,
    CustomerSegmentPage,
    MonetaryCohortOut,
    RfmScoreOut,
    SegmentCustomerFlag,
    SegmentLifecycleStatus,
    SegmentMetricsOut,
    SegmentRiskLevel,
    SegmentSummaryOut,
    SegmentSummaryWarning,
    SegmentThresholdsOut,
    SyncFreshnessOut,
)
from app.schemas.ai_status import AIStatusOut
from app.schemas.pagination import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    Page,
)
from app.services.ai.constants import (
    CUSTOMER_FLAGS,
    LIFECYCLE_STATUSES,
    RISK_LEVELS,
)
from app.services.ai.communication_eligibility import (
    CommunicationEligibilityService,
)
from app.services.ai.communications import (
    CommunicationDraftService,
    CommunicationManagementService,
    DraftRequestError,
)
from app.services.ai.communication_rules import PURPOSES
from app.services.ai.errors import AIDisabled, AINotConfigured
from app.services.ai.gemini_client import GeminiClient, get_gemini_client
from app.services.ai.insights import (
    InsightNotFoundError,
    InsightService,
)
from app.services.ai.metrics import (
    DEFAULT_SEGMENT_SORT,
    AIMetricsService,
    SegmentFilters,
    SegmentSort,
)
from app.services.ai.segmentation import (
    CustomerSegment,
    CustomerType,
    build_monetary_cohort,
)

router = APIRouter(
    prefix="/ai",
    tags=["AI"],
    dependencies=[Depends(require_sync_api_key)],
)


def _utc_now() -> datetime:
    """Timezone-aware UTC calculation instant (the only clock read)."""
    return datetime.now(timezone.utc)


def _not_found_response(error_code: str, detail: str) -> JSONResponse:
    """Stable Phase 3 404 body: fixed detail plus a machine-readable code."""
    return JSONResponse(
        status_code=404,
        content={"detail": detail, "error_code": error_code},
    )


def _draft_error_response(exc: DraftRequestError) -> JSONResponse:
    """Serialise one safe draft-management rejection."""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": exc.detail,
            "error_code": exc.error_code,
        },
    )


# --------------------------------------------------------------------------- #
# Engine output -> response model mapping (no business logic)
# --------------------------------------------------------------------------- #


def _rfm_score_out(segment: CustomerSegment) -> RfmScoreOut:
    return RfmScoreOut(
        r=segment.rfm.recency,
        f=segment.rfm.frequency,
        m=segment.rfm.monetary,
        score=segment.rfm.score,
        total=segment.rfm.total,
        m_low_confidence=segment.rfm.m_low_confidence,
    )


def _segment_to_item(segment: CustomerSegment) -> CustomerSegmentOut:
    """Map one engine segment to the list item response model.

    ``first_name``, ``last_name``, ``country`` and ``email_opt_out`` stay
    ``null``: the repository does not select the profile columns yet, and
    no values are invented (contract kept, not weakened).
    """
    return CustomerSegmentOut(
        customer_id=segment.customer_id,
        customer_type=segment.customer_type,
        first_name=None,
        last_name=None,
        country=None,
        email_opt_out=None,
        lifecycle_status=segment.lifecycle_status,
        flags=list(segment.flags),
        at_risk_reasons=list(segment.at_risk_reasons),
        risk_level=segment.risk_level,
        rfm=_rfm_score_out(segment),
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


def _segment_to_profile(segment: CustomerSegment) -> CustomerProfileOut:
    """Map one engine segment to the single-customer profile response."""
    return CustomerProfileOut(
        customer_id=segment.customer_id,
        customer_type=segment.customer_type,
        first_name=None,
        last_name=None,
        country=None,
        email_opt_out=None,
        lifecycle_status=segment.lifecycle_status,
        flags=list(segment.flags),
        at_risk_reasons=list(segment.at_risk_reasons),
        risk_level=segment.risk_level,
        rfm=_rfm_score_out(segment),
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


# --------------------------------------------------------------------------- #
# Summary helpers (aggregation of engine outputs only)
# --------------------------------------------------------------------------- #


def _count_by_lifecycle(
    segments: list[CustomerSegment],
) -> dict[SegmentLifecycleStatus, int]:
    """Count segments per lifecycle status; every status key is present."""
    counts: dict[SegmentLifecycleStatus, int] = {
        status: 0 for status in LIFECYCLE_STATUSES
    }
    for segment in segments:
        counts[segment.lifecycle_status] += 1
    return counts


def _count_by_flag(
    segments: list[CustomerSegment],
) -> dict[SegmentCustomerFlag, int]:
    """Count segments per flag; a customer can carry several flags."""
    counts: dict[SegmentCustomerFlag, int] = {flag: 0 for flag in CUSTOMER_FLAGS}
    for segment in segments:
        for flag in segment.flags:
            counts[flag] += 1
    return counts


def _count_by_risk_level(
    segments: list[CustomerSegment],
) -> dict[SegmentRiskLevel, int]:
    """Count segments per risk level; non-at-risk customers add nothing."""
    counts: dict[SegmentRiskLevel, int] = {level: 0 for level in RISK_LEVELS}
    for segment in segments:
        if segment.risk_level is not None:
            counts[segment.risk_level] += 1
    return counts


def _cohort_statistics(
    segments: list[CustomerSegment],
) -> MonetaryCohortOut:
    """Statistics of the monetary cohort the engine scored against.

    The cohort is rebuilt with the engine's own
    :func:`build_monetary_cohort` from the segments' primary-currency net
    revenues - the same filter (positive values only) the engine applies
    internally, so the statistics describe exactly the cohort behind the
    M scores. No threshold or scoring rule is reimplemented here.
    """
    cohort = build_monetary_cohort(
        segment.net_revenue for segment in segments
    )
    currency = next(
        (
            segment.primary_currency
            for segment in segments
            if segment.primary_currency is not None
        ),
        None,
    )
    return MonetaryCohortOut(
        currency=currency,
        size=cohort.size,
        method=cohort.method,
        median=cohort.median,
    )


async def _latest_sync_freshness(
    repository: SyncLogRepository,
    entity_type: str,
) -> SyncFreshnessOut:
    """Latest run of one entity type, regardless of its status.

    The repository lists runs newest first, so the first row of the first
    page is the latest run; its recorded status is reported verbatim (a
    running, partial, failed or abandoned run is never presented as a
    success). No records at all yields an all-null freshness object.
    """
    runs, _total_records = await repository.list(
        page=1,
        page_size=1,
        filters=SyncLogFilters(entity_type=entity_type),
    )
    latest = runs[0] if runs else None
    if latest is None:
        return SyncFreshnessOut(
            status=None,
            started_at=None,
            finished_at=None,
        )
    return SyncFreshnessOut(
        status=latest.status,
        started_at=latest.started_at,
        finished_at=latest.finished_at,
    )


#: Latest-run statuses that leave the synchronized data suspect: the run
#: is still in flight or did not finish cleanly. A ``succeeded`` latest
#: run is the only status that certifies a complete dataset.
_PROBLEMATIC_SYNC_STATUSES: frozenset[str] = frozenset(
    {"running", "partial", "failed", "abandoned"}
)


def _freshness_warnings(
    *latest_runs: SyncFreshnessOut,
) -> list[SegmentSummaryWarning]:
    """Data-freshness warnings derived from the latest sync statuses.

    Returns exactly ``["data_may_be_incomplete"]`` when any latest run -
    customer or order - has a problematic status, and only once even
    when both entities are affected. Entities without any recorded run
    contribute nothing: the absence of records is already reported
    honestly through the null freshness fields, and is not a warning
    about a bad run.
    """
    for run in latest_runs:
        if (
            run.status is not None
            and run.status in _PROBLEMATIC_SYNC_STATUSES
        ):
            return ["data_may_be_incomplete"]
    return []


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #


@router.get(
    "/status",
    response_model=AIStatusOut,
    summary="Get AI service status",
    description=(
        "Return the operational status of the Gemini integration: whether "
        "AI is enabled and configured, the configured model names, the "
        "cached model-availability probe (600-second cache), the "
        "process-local daily call budget and the latest customer and order "
        "synchronization runs. The Gemini API key and all customer data are "
        "never included. AI must be enabled and configured, otherwise the "
        "endpoint fails closed with 503. The whole AI router is protected "
        "by the X-Sync-API-Key operator key."
    ),
    responses={
        503: {
            "description": (
                "AI is disabled, the Gemini API key is not configured, or "
                "the provider rejected the configured credentials."
            ),
        },
    },
)
async def get_ai_status(
    session: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_sync_settings),
    client: GeminiClient = Depends(get_gemini_client),
) -> AIStatusOut:
    """Return safe, key-free operational status for the AI layer."""

    if not settings.ai_enabled:
        raise AIDisabled()
    if (
        settings.gemini_api_key is None
        or not settings.gemini_api_key.get_secret_value().strip()
    ):
        raise AINotConfigured()

    availability = await client.check_availability()

    sync_log_repository = SyncLogRepository(session)
    customer_sync = await _latest_sync_freshness(
        sync_log_repository,
        "customers",
    )
    order_sync = await _latest_sync_freshness(sync_log_repository, "orders")

    return AIStatusOut(
        enabled=True,
        configured=True,
        model=settings.gemini_model,
        fallback_model=settings.gemini_fallback_model,
        available=availability.available,
        availability_checked_at=availability.checked_at,
        calls_used_today=client.calls_used_today,
        daily_call_budget=settings.ai_daily_call_budget,
        budget_remaining=client.budget_remaining,
        customer_sync=customer_sync,
        order_sync=order_sync,
        warnings=_freshness_warnings(customer_sync, order_sync),
    )


@router.get(
    "/segments/customers",
    response_model=CustomerSegmentPage,
    summary="List customer segments",
    description=(
        "Return one page of deterministic customer segments computed by "
        "the Phase 1 engine. Filters are exact matches; ``flag`` matches "
        "when the customer carries that flag. Sorting is deterministic "
        "and always tie-breaks by customer id. Pages beyond the last one "
        "return an empty item list. Responses contain no email addresses "
        "or phone numbers."
    ),
)
async def list_customer_segments(
    session: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_sync_settings),
    lifecycle_status: Annotated[
        SegmentLifecycleStatus | None,
        Query(
            description="Filter by exact lifecycle status of the customer.",
        ),
    ] = None,
    flag: Annotated[
        SegmentCustomerFlag | None,
        Query(
            description="Filter by customer flag (matches carried flags).",
        ),
    ] = None,
    risk_level: Annotated[
        SegmentRiskLevel | None,
        Query(description="Filter by exact at-risk level."),
    ] = None,
    customer_type: Annotated[
        CustomerType | None,
        Query(description="Filter by exact customer type (registered or guest)."),
    ] = None,
    sort: Annotated[
        SegmentSort,
        Query(
            description=(
                "Deterministic ordering: highest primary-currency net "
                "revenue, highest RFM total, or fewest days since the last "
                "order first; ties break by customer id."
            ),
        ),
    ] = DEFAULT_SEGMENT_SORT,
    page: Annotated[
        int,
        Query(ge=1, description="Requested 1-based page number."),
    ] = DEFAULT_PAGE,
    page_size: Annotated[
        int,
        Query(
            ge=1,
            le=MAX_PAGE_SIZE,
            description="Requested page size, between 1 and 100.",
        ),
    ] = DEFAULT_PAGE_SIZE,
) -> CustomerSegmentPage:
    """Return one page of customer segments."""
    service = AIMetricsService(AIMetricsRepository(session))
    segments, total_records = await service.list_segments(
        as_of=_utc_now(),
        primary_currency=settings.ai_primary_currency,
        page=page,
        page_size=page_size,
        filters=SegmentFilters(
            lifecycle_status=lifecycle_status,
            flag=flag,
            risk_level=risk_level,
            customer_type=customer_type,
        ),
        sort=sort,
    )
    return Page.create(
        items=[_segment_to_item(segment) for segment in segments],
        page=page,
        page_size=page_size,
        total_records=total_records,
    )


@router.get(
    "/customers/{customer_id}/profile",
    response_model=CustomerProfileOut,
    summary="Get customer intelligence profile",
    description=(
        "Return the deterministic intelligence profile of one customer: "
        "lifecycle status, flags, rule-based at-risk reasons, RFM scores "
        "and the verified figures behind them. The customer is resolved "
        "by its internal identifier; unknown identifiers return 404. "
        "Responses contain no email addresses or phone numbers."
    ),
)
async def get_customer_ai_profile(
    customer_id: UUID,
    session: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_sync_settings),
) -> CustomerProfileOut:
    """Return the intelligence profile of one customer."""
    if await CustomerRepository(session).get(customer_id) is None:
        raise HTTPException(
            status_code=404,
            detail=f"Customer {customer_id} not found",
        )
    service = AIMetricsService(AIMetricsRepository(session))
    segment = await service.get_customer_profile(
        customer_id,
        as_of=_utc_now(),
        primary_currency=settings.ai_primary_currency,
    )
    return _segment_to_profile(segment)


@router.post(
    "/customers/{customer_id}/insight",
    response_model=CustomerInsightOut,
    summary="Get an AI customer insight",
    description=(
        "Return an on-demand, non-persisted summary of one customer plus "
        "suggested next steps. The customer is resolved by its internal "
        "identifier; unknown identifiers return 404 ``customer_not_found``. "
        "Gemini receives only approved PII-free facts. Content failures get "
        "exactly one repair attempt and then the deterministic fallback; "
        "provider/config, budget, rate-limit and timeout failures keep their "
        "existing mapped errors. Every ``draft_win_back`` suggestion is "
        "decided by the deterministic eligibility rules, not by Gemini, and "
        "is recomputed on every cache hit. Successful responses are cached "
        "briefly in process memory; nothing is written to the database. The "
        "whole AI router is protected by the X-Sync-API-Key operator key."
    ),
    responses={
        404: {
            "description": "The customer does not exist.",
        },
    },
)
async def get_customer_insight(
    customer_id: UUID,
    payload: CustomerInsightRequest | None = None,
    session: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_sync_settings),
    client: GeminiClient = Depends(get_gemini_client),
) -> CustomerInsightOut | JSONResponse:
    """Return one on-demand customer insight (D.2)."""

    as_of = _utc_now()
    service = InsightService(session, client, settings=settings)
    try:
        return await service.get_insight(
            customer_id,
            as_of=as_of,
            force_refresh=bool(payload.force_refresh) if payload else False,
        )
    except InsightNotFoundError:
        return _not_found_response(
            "customer_not_found",
            "The customer was not found.",
        )


@router.get(
    "/customers/{customer_id}/communication-options",
    response_model=CommunicationOptionsOut,
    summary="Get customer communication options",
    description=(
        "Return the deterministic email-draft eligibility of one customer "
        "for every approved purpose, together with the open email drafts "
        "that already exist. Order-related purposes are evaluated against "
        "the optional ``order_id`` query parameter; without it they are "
        "reported as ``order_required``. An unknown customer returns 404 "
        "``customer_not_found``; a missing order or an order owned by "
        "another customer returns 404 ``order_not_found``. No Gemini call "
        "and no database write occurs. The whole AI router is protected by "
        "the X-Sync-API-Key operator key."
    ),
    responses={
        404: {
            "description": (
                "The customer does not exist, or the supplied order is "
                "missing or belongs to another customer."
            ),
        },
    },
)
async def get_customer_communication_options(
    customer_id: UUID,
    order_id: Annotated[
        UUID | None,
        Query(
            description=(
                "Optional order identifier; order-related purposes are "
                "evaluated against this order."
            ),
        ),
    ] = None,
    session: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_sync_settings),
) -> CommunicationOptionsOut | JSONResponse:
    """Return the deterministic communication options of one customer."""
    # Read the clock exactly once: the same instant drives the Phase 1
    # segment and the D15 cooldown boundary.
    as_of = _utc_now()

    customer = await CustomerRepository(session).get(customer_id)
    if customer is None:
        return _not_found_response(
            "customer_not_found",
            f"Customer {customer_id} not found",
        )

    order = None
    if order_id is not None:
        order = await OrderRepository(session).get(order_id)
        if order is None or order.customer_id != customer_id:
            return _not_found_response(
                "order_not_found",
                f"Order {order_id} not found",
            )

    # Phase 1 owns lifecycle, flags and at-risk rules; this route only
    # adapts its segment for the M2 eligibility service.
    segment = await AIMetricsService(
        AIMetricsRepository(session),
    ).get_customer_profile(
        customer_id,
        as_of=as_of,
        primary_currency=settings.ai_primary_currency,
    )

    # One repository instance serves both the per-purpose idempotent draft
    # lookup and the open-draft listing; the service owns every rule.
    communications = CommunicationsRepository(session)
    eligibility = CommunicationEligibilityService(communications)

    purposes: list[CommunicationOptionOut] = []
    for purpose in PURPOSES:
        result = await eligibility.evaluate_for_customer(
            customer=customer,
            segment=segment,
            purpose=purpose,
            as_of=as_of,
            order=order,
        )
        purposes.append(
            CommunicationOptionOut(
                purpose=result.purpose,
                category=result.category,
                allowed=result.allowed,
                reason_code=result.reason_code,
            )
        )

    open_drafts = await communications.list_open_drafts(
        customer_id=customer_id,
    )

    return CommunicationOptionsOut(
        customer_id=customer.id,
        customer_type=customer.customer_type,
        email_opt_out=bool(customer.email_opt_out),
        as_of=as_of,
        purposes=purposes,
        open_drafts=[
            CommunicationOpenDraftOut(
                id=draft.id,
                purpose=draft.purpose,
                status=draft.status,
            )
            for draft in open_drafts
        ],
        warnings=[],
    )


@router.post(
    "/communications/drafts",
    response_model=CommunicationDraftCreationOut,
    status_code=201,
    summary="Create an AI email draft",
    description=(
        "Create one AI email draft for an approved purpose. The deterministic "
        "eligibility rules run before any Gemini call: global email opt-out "
        "(D14), guest restriction, win-back lifecycle, order ownership and "
        "draftable status, the existing open draft and the seven-day win-back "
        "cooldown (D15). An existing open draft for the same customer, "
        "purpose and order is returned with 200 and ``existing: true`` "
        "without a Gemini call. New drafts return 201. Gemini is called "
        "outside any transaction; content failures get exactly one repair "
        "attempt and then the deterministic template. Provider/config, "
        "budget, rate-limit and timeout failures are surfaced through the "
        "shared AI error mapping instead of silently producing a template. "
        "The draft is saved with its ``ai_insights`` provenance row in one "
        "transaction after the full eligibility decision is re-run under a "
        "transaction-scoped advisory lock. The whole AI router is protected "
        "by the X-Sync-API-Key operator key."
    ),
    responses={
        200: {
            "description": (
                "An open draft already exists for the same request and is "
                "returned idempotently."
            ),
        },
        404: {
            "description": "The customer or order was not found.",
        },
        409: {
            "description": (
                "Opt-out, guest restriction, lifecycle ineligibility or the "
                "win-back cooldown blocks the request."
            ),
        },
        422: {
            "description": (
                "Invalid purpose context (missing or forbidden order/issue "
                "type), or an order that is not draftable."
            ),
        },
    },
)
async def create_communication_draft(
    payload: CommunicationDraftCreateRequest,
    response: Response,
    session: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_sync_settings),
    client: GeminiClient = Depends(get_gemini_client),
) -> CommunicationDraftCreationOut | JSONResponse:
    """Create one AI email draft (D.3)."""

    as_of = _utc_now()
    service = CommunicationDraftService(session, client, settings=settings)
    try:
        result = await service.create_draft(payload, as_of=as_of)
    except DraftRequestError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.detail,
                "error_code": exc.error_code,
            },
        )

    response.status_code = 200 if result.existing else 201
    return result


@router.get(
    "/communications",
    response_model=CommunicationDraftPage,
    summary="List email communications",
    description=(
        "Return the Phase 3 review queue: email communications newest "
        "first, filtered by exact status, customer or purpose. The shared "
        "pagination envelope is used and only email rows are exposed. The "
        "whole AI router is protected by the X-Sync-API-Key operator key."
    ),
    responses={
        422: {
            "description": "Invalid status, purpose or pagination value.",
        },
    },
)
async def list_communications(
    status: Annotated[
        CommunicationStatus | None,
        Query(description="Filter by exact communication status."),
    ] = None,
    customer_id: Annotated[
        UUID | None,
        Query(description="Filter by internal customer identifier."),
    ] = None,
    purpose: Annotated[
        CommunicationPurpose | None,
        Query(description="Filter by approved draft purpose."),
    ] = None,
    page: Annotated[
        int,
        Query(ge=1, description="Requested 1-based page number."),
    ] = DEFAULT_PAGE,
    page_size: Annotated[
        int,
        Query(
            ge=1,
            le=MAX_PAGE_SIZE,
            description="Number of items per page, between 1 and 100.",
        ),
    ] = DEFAULT_PAGE_SIZE,
    session: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_sync_settings),
) -> CommunicationDraftPage:
    """Return one page of the email review queue (D.4)."""

    service = CommunicationManagementService(session, settings=settings)
    items, total_records = await service.list_drafts(
        status=status,
        customer_id=customer_id,
        purpose=purpose,
        page=page,
        page_size=page_size,
    )
    return Page.create(
        items=items,
        page=page,
        page_size=page_size,
        total_records=total_records,
    )


@router.get(
    "/communications/{communication_id}",
    response_model=CommunicationDraftOut,
    summary="Get one email communication",
    description=(
        "Return one email communication draft object by internal identifier. "
        "Non-email rows and unknown identifiers are reported as a stable "
        "404. The whole AI router is protected by the X-Sync-API-Key "
        "operator key."
    ),
    responses={
        404: {
            "description": "The email communication was not found.",
        },
    },
)
async def get_communication(
    communication_id: UUID,
    session: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_sync_settings),
) -> CommunicationDraftOut | JSONResponse:
    """Return one email communication (D.5)."""

    service = CommunicationManagementService(session, settings=settings)
    try:
        return await service.get_draft(communication_id)
    except DraftRequestError as exc:
        return _draft_error_response(exc)


@router.patch(
    "/communications/{communication_id}",
    response_model=CommunicationDraftOut,
    summary="Edit an email communication",
    description=(
        "Light-lint and apply a human edit to the subject and/or body. Only "
        "draft and approved rows are editable; editing an approved row "
        "returns it to draft and clears reviewed_by/reviewed_at. No AI "
        "generation validation pipeline runs. Editing remains available "
        "after opt-out. The whole AI router is protected by the "
        "X-Sync-API-Key operator key."
    ),
    responses={
        404: {"description": "The email communication was not found."},
        409: {
            "description": (
                "The communication is sent, discarded or failed and cannot "
                "be edited."
            ),
        },
        422: {
            "description": (
                "No field was supplied, an extra field was sent, or the "
                "edited content failed light validation."
            ),
        },
    },
)
async def edit_communication(
    communication_id: UUID,
    payload: CommunicationDraftUpdateRequest,
    session: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_sync_settings),
) -> CommunicationDraftOut | JSONResponse:
    """Apply a human edit (D.6)."""

    service = CommunicationManagementService(session, settings=settings)
    try:
        return await service.edit_draft(
            communication_id,
            payload,
            as_of=_utc_now(),
        )
    except DraftRequestError as exc:
        return _draft_error_response(exc)


@router.post(
    "/communications/{communication_id}/transition",
    response_model=CommunicationDraftOut,
    summary="Transition an email communication",
    description=(
        "Apply one review transition: approve (draft to approved), discard "
        "(draft or approved to discarded) or mark_sent (approved to sent). "
        "The row is locked with SELECT ... FOR UPDATE. Approval requires "
        "AI_REVIEWER_ID and re-reads the customer's opt-out flag; approval "
        "and mark-sent also re-check the guest purpose restriction. "
        "Mark-sent only records that a human sent the message externally: "
        "the application sends nothing. Repeated transitions return 409 "
        "invalid_transition. The whole AI router is protected by the "
        "X-Sync-API-Key operator key."
    ),
    responses={
        404: {"description": "The email communication was not found."},
        409: {
            "description": (
                "Invalid transition, or the customer has opted out or a "
                "guest is linked to a retention purpose."
            ),
        },
        422: {
            "description": "The stored draft failed light validation.",
        },
        503: {
            "description": (
                "Approval was requested without a configured AI_REVIEWER_ID."
            ),
        },
    },
)
async def transition_communication(
    communication_id: UUID,
    payload: CommunicationTransitionRequest,
    session: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_sync_settings),
) -> CommunicationDraftOut | JSONResponse:
    """Apply one state transition (D.7)."""

    service = CommunicationManagementService(session, settings=settings)
    try:
        return await service.transition(
            communication_id,
            payload,
            as_of=_utc_now(),
        )
    except DraftRequestError as exc:
        return _draft_error_response(exc)


@router.get(
    "/segments/summary",
    response_model=SegmentSummaryOut,
    summary="Summarize customer segments",
    description=(
        "Return the deterministic summary of the customer segmentation: "
        "counts per lifecycle status, flag and risk level, the thresholds "
        "from the AI constants module, the monetary-cohort statistics, "
        "the guest-link candidate count (a data-quality hint, never used "
        "to merge customers), and the latest customer and order "
        "synchronization runs regardless of status. Sources without "
        "records are reported as null, never invented. A single "
        "'data_may_be_incomplete' warning appears when either latest "
        "run is running, partial, failed or abandoned."
    ),
)
async def get_segment_summary(
    session: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_sync_settings),
) -> SegmentSummaryOut:
    """Return the segment summary of the whole customer cohort."""
    as_of = _utc_now()
    service = AIMetricsService(AIMetricsRepository(session))

    segments = await service.segment_cohort(
        as_of=as_of,
        primary_currency=settings.ai_primary_currency,
    )

    _candidates, guest_link_candidate_count = (
        await AnalyticsRepository(session).list_guest_link_candidates(
            page=1,
            page_size=1,
        )
    )
    sync_log_repository = SyncLogRepository(session)
    customer_sync = await _latest_sync_freshness(
        sync_log_repository, "customers"
    )
    order_sync = await _latest_sync_freshness(sync_log_repository, "orders")

    return SegmentSummaryOut(
        as_of=as_of,
        lifecycle_counts=_count_by_lifecycle(segments),
        flag_counts=_count_by_flag(segments),
        risk_level_counts=_count_by_risk_level(segments),
        thresholds=SegmentThresholdsOut.from_constants(),
        monetary_cohort=_cohort_statistics(segments),
        guest_link_candidate_count=int(guest_link_candidate_count),
        customer_sync=customer_sync,
        order_sync=order_sync,
        warnings=_freshness_warnings(customer_sync, order_sync),
    )
