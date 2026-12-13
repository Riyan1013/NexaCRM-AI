"""AI email draft generation and management services (AI Phase 3, M6-M7).

``CommunicationDraftService`` generates one draft (M6).
``CommunicationManagementService`` implements the M7 review-queue reads, human
edits and the approve/discard/mark-sent state machine; it never calls Gemini
and never sends a message.

Generation flow (plan D.3/E.3/F.6/G.4/G.5):

1. Validate the request shape and load the trusted customer, order and
   Phase 1 segment.
2. Run the M2 eligibility service. Opt-out, guest, lifecycle, order, open
   draft and cooldown checks all happen *before* any Gemini call.
3. Build the M4 redacted facts and serialize them.
4. End the read transaction and call Gemini outside any transaction.
5. Validate the output with M5. On a content failure, make exactly one
   repair call with stable error codes only. If that also fails, use the M5
   deterministic template.
6. Open a new transaction, take the transaction-scoped advisory lock keyed
   on ``(customer, purpose, order)``, re-read the current opt-out flag,
   return an open draft idempotently if one appeared, then re-run the full
   eligibility decision against freshly read customer, Phase 1 segment and
   order data (so lifecycle, guest, order and cooldown changes are caught
   too), and only then insert.
7. Insert the provenance insight and the draft together and commit once.

Gemini *transport/config* failures (disabled, not configured, budget, rate
limit, timeout) are surfaced through the Phase 2 error mapping; they never
silently become a template draft. The service never logs prompts, facts,
generated text, names, order numbers or customer ids.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.database.models import Communication
from app.prompts import draft_v1
from app.repositories.ai_metrics import AIMetricsRepository
from app.repositories.communications import CommunicationsRepository
from app.repositories.customers import CustomerRepository
from app.repositories.orders import OrderRepository
from app.schemas.ai_communications import (
    CommunicationDraftAction,
    CommunicationDraftCreateRequest,
    CommunicationDraftCreationOut,
    CommunicationDraftOut,
    CommunicationDraftUpdateRequest,
    CommunicationSource,
    CommunicationTransitionRequest,
)
from app.services.ai.communication_eligibility import (
    CommunicationEligibilityService,
)
from app.services.ai.communication_rules import (
    COMMUNICATION_STATUS_APPROVED,
    COMMUNICATION_STATUS_DRAFT,
    DRAFTABLE_ORDER_STATUSES,
    EDITABLE_COMMUNICATION_STATUSES,
    ERROR_COMMUNICATION_NOT_EDITABLE,
    ERROR_COMMUNICATION_NOT_FOUND,
    ERROR_DRAFT_FAILED_VALIDATION,
    ERROR_INVALID_TRANSITION,
    GUEST_ALLOWED_PURPOSES,
    ISSUE_TYPE_REQUIRED_PURPOSES,
    MODEL_NAME_DETERMINISTIC,
    ORDER_REQUIRED_PURPOSES,
    PROMPT_VERSION_DRAFT,
    PURPOSE_ORDER_FOLLOW_UP,
    PURPOSE_ORDER_ISSUE_SUPPORT,
    PURPOSE_WIN_BACK,
    PURPOSES_FORBIDDING_ORDER_CONTEXT,
    REASON_COOLDOWN_ACTIVE,
    REASON_CUSTOMER_OPTED_OUT,
    REASON_GUEST_PURPOSE_NOT_ALLOWED,
    REASON_NO_PURCHASE_HISTORY,
    REASON_NOT_INACTIVE_OR_AT_RISK,
    REASON_OPEN_DRAFT_EXISTS,
    REASON_ORDER_NOT_DRAFTABLE,
    REASON_ORDER_NOT_FOUND,
    REASON_ORDER_REQUIRED,
    SOURCE_DETERMINISTIC_FALLBACK,
    SOURCE_GEMINI,
    TRANSITION_ACTION_APPROVE,
    TRANSITION_ACTION_DISCARD,
    TRANSITION_ACTION_MARK_SENT,
    TRANSITION_FROM_STATUSES,
)
from app.services.ai.errors import (
    AIError,
    AIInvalidResponse,
    AIReviewerNotConfigured,
    AITimeout,
)
from app.services.ai.gemini_client import GeminiClient
from app.services.ai.metrics import AIMetricsService
from app.services.ai.redaction import (
    FactsError,
    FactsPayload,
    build_facts,
    build_win_back_facts,
    serialize_facts,
)
from app.services.ai.templates import (
    FallbackTemplateError,
    build_fallback_draft,
)
from app.services.ai.validation import (
    DraftOutput,
    DraftValidationResult,
    lint_human_draft,
    validate_draft_output,
)

logger = logging.getLogger(__name__)

__all__ = [
    "CommunicationDraftService",
    "CommunicationManagementService",
    "DRAFT_GENERATION_DEADLINE_SECONDS",
    "DraftRequestError",
    "GeneratedDraft",
]

#: Outer content-generation deadline (instruction + facts + one repair).
DRAFT_GENERATION_DEADLINE_SECONDS = 45.0

#: Stable code used when the provider's JSON/schema parse fails before the
#: M5 pipeline can produce a :class:`ValidationErrorCode`.
_SCHEMA_INVALID_CODE = "schema_invalid"

_ELIGIBILITY_ERRORS: dict[str, tuple[int, str, str]] = {
    REASON_CUSTOMER_OPTED_OUT: (
        409,
        REASON_CUSTOMER_OPTED_OUT,
        "The customer has opted out of email communication.",
    ),
    REASON_GUEST_PURPOSE_NOT_ALLOWED: (
        409,
        REASON_GUEST_PURPOSE_NOT_ALLOWED,
        "Guest customers can receive order-related drafts only.",
    ),
    REASON_NOT_INACTIVE_OR_AT_RISK: (
        409,
        REASON_NOT_INACTIVE_OR_AT_RISK,
        "The customer is not inactive or at risk.",
    ),
    REASON_NO_PURCHASE_HISTORY: (
        409,
        REASON_NOT_INACTIVE_OR_AT_RISK,
        "The customer is not inactive or at risk.",
    ),
    REASON_ORDER_REQUIRED: (
        422,
        REASON_ORDER_REQUIRED,
        "An order identifier is required for this purpose.",
    ),
    REASON_ORDER_NOT_FOUND: (
        404,
        REASON_ORDER_NOT_FOUND,
        "The order was not found for this customer.",
    ),
    REASON_ORDER_NOT_DRAFTABLE: (
        422,
        REASON_ORDER_NOT_DRAFTABLE,
        "The order status does not allow an email draft.",
    ),
    REASON_COOLDOWN_ACTIVE: (
        409,
        REASON_COOLDOWN_ACTIVE,
        "A win-back draft was created within the last seven days.",
    ),
    REASON_OPEN_DRAFT_EXISTS: (
        409,
        REASON_OPEN_DRAFT_EXISTS,
        "An open draft already exists for this request.",
    ),
}


class DraftRequestError(Exception):
    """One safe, stable draft-creation rejection.

    ``detail`` is fixed application text. Provider text, generated content,
    facts, identity values and exception text are never accepted here.
    """

    def __init__(self, status_code: int, error_code: str, detail: str) -> None:
        self.status_code = status_code
        self.error_code = error_code
        self.detail = detail
        super().__init__(detail)


def _communication_not_found() -> DraftRequestError:
    return DraftRequestError(
        404,
        ERROR_COMMUNICATION_NOT_FOUND,
        "The communication was not found.",
    )


def _communication_not_editable() -> DraftRequestError:
    return DraftRequestError(
        409,
        ERROR_COMMUNICATION_NOT_EDITABLE,
        "The communication cannot be edited in its current status.",
    )


def _invalid_transition() -> DraftRequestError:
    return DraftRequestError(
        409,
        ERROR_INVALID_TRANSITION,
        "The requested transition is not allowed from the current status.",
    )


def _draft_failed_validation() -> DraftRequestError:
    return DraftRequestError(
        422,
        ERROR_DRAFT_FAILED_VALIDATION,
        "The draft failed validation.",
    )


@dataclass(frozen=True, slots=True)
class GeneratedDraft:
    """The validated content plus provenance metadata."""

    output: DraftOutput
    source: str
    model_name: str
    repair_error_codes: tuple[str, ...] = ()
    calls: int = 0


def _allowed_actions(status: str) -> list[CommunicationDraftAction]:
    """Return the actions implied by a status (M7 will enforce them)."""

    if status == COMMUNICATION_STATUS_DRAFT:
        return ["edit", "approve", "discard"]
    if status == COMMUNICATION_STATUS_APPROVED:
        return ["edit", "discard", "mark_sent"]
    return []


def _draft_to_out(draft: object) -> CommunicationDraftOut:
    """Map a persisted communication row to the D.3 draft object."""

    return CommunicationDraftOut(
        id=draft.id,
        customer_id=draft.customer_id,
        order_id=draft.order_id,
        insight_id=draft.insight_id,
        channel=draft.channel,
        purpose=draft.purpose,
        subject=draft.subject,
        body=draft.body,
        status=draft.status,
        generated_by=draft.generated_by,
        reviewed_by=draft.reviewed_by,
        reviewed_at=draft.reviewed_at,
        sent_at=draft.sent_at,
        created_at=draft.created_at,
        updated_at=draft.updated_at,
        allowed_actions=_allowed_actions(draft.status),
    )


def _source_from_insight(insight: object) -> CommunicationSource:
    """Derive the response source from the provenance row, safely."""

    if insight is None:
        return SOURCE_DETERMINISTIC_FALLBACK
    snapshot = getattr(insight, "metrics_snapshot", None)
    if isinstance(snapshot, dict):
        source = snapshot.get("source")
        if source == SOURCE_GEMINI or source == SOURCE_DETERMINISTIC_FALLBACK:
            return source
    model_name = getattr(insight, "model_name", None)
    if isinstance(model_name, str) and model_name != MODEL_NAME_DETERMINISTIC:
        return SOURCE_GEMINI
    return SOURCE_DETERMINISTIC_FALLBACK


class CommunicationDraftService:
    """Create one AI email draft with provenance and concurrency safety."""

    def __init__(
        self,
        session: AsyncSession,
        client: GeminiClient,
        *,
        settings: Settings,
    ) -> None:
        self._session = session
        self._client = client
        self._settings = settings
        self._communications = CommunicationsRepository(session)

    async def create_draft(
        self,
        payload: CommunicationDraftCreateRequest,
        *,
        as_of: datetime,
    ) -> CommunicationDraftCreationOut:
        """Create a draft or return the existing open draft idempotently."""

        try:
            return await self._create_draft(payload, as_of=as_of)
        except DraftRequestError:
            await self._session.rollback()
            raise

    async def _create_draft(
        self,
        payload: CommunicationDraftCreateRequest,
        *,
        as_of: datetime,
    ) -> CommunicationDraftCreationOut:
        self._validate_request_shape(payload)

        customer = await CustomerRepository(self._session).get(
            payload.customer_id,
        )
        if customer is None:
            raise DraftRequestError(
                404,
                "customer_not_found",
                "The customer was not found.",
            )

        order = None
        if payload.order_id is not None:
            order = await OrderRepository(self._session).get(payload.order_id)
        self._validate_order(payload, customer, order)

        segment = await AIMetricsService(
            AIMetricsRepository(self._session),
        ).get_customer_profile(
            payload.customer_id,
            as_of=as_of,
            primary_currency=self._settings.ai_primary_currency,
        )

        eligibility = CommunicationEligibilityService(self._communications)
        precheck = await eligibility.evaluate_for_customer(
            customer=customer,
            segment=segment,
            purpose=payload.purpose,
            as_of=as_of,
            order=order,
        )
        if not precheck.allowed:
            if precheck.reason_code == REASON_OPEN_DRAFT_EXISTS:
                existing = await self._communications.get_open_draft(
                    customer_id=payload.customer_id,
                    purpose=payload.purpose,
                    order_id=self._request_order_id(payload),
                )
                if existing is not None:
                    return await self._existing_result(existing)
            raise self._eligibility_error(precheck.reason_code)

        facts = await self._build_facts(
            payload,
            customer=customer,
            order=order,
            segment=segment,
            as_of=as_of,
        )
        facts_json = serialize_facts(facts)

        # Identity values are captured now; the ORM objects expire when the
        # read transaction ends below. They are never sent to Gemini and are
        # substituted only after validation.
        first_name = getattr(customer, "first_name", None)
        last_name = getattr(customer, "last_name", None)
        # ``woo_order_id`` is a database integer, but the M5 substitution
        # contract accepts only text (non-strings intentionally fall back to
        # "not available"). Render it once here so validation and the
        # deterministic template both see the real order number.
        raw_order_number = (
            getattr(order, "woo_order_id", None) if order is not None else None
        )
        order_number = (
            str(raw_order_number) if raw_order_number is not None else None
        )

        # Plan E.3 step 1: Gemini runs outside any database transaction.
        await self._session.rollback()

        generated = await self._generate(
            payload,
            facts=facts,
            facts_json=facts_json,
            first_name=first_name,
            last_name=last_name,
            order_number=order_number,
        )

        return await self._persist(
            payload,
            generated=generated,
            facts=facts,
            as_of=as_of,
        )

    # ------------------------------------------------------------------ #
    # Request shape and order validation
    # ------------------------------------------------------------------ #

    def _validate_request_shape(
        self,
        payload: CommunicationDraftCreateRequest,
    ) -> None:
        purpose = payload.purpose

        if purpose in ORDER_REQUIRED_PURPOSES and payload.order_id is None:
            raise DraftRequestError(
                422,
                REASON_ORDER_REQUIRED,
                "An order identifier is required for this purpose.",
            )

        if purpose in PURPOSES_FORBIDDING_ORDER_CONTEXT:
            if payload.order_id is not None:
                raise DraftRequestError(
                    422,
                    "order_context_not_allowed",
                    "This purpose must not carry an order identifier.",
                )
            if payload.issue_type is not None:
                raise DraftRequestError(
                    422,
                    "issue_type_not_allowed",
                    "This purpose must not carry an issue type.",
                )

        if (
            purpose == PURPOSE_ORDER_FOLLOW_UP
            and payload.issue_type is not None
        ):
            raise DraftRequestError(
                422,
                "issue_type_not_allowed",
                "This purpose must not carry an issue type.",
            )

        if (
            purpose in ISSUE_TYPE_REQUIRED_PURPOSES
            and payload.issue_type is None
        ):
            raise DraftRequestError(
                422,
                "issue_type_required",
                "An issue type is required for this purpose.",
            )

    def _validate_order(
        self,
        payload: CommunicationDraftCreateRequest,
        customer: object,
        order: object | None,
    ) -> None:
        if payload.order_id is None:
            return
        if order is None or order.customer_id != customer.id:
            raise DraftRequestError(
                404,
                REASON_ORDER_NOT_FOUND,
                "The order was not found for this customer.",
            )
        if order.status not in DRAFTABLE_ORDER_STATUSES:
            raise DraftRequestError(
                422,
                REASON_ORDER_NOT_DRAFTABLE,
                "The order status does not allow an email draft.",
            )

    # ------------------------------------------------------------------ #
    # Facts
    # ------------------------------------------------------------------ #

    async def _build_facts(
        self,
        payload: CommunicationDraftCreateRequest,
        *,
        customer: object,
        order: object | None,
        segment: object,
        as_of: datetime,
    ) -> FactsPayload:
        try:
            if payload.purpose == PURPOSE_WIN_BACK:
                purchased_items = (
                    await self._communications.list_purchased_items(
                        customer_id=payload.customer_id,
                    )
                )
                return build_win_back_facts(
                    customer=customer,
                    segment=segment,
                    as_of=as_of,
                    tone=payload.tone,
                    purchased_items=purchased_items,
                )
            return build_facts(
                purpose=payload.purpose,
                customer=customer,
                order=order,
                as_of=as_of,
                tone=payload.tone,
                issue_type=payload.issue_type,
            )
        except FactsError as exc:
            # Defence in depth: no unsafe fact value is sent or echoed.
            logger.warning(
                "Draft facts rejected (%s).",
                type(exc).__name__,
            )
            raise DraftRequestError(
                422,
                "draft_input_invalid",
                "The request cannot be processed safely.",
            ) from None

    # ------------------------------------------------------------------ #
    # Generation and repair
    # ------------------------------------------------------------------ #

    async def _generate(
        self,
        payload: CommunicationDraftCreateRequest,
        *,
        facts: FactsPayload,
        facts_json: str,
        first_name: object,
        last_name: object,
        order_number: object,
    ) -> GeneratedDraft:
        system_instruction = draft_v1.system_instruction(payload.purpose)
        contents = draft_v1.build_user_content(facts_json)

        try:
            async with asyncio.timeout(
                DRAFT_GENERATION_DEADLINE_SECONDS,
            ):
                first_error_codes = await self._first_attempt(
                    payload,
                    facts=facts,
                    system_instruction=system_instruction,
                    contents=contents,
                    first_name=first_name,
                    last_name=last_name,
                    order_number=order_number,
                )
                if isinstance(first_error_codes, GeneratedDraft):
                    return first_error_codes

                repair_contents = draft_v1.build_repair_user_content(
                    facts_json,
                    error_codes=first_error_codes,
                )
                repaired = await self._repair_attempt(
                    payload,
                    facts=facts,
                    system_instruction=system_instruction,
                    contents=repair_contents,
                    first_error_codes=first_error_codes,
                    first_name=first_name,
                    last_name=last_name,
                    order_number=order_number,
                )
                if isinstance(repaired, GeneratedDraft):
                    return repaired

                return self._fallback(
                    payload,
                    facts=facts,
                    first_name=first_name,
                    order_number=order_number,
                    error_codes=first_error_codes + repaired,
                )
        except (TimeoutError, asyncio.TimeoutError):
            raise AITimeout() from None

    async def _first_attempt(
        self,
        payload: CommunicationDraftCreateRequest,
        *,
        facts: FactsPayload,
        system_instruction: str,
        contents: str,
        first_name: object,
        last_name: object,
        order_number: object,
    ) -> GeneratedDraft | tuple[str, ...]:
        try:
            result = await self._client.generate_structured(
                purpose=payload.purpose,
                contents=contents,
                response_model=DraftOutput,
                system_instruction=system_instruction,
                prompt_version=PROMPT_VERSION_DRAFT,
            )
        except AIInvalidResponse:
            return (_SCHEMA_INVALID_CODE,)

        validation = self._validate(
            result.parsed,
            payload,
            facts=facts,
            first_name=first_name,
            last_name=last_name,
            order_number=order_number,
        )
        if validation.valid:
            logger.info(
                "Draft generation completed "
                "(purpose=%s, source=%s, model=%s, calls=1).",
                payload.purpose,
                SOURCE_GEMINI,
                result.model_used,
            )
            return GeneratedDraft(
                output=validation.output,
                source=SOURCE_GEMINI,
                model_name=result.model_used,
                calls=1,
            )
        return validation.error_codes

    async def _repair_attempt(
        self,
        payload: CommunicationDraftCreateRequest,
        *,
        facts: FactsPayload,
        system_instruction: str,
        contents: str,
        first_error_codes: tuple[str, ...],
        first_name: object,
        last_name: object,
        order_number: object,
    ) -> GeneratedDraft | tuple[str, ...]:
        try:
            result = await self._client.generate_structured(
                purpose=payload.purpose,
                contents=contents,
                response_model=DraftOutput,
                system_instruction=system_instruction,
                prompt_version=PROMPT_VERSION_DRAFT,
            )
        except AIInvalidResponse:
            return (_SCHEMA_INVALID_CODE,)

        validation = self._validate(
            result.parsed,
            payload,
            facts=facts,
            first_name=first_name,
            last_name=last_name,
            order_number=order_number,
        )
        if validation.valid:
            logger.info(
                "Draft generation repaired "
                "(purpose=%s, source=%s, model=%s, calls=2).",
                payload.purpose,
                SOURCE_GEMINI,
                result.model_used,
            )
            return GeneratedDraft(
                output=validation.output,
                source=SOURCE_GEMINI,
                model_name=result.model_used,
                repair_error_codes=first_error_codes,
                calls=2,
            )
        return validation.error_codes

    def _fallback(
        self,
        payload: CommunicationDraftCreateRequest,
        *,
        facts: FactsPayload,
        first_name: object,
        order_number: object,
        error_codes: tuple[str, ...],
    ) -> GeneratedDraft:
        codes = tuple(dict.fromkeys(error_codes))
        logger.warning(
            "Draft generation used the deterministic fallback "
            "(purpose=%s, error_codes=%s).",
            payload.purpose,
            ",".join(codes),
        )
        try:
            result = build_fallback_draft(
                purpose=payload.purpose,
                facts=facts,
                first_name=first_name,
                order_number=order_number,
            )
        except FallbackTemplateError:
            raise AIInvalidResponse() from None

        return GeneratedDraft(
            output=result.output,
            source=SOURCE_DETERMINISTIC_FALLBACK,
            model_name=MODEL_NAME_DETERMINISTIC,
            repair_error_codes=codes,
            calls=2,
        )

    def _validate(
        self,
        raw: object,
        payload: CommunicationDraftCreateRequest,
        *,
        facts: FactsPayload,
        first_name: object,
        last_name: object,
        order_number: object,
    ) -> DraftValidationResult:
        return validate_draft_output(
            raw,
            purpose=payload.purpose,
            facts=facts,
            tone=payload.tone,
            issue_type=payload.issue_type,
            first_name=first_name,
            last_name=last_name,
            order_number=order_number,
            substitute=True,
        )

    # ------------------------------------------------------------------ #
    # Locked re-check and persistence
    # ------------------------------------------------------------------ #

    async def _persist(
        self,
        payload: CommunicationDraftCreateRequest,
        *,
        generated: GeneratedDraft,
        facts: FactsPayload,
        as_of: datetime,
    ) -> CommunicationDraftCreationOut:
        order_id = self._request_order_id(payload)

        # Plan E.3 step 2: transaction-scoped lock on the request identity.
        await self._communications.acquire_request_lock(
            customer_id=payload.customer_id,
            purpose=payload.purpose,
            order_id=order_id,
        )

        # Step 3: re-read the current consent flag inside the transaction.
        current_customer = await CustomerRepository(self._session).get(
            payload.customer_id,
        )
        if current_customer is None:
            raise DraftRequestError(
                404,
                "customer_not_found",
                "The customer was not found.",
            )
        if bool(current_customer.email_opt_out):
            raise DraftRequestError(
                409,
                REASON_CUSTOMER_OPTED_OUT,
                "The customer has opted out of email communication.",
            )

        # Step 4a: the existing open draft wins over every other recheck.
        existing = await self._communications.get_open_draft(
            customer_id=payload.customer_id,
            purpose=payload.purpose,
            order_id=order_id,
        )
        if existing is not None:
            result = await self._existing_result(existing)
            await self._session.rollback()
            return result

        # Step 4b: full eligibility recheck under the lock. Re-reading the
        # Phase 1 segment and the order means lifecycle, guest, order
        # ownership and draftable-status changes are caught here too, not
        # only the consent flag. The eligibility service still checks the
        # open draft before the D15 cooldown, as required.
        current_order = None
        if payload.order_id is not None:
            current_order = await OrderRepository(self._session).get(
                payload.order_id,
            )
            # The eligibility facade derives the order id from the loaded row,
            # so a deleted order would otherwise look like a missing order id.
            # Validate ownership/status explicitly to keep the D.3 codes.
            self._validate_order(payload, current_customer, current_order)
        current_segment = await AIMetricsService(
            AIMetricsRepository(self._session),
        ).get_customer_profile(
            payload.customer_id,
            as_of=as_of,
            primary_currency=self._settings.ai_primary_currency,
        )
        recheck = await CommunicationEligibilityService(
            self._communications,
        ).evaluate_for_customer(
            customer=current_customer,
            segment=current_segment,
            purpose=payload.purpose,
            as_of=as_of,
            order=current_order,
        )
        if not recheck.allowed:
            if recheck.reason_code == REASON_OPEN_DRAFT_EXISTS:
                # The advisory lock serialises this exact request identity,
                # so this can only happen if another writer bypassed it.
                # Returning the draft keeps the endpoint idempotent.
                existing = await self._communications.get_open_draft(
                    customer_id=payload.customer_id,
                    purpose=payload.purpose,
                    order_id=order_id,
                )
                if existing is not None:
                    result = await self._existing_result(existing)
                    await self._session.rollback()
                    return result
            await self._session.rollback()
            raise self._eligibility_error(recheck.reason_code)

        # Step 5: provenance and draft in the same transaction, one commit.
        output = generated.output
        if output is None:  # pragma: no cover - GeneratedDraft guarantees it
            raise AIInvalidResponse()
        lint_snapshot = {
            "valid": True,
            "errors": list(generated.repair_error_codes),
            "repaired": bool(generated.repair_error_codes),
            "fallback": generated.source == SOURCE_DETERMINISTIC_FALLBACK,
            "calls": generated.calls,
        }
        draft, _insight = await self._communications.create_ai_draft(
            customer_id=payload.customer_id,
            order_id=order_id,
            purpose=payload.purpose,
            subject=output.subject,
            body=output.body,
            rationale=output.rationale,
            source=generated.source,
            model_name=generated.model_name,
            prompt_version=PROMPT_VERSION_DRAFT,
            facts_snapshot=facts.model_dump(mode="json"),
            lint_snapshot=lint_snapshot,
            as_of=as_of,
        )
        await self._session.commit()

        return CommunicationDraftCreationOut(
            draft=_draft_to_out(draft),
            source=generated.source,
            model_name=generated.model_name,
            existing=False,
            warnings=[],
        )

    async def _existing_result(
        self,
        draft: object,
    ) -> CommunicationDraftCreationOut:
        insight = None
        if draft.insight_id is not None:
            insight = await self._communications.get_insight(draft.insight_id)
        model_name = (
            insight.model_name
            if insight is not None
            else MODEL_NAME_DETERMINISTIC
        )
        return CommunicationDraftCreationOut(
            draft=_draft_to_out(draft),
            source=_source_from_insight(insight),
            model_name=model_name,
            existing=True,
            warnings=[],
        )

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _request_order_id(
        payload: CommunicationDraftCreateRequest,
    ) -> UUID | None:
        purpose = payload.purpose
        if purpose == PURPOSE_ORDER_FOLLOW_UP:
            return payload.order_id
        if purpose == PURPOSE_ORDER_ISSUE_SUPPORT:
            return payload.order_id
        return None

    @staticmethod
    def _eligibility_error(reason_code: str | None) -> DraftRequestError:
        status_code, error_code, detail = _ELIGIBILITY_ERRORS.get(
            reason_code or "",
            (409, "not_eligible", "The request is not eligible."),
        )
        return DraftRequestError(status_code, error_code, detail)


class CommunicationManagementService:
    """M7 review-queue reads, human edits and status transitions.

    Every state-changing method locks the communication row, applies the
    business rule, flushes through the repository and commits once. A
    rejected operation rolls the transaction back before the error is
    mapped by the API layer. Gemini is never involved and no message is
    ever sent.
    """

    def __init__(self, session: AsyncSession, *, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._communications = CommunicationsRepository(session)

    async def list_drafts(
        self,
        *,
        status: str | None,
        customer_id: UUID | None,
        purpose: str | None,
        page: int,
        page_size: int,
    ) -> tuple[list[CommunicationDraftOut], int]:
        """Return one page of the review queue plus the total count."""

        rows, total_records = await self._communications.list(
            status=status,
            customer_id=customer_id,
            purpose=purpose,
            page=page,
            page_size=page_size,
        )
        return [_draft_to_out(row) for row in rows], total_records

    async def get_draft(
        self,
        communication_id: UUID,
    ) -> CommunicationDraftOut:
        """Return one email communication or raise a stable 404."""

        draft = await self._communications.get(communication_id)
        if draft is None:
            raise _communication_not_found()
        return _draft_to_out(draft)

    async def edit_draft(
        self,
        communication_id: UUID,
        payload: CommunicationDraftUpdateRequest,
        *,
        as_of: datetime,
    ) -> CommunicationDraftOut:
        """Light-lint and apply a human edit; approved returns to draft."""

        try:
            return await self._edit_draft(
                communication_id,
                payload,
                as_of=as_of,
            )
        except DraftRequestError:
            await self._session.rollback()
            raise

    async def _edit_draft(
        self,
        communication_id: UUID,
        payload: CommunicationDraftUpdateRequest,
        *,
        as_of: datetime,
    ) -> CommunicationDraftOut:
        draft = await self._communications.get_for_update(communication_id)
        if draft is None:
            raise _communication_not_found()
        if draft.status not in EDITABLE_COMMUNICATION_STATUSES:
            raise _communication_not_editable()

        final_subject = (
            payload.subject if payload.subject is not None else draft.subject
        )
        final_body = payload.body if payload.body is not None else draft.body
        lint = lint_human_draft(
            subject=final_subject,
            body=final_body,
            require_body=True,
        )
        if not lint.valid or lint.body is None:
            raise _draft_failed_validation()

        await self._communications.update_draft_content(
            draft,
            subject=lint.subject,
            body=lint.body,
            updated_at=as_of,
        )
        await self._session.commit()
        return _draft_to_out(draft)

    async def transition(
        self,
        communication_id: UUID,
        payload: CommunicationTransitionRequest,
        *,
        as_of: datetime,
    ) -> CommunicationDraftOut:
        """Apply one approve/discard/mark-sent transition in one transaction."""

        try:
            return await self._transition(
                communication_id,
                payload,
                as_of=as_of,
            )
        except (DraftRequestError, AIError):
            await self._session.rollback()
            raise

    async def _transition(
        self,
        communication_id: UUID,
        payload: CommunicationTransitionRequest,
        *,
        as_of: datetime,
    ) -> CommunicationDraftOut:
        draft = await self._communications.get_for_update(communication_id)
        if draft is None:
            raise _communication_not_found()

        action = payload.action
        allowed_from = TRANSITION_FROM_STATUSES.get(action)
        if allowed_from is None or draft.status not in allowed_from:
            raise _invalid_transition()

        if action == TRANSITION_ACTION_APPROVE:
            reviewer_id = self._settings.ai_reviewer_id
            if reviewer_id is None:
                raise AIReviewerNotConfigured()
            await self._recheck_contactability(draft)
            lint = lint_human_draft(
                subject=draft.subject,
                body=draft.body,
                require_subject=True,
                require_body=True,
            )
            if not lint.valid:
                raise _draft_failed_validation()
            await self._communications.approve_draft(
                draft,
                reviewed_by=reviewer_id,
                reviewed_at=as_of,
                updated_at=as_of,
            )
        elif action == TRANSITION_ACTION_DISCARD:
            await self._communications.discard_draft(
                draft,
                updated_at=as_of,
            )
        elif action == TRANSITION_ACTION_MARK_SENT:
            await self._recheck_contactability(draft)
            await self._communications.mark_draft_sent(
                draft,
                sent_at=as_of,
                updated_at=as_of,
            )
        else:  # pragma: no cover - the schema literal rejects this first
            raise _invalid_transition()

        await self._session.commit()
        return _draft_to_out(draft)

    async def _recheck_contactability(self, draft: Communication) -> None:
        """Re-read consent and the guest purpose restriction under the lock."""

        customer = await CustomerRepository(self._session).get(
            draft.customer_id,
        )
        if customer is None:
            raise DraftRequestError(
                404,
                "customer_not_found",
                "The customer was not found.",
            )
        if bool(getattr(customer, "email_opt_out", False)):
            raise DraftRequestError(
                409,
                REASON_CUSTOMER_OPTED_OUT,
                "The customer has opted out of email communication.",
            )
        # Mirrors the eligibility gate: anything that is not a registered
        # customer is treated as a guest, so unknown data fails safe.
        if (
            getattr(customer, "customer_type", None) != "registered"
            and draft.purpose not in GUEST_ALLOWED_PURPOSES
        ):
            raise DraftRequestError(
                409,
                REASON_GUEST_PURPOSE_NOT_ALLOWED,
                "Guest customers can receive order-related drafts only.",
            )
