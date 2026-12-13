"""Output validation, safe substitution and validation results (M5).

This module implements the G.4 pipeline for AI email drafts. It is pure and
deterministic: it never calls Gemini, the database, the clock or an HTTP
request, and it never logs or returns the offending generated text.

Pipeline order (plan G.4)
-------------------------
1. :func:`validate_schema`       - typed shape and length limits.
2. :func:`validate_vocabulary`   - M1 vocabularies and facts consistency.
3. :func:`validate_placeholders` - only the approved placeholders, no braces.
4. :func:`validate_numbers`      - every number must come from verified facts.
5. :func:`find_forbidden_content`- URLs, PII, commercial and meta-AI terms.
6. :func:`detect_identity_leak`  - real first/last name tokens in raw output.
7. :func:`substitute_placeholders` then re-run 1, 3, 4 and 5 on the final
   text (the substituted name/order number are trusted backend values).

:func:`validate_draft_output` orchestrates the steps and returns a
:class:`DraftValidationResult` with stable, machine-readable
:class:`ValidationErrorCode` values. M6 uses those codes for one repair call
and then :mod:`app.services.ai.templates` for the deterministic fallback.

M7's management API reuses :func:`lint_human_draft` for a deliberately lighter
check of human-edited content; that helper is not part of the AI pipeline.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import StrEnum
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.services.ai.communication_rules import (
    ALLOWED_DECIMAL_PLACES,
    ALLOWED_PLACEHOLDERS,
    BODY_MAX_LENGTH,
    BODY_MIN_LENGTH,
    CURRENCY_TOKENS,
    DRAFT_RATIONALE_MAX_LENGTH,
    FIRST_NAME_MAX_LENGTH,
    FORBIDDEN_COMMERCIAL_TERMS,
    FORBIDDEN_META_PHRASES,
    FORBIDDEN_STORE_PLACEHOLDER,
    INSIGHT_ACTION_RATIONALE_MAX_LENGTH,
    INSIGHT_ACTIONS,
    INSIGHT_HEADLINE_MAX_LENGTH,
    INSIGHT_OBSERVATION_FACTS_MAX_KEYS,
    INSIGHT_OBSERVATION_MAX_ITEMS,
    INSIGHT_OBSERVATION_TEXT_MAX_LENGTH,
    INSIGHT_RECOMMENDED_ACTION_MAX_ITEMS,
    INSIGHT_SUMMARY_MAX_LENGTH,
    ISSUE_TYPE_REFUND_STATUS,
    ISSUE_TYPES,
    NAME_FALLBACK,
    PLACEHOLDER_FIRST_NAME,
    PLACEHOLDER_ORDER_NUMBER,
    PLACEHOLDERS_BY_PURPOSE,
    PURPOSE_ORDER_FOLLOW_UP,
    PURPOSE_ORDER_ISSUE_SUPPORT,
    PURPOSE_WIN_BACK,
    PURPOSES,
    STORE_IDENTITY,
    STRAY_BRACE_PATTERN,
    SUBJECT_MAX_LENGTH,
    SUBJECT_MIN_LENGTH,
    TONES,
    URL_PATTERN,
)
from app.services.ai.redaction import InsightFacts, scan_text_for_pii

__all__ = [
    "DraftOutput",
    "DraftValidationResult",
    "HARMLESS_NUMBER_WHITELIST",
    "HumanDraftLint",
    "InsightObservation",
    "InsightOutput",
    "InsightRecommendedAction",
    "InsightValidationResult",
    "ORDER_NUMBER_MAX_LENGTH",
    "SubstitutionResult",
    "ValidationErrorCode",
    "ValidationIssue",
    "detect_identity_leak",
    "find_forbidden_content",
    "lint_human_draft",
    "sanitize_substitution_value",
    "substitute_placeholders",
    "validate_draft_output",
    "validate_insight_numbers",
    "validate_insight_output",
    "validate_insight_schema",
    "validate_numbers",
    "validate_placeholders",
    "validate_schema",
    "validate_supporting_facts",
    "validate_vocabulary",
]

#: Numbers that are harmless in any draft and need no supporting fact. Only
#: zero qualifies: it cannot promise a delivery time, discount or amount.
HARMLESS_NUMBER_WHITELIST = frozenset({Decimal("0")})

#: Order numbers are backend values, not Gemini output. A generous cap keeps
#: a corrupt row from breaking the length limits after substitution.
ORDER_NUMBER_MAX_LENGTH = 64

_DRAFT_FIELDS = ("subject", "body", "rationale")
_ALLOWED_DRAFT_FIELDS = frozenset(_DRAFT_FIELDS)

_C0_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PLACEHOLDER_RE = re.compile(r"\{\{(?P<name>[^{}]*)\}\}")
_BRACE_RE = re.compile(r"[{}]")
_URL_RE = re.compile(URL_PATTERN)
_NAME_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

_SYMBOL_CURRENCIES = {
    "$": "USD",
    "\u20b9": "INR",  # rupee sign
    "\u20ac": "EUR",  # euro sign
    "\u00a3": "GBP",  # pound sign
    "\u00a5": "JPY",  # yen sign
}

#: Additional readable currency symbols supported in generated text.
_EXTRA_CURRENCY_SYMBOLS = ("\u20ac", "\u00a3", "\u00a5")

#: Common ISO 4217 codes recognized as currency markers even when they are
#: neither an M1 display token nor the current refund currency. Recognizing
#: them lets the validator reject a conflicting or unsupported currency
#: instead of silently treating its code as ordinary text. A currency supplied
#: by the facts is also always recognized dynamically.
_DETECTABLE_CURRENCY_CODES = frozenset(
    {
        "AED",
        "ARS",
        "AUD",
        "BGN",
        "BHD",
        "BRL",
        "CAD",
        "CHF",
        "CLP",
        "CNY",
        "CZK",
        "DKK",
        "EGP",
        "EUR",
        "GBP",
        "GHS",
        "HKD",
        "HUF",
        "IDR",
        "ILS",
        "INR",
        "JPY",
        "KES",
        "KRW",
        "KWD",
        "LKR",
        "MXN",
        "MYR",
        "NGN",
        "NOK",
        "NZD",
        "OMR",
        "PHP",
        "PKR",
        "PLN",
        "QAR",
        "RUB",
        "SAR",
        "SEK",
        "SGD",
        "THB",
        "TWD",
        "UAH",
        "USD",
        "VND",
        "ZAR",
    }
)

_STORE_IDENTITY_TOKENS = frozenset(
    token.casefold()
    for token in _NAME_TOKEN_RE.findall(STORE_IDENTITY)
    if len(token) >= 2
)

#: Defensive identity keys that must never be present in approved facts. M4
#: models already forbid them; checking them here keeps a caller-supplied
#: mapping from leaking an identity value through generated text.
_IDENTITY_FACT_KEYS = frozenset(
    {
        "first_name",
        "last_name",
        "customer_name",
        "full_name",
        "client_name",
        "billing_first_name",
        "billing_last_name",
    }
)


# --------------------------------------------------------------------------- #
# Error codes and results
# --------------------------------------------------------------------------- #


class ValidationErrorCode(StrEnum):
    """Stable, machine-readable validation and substitution failures.

    Codes never contain customer PII, the offending generated text or any
    numeric value. M6 may send the codes (never the text) in a repair prompt.
    """

    SCHEMA_INVALID = "schema_invalid"
    SCHEMA_MISSING_FIELD = "schema_missing_field"
    SCHEMA_UNEXPECTED_FIELD = "schema_unexpected_field"
    SCHEMA_INVALID_FIELD = "schema_invalid_field"
    SUBJECT_EMPTY = "subject_empty"
    SUBJECT_TOO_LONG = "subject_too_long"
    BODY_EMPTY = "body_empty"
    BODY_TOO_SHORT = "body_too_short"
    BODY_TOO_LONG = "body_too_long"
    RATIONALE_TOO_LONG = "rationale_too_long"

    INSIGHT_HEADLINE_TOO_LONG = "insight_headline_too_long"
    INSIGHT_SUMMARY_TOO_LONG = "insight_summary_too_long"
    INSIGHT_TOO_MANY_OBSERVATIONS = "insight_too_many_observations"
    INSIGHT_OBSERVATION_TEXT_TOO_LONG = "insight_observation_text_too_long"
    INSIGHT_TOO_MANY_SUPPORTING_FACTS = "insight_too_many_supporting_facts"
    INSIGHT_TOO_MANY_ACTIONS = "insight_too_many_actions"
    INSIGHT_RATIONALE_TOO_LONG = "insight_rationale_too_long"
    INSIGHT_SUPPORTING_FACT_NOT_IN_FACTS_USED = (
        "insight_supporting_fact_not_in_facts_used"
    )

    VOCABULARY_INVALID_PURPOSE = "vocabulary_invalid_purpose"
    VOCABULARY_INVALID_TONE = "vocabulary_invalid_tone"
    VOCABULARY_TONE_MISMATCH = "vocabulary_tone_mismatch"
    VOCABULARY_INVALID_ISSUE_TYPE = "vocabulary_invalid_issue_type"
    VOCABULARY_INVALID_ACTION = "vocabulary_invalid_action"
    VOCABULARY_ISSUE_TYPE_REQUIRED = "vocabulary_issue_type_required"
    VOCABULARY_ISSUE_TYPE_NOT_ALLOWED = "vocabulary_issue_type_not_allowed"
    VOCABULARY_ISSUE_TYPE_MISMATCH = "vocabulary_issue_type_mismatch"
    VOCABULARY_FACTS_PURPOSE_MISMATCH = "vocabulary_facts_purpose_mismatch"
    VOCABULARY_UNKNOWN_SUPPORTING_FACT = "vocabulary_unknown_supporting_fact"

    PLACEHOLDER_UNKNOWN = "placeholder_unknown"
    PLACEHOLDER_STORE_NAME = "placeholder_store_name"
    PLACEHOLDER_NOT_ALLOWED = "placeholder_not_allowed"
    PLACEHOLDER_STRAY_BRACE = "placeholder_stray_brace"

    NUMBER_INVALID = "number_invalid"
    NUMBER_NOT_ALLOWED = "number_not_allowed"
    NUMBER_PERCENTAGE = "number_percentage"
    NUMBER_MONEY_NOT_ALLOWED = "number_money_not_allowed"
    NUMBER_CURRENCY_MISMATCH = "number_currency_mismatch"

    FORBIDDEN_URL = "forbidden_url"
    FORBIDDEN_EMAIL = "forbidden_email"
    FORBIDDEN_PHONE = "forbidden_phone"
    FORBIDDEN_IDENTIFIER = "forbidden_identifier"
    FORBIDDEN_COMMERCIAL_TERM = "forbidden_commercial_term"
    FORBIDDEN_META_PHRASE = "forbidden_meta_phrase"
    FORBIDDEN_CONTROL_CHARACTER = "forbidden_control_character"

    IDENTITY_LEAK = "identity_leak"

    SUBSTITUTION_INVALID_PURPOSE = "substitution_invalid_purpose"
    SUBSTITUTION_ORDER_NUMBER_UNAVAILABLE = (
        "substitution_order_number_unavailable"
    )


@dataclass(frozen=True)
class ValidationIssue:
    """One stable failure. ``field`` is a literal draft field or ``output``."""

    code: ValidationErrorCode
    field: str = "output"

    def __post_init__(self) -> None:
        if not isinstance(self.code, ValidationErrorCode):
            object.__setattr__(
                self,
                "code",
                ValidationErrorCode(str(self.code)),
            )


@dataclass(frozen=True)
class SubstitutionResult:
    """Result of replacing approved placeholders on the backend."""

    text: str
    used_first_name: bool = False
    used_order_number: bool = False
    name_fallback_used: bool = False
    errors: tuple[ValidationIssue, ...] = ()

    @property
    def valid(self) -> bool:
        return not self.errors

    @property
    def error_codes(self) -> tuple[str, ...]:
        return tuple(issue.code.value for issue in self.errors)


@dataclass(frozen=True)
class DraftValidationResult:
    """Typed validation outcome for M6.

    ``generated`` is the raw (still placeholder-bearing) model when schema
    validation passed. ``output`` is the safe final model: it is substituted
    when ``substitute=True``; otherwise it equals ``generated``. ``valid`` and
    ``output`` are always consistent.
    """

    valid: bool
    output: DraftOutput | None
    generated: DraftOutput | None
    errors: tuple[ValidationIssue, ...] = ()
    substituted: bool = False

    def __post_init__(self) -> None:
        if self.valid and self.output is None:
            raise ValueError("a valid result must carry an output")
        if not self.valid and self.output is not None:
            raise ValueError("an invalid result must not carry an output")

    @property
    def error_codes(self) -> tuple[str, ...]:
        """Stable codes in pipeline order, without duplicates."""

        return tuple(dict.fromkeys(issue.code.value for issue in self.errors))

    def __bool__(self) -> bool:
        return self.valid


@dataclass(frozen=True)
class InsightValidationResult:
    """Typed validation outcome for the M8 insight endpoint.

    ``valid`` and ``output`` are always consistent. ``error_codes`` carries
    stable codes only; the offending generated text is never retained for
    logging or the repair prompt.
    """

    valid: bool
    output: InsightOutput | None
    generated: InsightOutput | None = None
    errors: tuple[ValidationIssue, ...] = ()

    def __post_init__(self) -> None:
        if self.valid and self.output is None:
            raise ValueError("a valid result must carry an output")
        if not self.valid and self.output is not None:
            raise ValueError("an invalid result must not carry an output")

    @property
    def error_codes(self) -> tuple[str, ...]:
        """Stable codes in pipeline order, without duplicates."""

        return tuple(dict.fromkeys(issue.code.value for issue in self.errors))

    def __bool__(self) -> bool:
        return self.valid


def _issue(
    code: ValidationErrorCode,
    field: str = "output",
) -> ValidationIssue:
    return ValidationIssue(code=code, field=field)


# --------------------------------------------------------------------------- #
# Step 1 - schema
# --------------------------------------------------------------------------- #


class DraftOutput(BaseModel):
    """The F.4 draft output schema; unexpected fields are rejected.

    Strings are trimmed before length checks. ``subject`` and ``body`` must be
    non-empty; ``rationale`` may be empty but is always required.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: str = Field(
        min_length=SUBJECT_MIN_LENGTH,
        max_length=SUBJECT_MAX_LENGTH,
    )
    body: str = Field(min_length=BODY_MIN_LENGTH, max_length=BODY_MAX_LENGTH)
    rationale: str = Field(max_length=DRAFT_RATIONALE_MAX_LENGTH)

    @field_validator("subject", "body", "rationale", mode="before")
    @classmethod
    def _strip_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class InsightObservation(BaseModel):
    """One insight observation and the fact keys it is based on."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = Field(
        min_length=1,
        max_length=INSIGHT_OBSERVATION_TEXT_MAX_LENGTH,
    )
    supporting_facts: tuple[str, ...] = Field(
        default=(),
        max_length=INSIGHT_OBSERVATION_FACTS_MAX_KEYS,
    )

    @field_validator("text", mode="before")
    @classmethod
    def _strip_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class InsightRecommendedAction(BaseModel):
    """One suggested next step; eligibility is assigned by the backend."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal[*INSIGHT_ACTIONS]
    rationale: str = Field(
        default="",
        max_length=INSIGHT_ACTION_RATIONALE_MAX_LENGTH,
    )

    @field_validator("rationale", mode="before")
    @classmethod
    def _strip_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class InsightOutput(BaseModel):
    """The F.4 insight output schema; Gemini never supplies facts_used.

    Strings are trimmed before the length checks. Observations and actions
    are bounded so a provider response can never expand the response
    without limit.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    headline: str = Field(
        min_length=1,
        max_length=INSIGHT_HEADLINE_MAX_LENGTH,
    )
    summary: str = Field(
        min_length=1,
        max_length=INSIGHT_SUMMARY_MAX_LENGTH,
    )
    observations: tuple[InsightObservation, ...] = Field(
        default=(),
        max_length=INSIGHT_OBSERVATION_MAX_ITEMS,
    )
    recommended_actions: tuple[InsightRecommendedAction, ...] = Field(
        default=(),
        max_length=INSIGHT_RECOMMENDED_ACTION_MAX_ITEMS,
    )

    @field_validator("headline", "summary", mode="before")
    @classmethod
    def _strip_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


@dataclass(frozen=True, slots=True)
class HumanDraftLint:
    """Result of the light lint applied to human-edited draft content.

    ``None`` for a field means "not supplied" (PATCH) or "not required".
    The ``errors`` tuple uses the same stable codes as the M5 pipeline so
    callers do not need a second vocabulary; only the API-facing
    ``draft_failed_validation`` code is exposed to clients.
    """

    subject: str | None
    body: str | None
    errors: tuple[ValidationErrorCode, ...]

    @property
    def valid(self) -> bool:
        return not self.errors


_STRAY_BRACE_RE = re.compile(STRAY_BRACE_PATTERN)


def lint_human_draft(
    *,
    subject: str | None = None,
    body: str | None = None,
    require_subject: bool = False,
    require_body: bool = False,
) -> HumanDraftLint:
    """Light-lint human-edited or stored draft content (M7).

    Unlike :func:`validate_draft_output`, this deliberately does not run the
    facts, number, PII or identity checks: a human may legitimately add
    content. It only enforces non-empty values, the approved subject/body
    length caps and the absence of leftover template braces.
    """

    errors: list[ValidationErrorCode] = []

    cleaned_subject = subject.strip() if isinstance(subject, str) else None
    cleaned_body = body.strip() if isinstance(body, str) else None

    if cleaned_subject is not None:
        if not cleaned_subject:
            errors.append(ValidationErrorCode.SUBJECT_EMPTY)
        elif len(cleaned_subject) > SUBJECT_MAX_LENGTH:
            errors.append(ValidationErrorCode.SUBJECT_TOO_LONG)
    elif require_subject:
        errors.append(ValidationErrorCode.SUBJECT_EMPTY)

    if cleaned_body is not None:
        if not cleaned_body:
            errors.append(ValidationErrorCode.BODY_EMPTY)
        elif len(cleaned_body) > BODY_MAX_LENGTH:
            errors.append(ValidationErrorCode.BODY_TOO_LONG)
    elif require_body:
        errors.append(ValidationErrorCode.BODY_EMPTY)

    for value in (cleaned_subject, cleaned_body):
        if isinstance(value, str) and _STRAY_BRACE_RE.search(value):
            errors.append(ValidationErrorCode.PLACEHOLDER_STRAY_BRACE)
            break

    return HumanDraftLint(
        subject=cleaned_subject,
        body=cleaned_body,
        errors=tuple(errors),
    )


def _as_mapping(raw: object) -> dict[str, object] | None:
    if isinstance(raw, BaseModel):
        dumped = raw.model_dump()
        return dumped if isinstance(dumped, dict) else None
    if isinstance(raw, Mapping):
        return {str(key): value for key, value in raw.items()}
    return None


def validate_schema(
    raw: object,
) -> tuple[DraftOutput | None, tuple[ValidationIssue, ...]]:
    """Step 1: validate the draft shape and every length boundary."""

    if isinstance(raw, DraftOutput):
        return raw, ()

    data = _as_mapping(raw)
    if data is None:
        return None, (_issue(ValidationErrorCode.SCHEMA_INVALID),)

    errors: list[ValidationIssue] = []

    for field in _DRAFT_FIELDS:
        if field not in data:
            errors.append(
                _issue(ValidationErrorCode.SCHEMA_MISSING_FIELD, field)
            )
    for field in sorted(set(data) - _ALLOWED_DRAFT_FIELDS):
        errors.append(
            _issue(ValidationErrorCode.SCHEMA_UNEXPECTED_FIELD, field)
        )
    if errors:
        return None, tuple(errors)

    for field in _DRAFT_FIELDS:
        if not isinstance(data[field], str):
            errors.append(
                _issue(ValidationErrorCode.SCHEMA_INVALID_FIELD, field)
            )
    if errors:
        return None, tuple(errors)

    subject = cast(str, data["subject"]).strip()
    body = cast(str, data["body"]).strip()
    rationale = cast(str, data["rationale"]).strip()

    if not subject:
        errors.append(_issue(ValidationErrorCode.SUBJECT_EMPTY, "subject"))
    elif len(subject) > SUBJECT_MAX_LENGTH:
        errors.append(
            _issue(ValidationErrorCode.SUBJECT_TOO_LONG, "subject")
        )

    if not body:
        errors.append(_issue(ValidationErrorCode.BODY_EMPTY, "body"))
    elif len(body) < BODY_MIN_LENGTH:
        errors.append(_issue(ValidationErrorCode.BODY_TOO_SHORT, "body"))
    elif len(body) > BODY_MAX_LENGTH:
        errors.append(_issue(ValidationErrorCode.BODY_TOO_LONG, "body"))

    if len(rationale) > DRAFT_RATIONALE_MAX_LENGTH:
        errors.append(
            _issue(ValidationErrorCode.RATIONALE_TOO_LONG, "rationale")
        )

    if errors:
        return None, tuple(errors)

    try:
        model = DraftOutput(
            subject=subject,
            body=body,
            rationale=rationale,
        )
    except ValidationError:
        return None, (_issue(ValidationErrorCode.SCHEMA_INVALID),)
    return model, ()


# --------------------------------------------------------------------------- #
# Insight schema and validation (M8)
# --------------------------------------------------------------------------- #

_INSIGHT_FIELDS = ("headline", "summary", "observations", "recommended_actions")
_INSIGHT_OBSERVATION_FIELDS = frozenset({"text", "supporting_facts"})
_INSIGHT_ACTION_FIELDS = frozenset({"action", "rationale"})

#: The approved insight fact vocabulary is derived from the strict model, so
#: a fact field and a supporting-fact key can never drift apart.
_INSIGHT_FACT_KEYS = frozenset(InsightFacts.model_fields)
_INSIGHT_MONEY_FACT_KEYS = ("gross_sales", "refunded_amount", "net_revenue")


def _as_sequence(value: object) -> list[object] | None:
    if isinstance(value, (list, tuple)):
        return list(value)
    return None


def validate_insight_schema(
    raw: object,
) -> tuple[InsightOutput | None, tuple[ValidationIssue, ...]]:
    """Step 1 for insights: typed shape and every length/limit boundary."""

    if isinstance(raw, InsightOutput):
        # A provider client may hand back an already-validated model. Dump it
        # so the same length/limit checks run for both shapes.
        data: Mapping[str, object] | None = raw.model_dump()
    else:
        data = _as_mapping(raw)
    if data is None:
        return None, (_issue(ValidationErrorCode.SCHEMA_INVALID),)

    errors: list[ValidationIssue] = []
    allowed_fields = set(_INSIGHT_FIELDS)

    for field in _INSIGHT_FIELDS:
        if field not in data:
            errors.append(
                _issue(ValidationErrorCode.SCHEMA_MISSING_FIELD, field)
            )
    for field in sorted(set(data) - allowed_fields):
        errors.append(
            _issue(ValidationErrorCode.SCHEMA_UNEXPECTED_FIELD, field)
        )
    if errors:
        return None, tuple(errors)

    for field, limit, too_long in (
        (
            "headline",
            INSIGHT_HEADLINE_MAX_LENGTH,
            ValidationErrorCode.INSIGHT_HEADLINE_TOO_LONG,
        ),
        (
            "summary",
            INSIGHT_SUMMARY_MAX_LENGTH,
            ValidationErrorCode.INSIGHT_SUMMARY_TOO_LONG,
        ),
    ):
        value = data[field]
        if not isinstance(value, str) or not value.strip():
            errors.append(
                _issue(ValidationErrorCode.SCHEMA_INVALID_FIELD, field)
            )
        elif len(value.strip()) > limit:
            errors.append(_issue(too_long, field))

    observations = _as_sequence(data["observations"])
    if observations is None:
        errors.append(
            _issue(
                ValidationErrorCode.SCHEMA_INVALID_FIELD,
                "observations",
            )
        )
        observations = []
    elif len(observations) > INSIGHT_OBSERVATION_MAX_ITEMS:
        errors.append(
            _issue(
                ValidationErrorCode.INSIGHT_TOO_MANY_OBSERVATIONS,
                "observations",
            )
        )

    actions = _as_sequence(data["recommended_actions"])
    if actions is None:
        errors.append(
            _issue(
                ValidationErrorCode.SCHEMA_INVALID_FIELD,
                "recommended_actions",
            )
        )
        actions = []
    elif len(actions) > INSIGHT_RECOMMENDED_ACTION_MAX_ITEMS:
        errors.append(
            _issue(
                ValidationErrorCode.INSIGHT_TOO_MANY_ACTIONS,
                "recommended_actions",
            )
        )

    for index, observation in enumerate(observations):
        prefix = f"observations[{index}]"
        item = _as_mapping(observation)
        if item is None:
            errors.append(
                _issue(ValidationErrorCode.SCHEMA_INVALID_FIELD, prefix)
            )
            continue
        for missing in sorted(_INSIGHT_OBSERVATION_FIELDS - set(item)):
            errors.append(
                _issue(
                    ValidationErrorCode.SCHEMA_MISSING_FIELD,
                    f"{prefix}.{missing}",
                )
            )
        for extra in sorted(set(item) - _INSIGHT_OBSERVATION_FIELDS):
            errors.append(
                _issue(
                    ValidationErrorCode.SCHEMA_UNEXPECTED_FIELD,
                    f"{prefix}.{extra}",
                )
            )

        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            errors.append(
                _issue(
                    ValidationErrorCode.SCHEMA_INVALID_FIELD,
                    f"{prefix}.text",
                )
            )
        elif len(text.strip()) > INSIGHT_OBSERVATION_TEXT_MAX_LENGTH:
            errors.append(
                _issue(
                    ValidationErrorCode.INSIGHT_OBSERVATION_TEXT_TOO_LONG,
                    f"{prefix}.text",
                )
            )

        facts = _as_sequence(item.get("supporting_facts"))
        if facts is None:
            errors.append(
                _issue(
                    ValidationErrorCode.SCHEMA_INVALID_FIELD,
                    f"{prefix}.supporting_facts",
                )
            )
        else:
            if len(facts) > INSIGHT_OBSERVATION_FACTS_MAX_KEYS:
                errors.append(
                    _issue(
                        ValidationErrorCode
                        .INSIGHT_TOO_MANY_SUPPORTING_FACTS,
                        f"{prefix}.supporting_facts",
                    )
                )
            for fact in facts:
                if not isinstance(fact, str) or not fact.strip():
                    errors.append(
                        _issue(
                            ValidationErrorCode.SCHEMA_INVALID_FIELD,
                            f"{prefix}.supporting_facts",
                        )
                    )

    for index, action in enumerate(actions):
        prefix = f"recommended_actions[{index}]"
        item = _as_mapping(action)
        if item is None:
            errors.append(
                _issue(ValidationErrorCode.SCHEMA_INVALID_FIELD, prefix)
            )
            continue
        for missing in sorted(_INSIGHT_ACTION_FIELDS - set(item)):
            errors.append(
                _issue(
                    ValidationErrorCode.SCHEMA_MISSING_FIELD,
                    f"{prefix}.{missing}",
                )
            )
        for extra in sorted(set(item) - _INSIGHT_ACTION_FIELDS):
            errors.append(
                _issue(
                    ValidationErrorCode.SCHEMA_UNEXPECTED_FIELD,
                    f"{prefix}.{extra}",
                )
            )

        action_value = item.get("action")
        if (
            not isinstance(action_value, str)
            or action_value not in INSIGHT_ACTIONS
        ):
            errors.append(
                _issue(
                    ValidationErrorCode.VOCABULARY_INVALID_ACTION,
                    f"{prefix}.action",
                )
            )

        rationale = item.get("rationale")
        if not isinstance(rationale, str):
            errors.append(
                _issue(
                    ValidationErrorCode.SCHEMA_INVALID_FIELD,
                    f"{prefix}.rationale",
                )
            )
        elif len(rationale.strip()) > INSIGHT_ACTION_RATIONALE_MAX_LENGTH:
            errors.append(
                _issue(
                    ValidationErrorCode.INSIGHT_RATIONALE_TOO_LONG,
                    f"{prefix}.rationale",
                )
            )

    if errors:
        return None, tuple(errors)

    try:
        model = InsightOutput.model_validate(data)
    except ValidationError:
        return None, (_issue(ValidationErrorCode.SCHEMA_INVALID),)
    return model, ()


def _validate_insight_supporting_facts(
    output: InsightOutput,
    *,
    facts: object,
    facts_used_keys: Iterable[str],
) -> tuple[ValidationIssue, ...]:
    """Every supporting fact must be approved and appear in ``facts_used``."""

    facts_map = _facts_mapping(facts) or {}
    used = {str(key) for key in facts_used_keys}
    errors: list[ValidationIssue] = []

    for observation in output.observations:
        for key in observation.supporting_facts:
            if key not in _INSIGHT_FACT_KEYS or key not in facts_map:
                errors.append(
                    _issue(
                        ValidationErrorCode
                        .VOCABULARY_UNKNOWN_SUPPORTING_FACT,
                        "supporting_facts",
                    )
                )
            elif key not in used:
                errors.append(
                    _issue(
                        ValidationErrorCode
                        .INSIGHT_SUPPORTING_FACT_NOT_IN_FACTS_USED,
                        "supporting_facts",
                    )
                )
    return tuple(errors)


def _validate_insight_placeholders(
    text: str,
) -> tuple[ValidationIssue, ...]:
    """Insight text is plain prose: no placeholders and no stray braces."""

    if not isinstance(text, str) or not text:
        return ()
    if _PLACEHOLDER_RE.search(text):
        return (_issue(ValidationErrorCode.PLACEHOLDER_NOT_ALLOWED),)
    if _BRACE_RE.search(text):
        return (_issue(ValidationErrorCode.PLACEHOLDER_STRAY_BRACE),)
    return ()


def _collect_insight_numbers(
    facts_map: Mapping[str, object] | None,
) -> set[Decimal]:
    """Collect every verified number from the insight facts payload."""

    values: set[Decimal] = set()
    if facts_map is None:
        return values

    def collect(node: object) -> None:
        if isinstance(node, Mapping):
            for child in node.values():
                collect(child)
        elif isinstance(node, (list, tuple, set, frozenset)):
            for child in node:
                collect(child)
        elif isinstance(node, str):
            values.update(_numbers_in_text(node))
        elif not isinstance(node, bool):
            parsed = _to_decimal(node)
            if parsed is not None:
                values.add(parsed)

    collect(facts_map)
    return values


def validate_insight_numbers(
    text: str,
    *,
    facts: object = None,
) -> tuple[ValidationIssue, ...]:
    """Step 4 for insights: every number must equal a verified fact value.

    Currency-marked amounts are accepted only when they match the primary
    currency and one of the verified money facts. Percentages and
    delivery/shipping promises are always rejected.
    """

    if not isinstance(text, str) or not text:
        return ()

    facts_map = _facts_mapping(facts)
    currency: str | None = None
    if facts_map is not None:
        raw_currency = facts_map.get("primary_currency")
        if (
            isinstance(raw_currency, str)
            and _ISO_CURRENCY_RE.fullmatch(raw_currency)
        ):
            currency = raw_currency

    allowed_values = set(HARMLESS_NUMBER_WHITELIST)
    money_values: set[Decimal] = set()
    if facts_map is not None:
        allowed_values |= _collect_insight_numbers(facts_map)
        for key in _INSIGHT_MONEY_FACT_KEYS:
            parsed_money = _to_decimal(facts_map.get(key))
            if parsed_money is not None:
                money_values.add(parsed_money)

    allowed = _expand_decimal_places(allowed_values)
    money_allowed = _expand_decimal_places(money_values)
    currencies = {currency} if currency is not None else set()

    delivery_spans = [
        (match.start(), match.end())
        for match in _DELIVERY_PROMISE_RE.finditer(text)
    ]

    errors: list[ValidationIssue] = []
    for match in _number_pattern(currencies).finditer(text):
        parsed = _to_decimal(match.group("number"))
        if parsed is None:
            errors.append(
                _issue(ValidationErrorCode.NUMBER_INVALID, "output")
            )
            continue

        if match.group("percent"):
            errors.append(
                _issue(ValidationErrorCode.NUMBER_PERCENTAGE, "output")
            )
            continue

        if any(
            start <= match.start("number") < end
            for start, end in delivery_spans
        ):
            errors.append(
                _issue(ValidationErrorCode.NUMBER_NOT_ALLOWED, "output")
            )
            continue

        prefix_marker = match.group("currency")
        suffix_marker = match.group("suffix")
        if prefix_marker and suffix_marker:
            if _currency_for_marker(prefix_marker) != _currency_for_marker(
                suffix_marker
            ):
                errors.append(
                    _issue(
                        ValidationErrorCode.NUMBER_CURRENCY_MISMATCH,
                        "output",
                    )
                )
                continue
        marker = prefix_marker or suffix_marker
        if marker:
            if currency is None:
                errors.append(
                    _issue(
                        ValidationErrorCode.NUMBER_MONEY_NOT_ALLOWED,
                        "output",
                    )
                )
                continue
            if _currency_for_marker(marker) != currency.upper():
                errors.append(
                    _issue(
                        ValidationErrorCode.NUMBER_CURRENCY_MISMATCH,
                        "output",
                    )
                )
                continue
            if parsed not in money_allowed:
                errors.append(
                    _issue(
                        ValidationErrorCode.NUMBER_MONEY_NOT_ALLOWED,
                        "output",
                    )
                )
            continue
        if parsed not in allowed:
            errors.append(
                _issue(ValidationErrorCode.NUMBER_NOT_ALLOWED, "output")
            )

    return tuple(errors)


def validate_insight_output(
    raw: object,
    *,
    facts: object,
    facts_used_keys: Iterable[str],
    first_name: object = None,
    last_name: object = None,
) -> InsightValidationResult:
    """Run the G.4-style pipeline for one insight output."""

    generated, schema_errors = validate_insight_schema(raw)
    if schema_errors:
        return InsightValidationResult(
            valid=False,
            output=None,
            generated=None,
            errors=schema_errors,
        )

    assert generated is not None  # narrowed by validate_insight_schema

    issues: list[ValidationIssue] = []
    issues.extend(
        _validate_insight_supporting_facts(
            generated,
            facts=facts,
            facts_used_keys=facts_used_keys,
        )
    )

    fields: list[tuple[str, str]] = [
        ("headline", generated.headline),
        ("summary", generated.summary),
    ]
    for index, observation in enumerate(generated.observations):
        fields.append((f"observations[{index}].text", observation.text))
    for index, action in enumerate(generated.recommended_actions):
        fields.append(
            (f"recommended_actions[{index}].rationale", action.rationale)
        )

    for field, text in fields:
        issues.extend(
            _with_field(_validate_insight_placeholders(text), field)
        )
        issues.extend(
            _with_field(
                validate_insight_numbers(text, facts=facts),
                field,
            )
        )
        issues.extend(_with_field(find_forbidden_content(text), field))
        if first_name is not None or last_name is not None:
            issues.extend(
                _with_field(
                    detect_identity_leak(
                        text,
                        first_name=first_name,
                        last_name=last_name,
                    ),
                    field,
                )
            )

    issues = list(_dedupe(issues))
    if issues:
        return InsightValidationResult(
            valid=False,
            output=None,
            generated=generated,
            errors=tuple(issues),
        )

    return InsightValidationResult(
        valid=True,
        output=generated,
        generated=generated,
        errors=(),
    )


# --------------------------------------------------------------------------- #
# Step 2 - vocabulary
# --------------------------------------------------------------------------- #


def _facts_mapping(facts: object) -> dict[str, object] | None:
    """Accept mappings, Pydantic models and model-like facts objects."""

    mapping = _as_mapping(facts)
    if mapping is not None:
        return mapping

    dump = getattr(facts, "model_dump", None)
    if not callable(dump):
        return None
    dumped = dump()
    if not isinstance(dumped, Mapping):
        return None
    return {str(key): value for key, value in dumped.items()}


_KNOWN_FACT_KEYS = frozenset(
    {
        "purpose",
        "tone",
        "customer_type",
        "language",
        "order_status",
        "days_since_order",
        "item_count",
        "items",
        "issue_type",
        "refund_amount",
        "refund_state",
        "currency",
        "lifecycle_status",
        "flags",
        "risk_reason_codes",
        "net_orders",
        "days_since_last_order",
        "rfm",
        "purchased_products",
    }
)


def validate_supporting_facts(
    keys: Iterable[object],
    facts: object,
) -> tuple[ValidationIssue, ...]:
    """Check ``supporting_facts`` against the approved fact vocabulary.

    A facts mapping must be supplied. When it is, every key must be a known
    top-level fact name; unknown names are rejected even if a caller added
    them to the mapping. This keeps the vocabulary stable across purposes and
    leaves value/presence checks to the future insight validator (M8).
    """

    facts_map = _facts_mapping(facts)
    available = set(_KNOWN_FACT_KEYS) if facts_map is not None else set()
    errors: list[ValidationIssue] = []
    for key in keys:
        if not isinstance(key, str) or key not in available:
            errors.append(
                _issue(
                    ValidationErrorCode.VOCABULARY_UNKNOWN_SUPPORTING_FACT,
                    "supporting_facts",
                )
            )
    return tuple(errors)


def validate_vocabulary(
    *,
    purpose: str,
    tone: str | None = None,
    issue_type: str | None = None,
    action: str | None = None,
    facts: object = None,
    supporting_facts: Iterable[object] | None = None,
) -> tuple[ValidationIssue, ...]:
    """Step 2: enforce M1 vocabularies and facts consistency."""

    errors: list[ValidationIssue] = []

    if purpose not in PURPOSES:
        errors.append(
            _issue(ValidationErrorCode.VOCABULARY_INVALID_PURPOSE, "purpose")
        )
        return tuple(errors)

    if tone is not None and tone not in TONES:
        errors.append(
            _issue(ValidationErrorCode.VOCABULARY_INVALID_TONE, "tone")
        )

    if action is not None and action not in INSIGHT_ACTIONS:
        errors.append(
            _issue(ValidationErrorCode.VOCABULARY_INVALID_ACTION, "action")
        )

    if issue_type is not None and issue_type not in ISSUE_TYPES:
        errors.append(
            _issue(
                ValidationErrorCode.VOCABULARY_INVALID_ISSUE_TYPE,
                "issue_type",
            )
        )

    facts_map = _facts_mapping(facts)
    facts_purpose = facts_map.get("purpose") if facts_map else None
    if facts_purpose is not None and facts_purpose != purpose:
        errors.append(
            _issue(
                ValidationErrorCode.VOCABULARY_FACTS_PURPOSE_MISMATCH,
                "purpose",
            )
        )

    facts_tone = facts_map.get("tone") if facts_map else None
    if (
        tone is not None
        and isinstance(facts_tone, str)
        and facts_tone != tone
    ):
        errors.append(
            _issue(
                ValidationErrorCode.VOCABULARY_TONE_MISMATCH,
                "tone",
            )
        )

    facts_issue_type = facts_map.get("issue_type") if facts_map else None

    if purpose == PURPOSE_ORDER_ISSUE_SUPPORT:
        if issue_type is None:
            errors.append(
                _issue(
                    ValidationErrorCode.VOCABULARY_ISSUE_TYPE_REQUIRED,
                    "issue_type",
                )
            )
        elif facts_issue_type is None:
            errors.append(
                _issue(
                    ValidationErrorCode.VOCABULARY_ISSUE_TYPE_REQUIRED,
                    "issue_type",
                )
            )
        elif issue_type != facts_issue_type:
            errors.append(
                _issue(
                    ValidationErrorCode.VOCABULARY_ISSUE_TYPE_MISMATCH,
                    "issue_type",
                )
            )
    else:
        if issue_type is not None:
            errors.append(
                _issue(
                    ValidationErrorCode.VOCABULARY_ISSUE_TYPE_NOT_ALLOWED,
                    "issue_type",
                )
            )
        if facts_issue_type is not None:
            errors.append(
                _issue(
                    ValidationErrorCode.VOCABULARY_ISSUE_TYPE_NOT_ALLOWED,
                    "issue_type",
                )
            )

    if supporting_facts is not None:
        errors.extend(validate_supporting_facts(supporting_facts, facts))

    return tuple(errors)


# --------------------------------------------------------------------------- #
# Step 3 - placeholders
# --------------------------------------------------------------------------- #


def validate_placeholders(
    text: str,
    *,
    purpose: str,
) -> tuple[ValidationIssue, ...]:
    """Step 3: only approved placeholders for the purpose; no stray braces."""

    if purpose not in PURPOSES:
        return (
            _issue(
                ValidationErrorCode.VOCABULARY_INVALID_PURPOSE,
                "purpose",
            ),
        )
    if not isinstance(text, str) or not text:
        return ()

    allowed = PLACEHOLDERS_BY_PURPOSE[purpose]
    errors: list[ValidationIssue] = []
    scrubbed = text

    for match in _PLACEHOLDER_RE.finditer(text):
        token = match.group(0)
        if token == FORBIDDEN_STORE_PLACEHOLDER:
            errors.append(
                _issue(
                    ValidationErrorCode.PLACEHOLDER_STORE_NAME,
                    "output",
                )
            )
        elif token not in ALLOWED_PLACEHOLDERS:
            errors.append(
                _issue(ValidationErrorCode.PLACEHOLDER_UNKNOWN, "output")
            )
        elif token not in allowed:
            errors.append(
                _issue(
                    ValidationErrorCode.PLACEHOLDER_NOT_ALLOWED,
                    "output",
                )
            )
        scrubbed = scrubbed.replace(token, " ", 1)

    if _BRACE_RE.search(scrubbed):
        errors.append(
            _issue(ValidationErrorCode.PLACEHOLDER_STRAY_BRACE, "output")
        )

    return tuple(errors)


# --------------------------------------------------------------------------- #
# Safe substitution (backend only)
# --------------------------------------------------------------------------- #


def sanitize_substitution_value(
    value: object,
    *,
    max_length: int,
    fallback: str = "",
) -> str:
    """Make a trusted backend value safe to insert into a draft.

    Removes braces (so no template expression can be introduced), replaces
    control characters, collapses whitespace, trims and caps the length. An
    unusable value returns ``fallback``.
    """

    if not isinstance(value, str):
        return fallback
    cleaned = _C0_CONTROL_RE.sub(" ", value)
    cleaned = cleaned.replace("{", " ").replace("}", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if max_length > 0 and len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip()
    return cleaned or fallback


def substitute_placeholders(
    text: str,
    *,
    purpose: str,
    first_name: object = None,
    order_number: object = None,
) -> SubstitutionResult:
    """Replace only the placeholders approved for ``purpose``.

    The real first name never reaches Gemini; it is inserted here. Order
    numbers are inserted only for the two order-related purposes. Values are
    sanitized first and an empty first name becomes ``"there"``. Unknown or
    disallowed placeholders are left in place and reported, so the caller can
    never store unresolved template syntax silently.
    """

    if not isinstance(text, str):
        raise TypeError("text must be a string")

    if purpose not in PURPOSES:
        return SubstitutionResult(
            text=text,
            errors=(
                _issue(
                    ValidationErrorCode.SUBSTITUTION_INVALID_PURPOSE,
                    "purpose",
                ),
            ),
        )

    allowed = PLACEHOLDERS_BY_PURPOSE[purpose]
    safe_name = sanitize_substitution_value(
        first_name,
        max_length=FIRST_NAME_MAX_LENGTH,
        fallback=NAME_FALLBACK,
    )
    safe_order_number = sanitize_substitution_value(
        order_number,
        max_length=ORDER_NUMBER_MAX_LENGTH,
    )

    used_first_name = False
    used_order_number = False
    name_fallback_used = False
    errors: list[ValidationIssue] = []

    def replace(match: re.Match[str]) -> str:
        nonlocal used_first_name, used_order_number, name_fallback_used
        token = match.group(0)

        if token == PLACEHOLDER_FIRST_NAME:
            if token not in allowed:
                errors.append(
                    _issue(
                        ValidationErrorCode.PLACEHOLDER_NOT_ALLOWED,
                        "output",
                    )
                )
                return token
            used_first_name = True
            name_fallback_used = not isinstance(first_name, str) or not (
                sanitize_substitution_value(
                    first_name,
                    max_length=FIRST_NAME_MAX_LENGTH,
                )
            )
            return safe_name

        if token == PLACEHOLDER_ORDER_NUMBER:
            if token not in allowed:
                errors.append(
                    _issue(
                        ValidationErrorCode.PLACEHOLDER_NOT_ALLOWED,
                        "output",
                    )
                )
                return token
            if not safe_order_number:
                errors.append(
                    _issue(
                        ValidationErrorCode.SUBSTITUTION_ORDER_NUMBER_UNAVAILABLE,
                        "output",
                    )
                )
                return token
            used_order_number = True
            return safe_order_number

        if token == FORBIDDEN_STORE_PLACEHOLDER:
            errors.append(
                _issue(
                    ValidationErrorCode.PLACEHOLDER_STORE_NAME,
                    "output",
                )
            )
            return token

        errors.append(
            _issue(ValidationErrorCode.PLACEHOLDER_UNKNOWN, "output")
        )
        return token

    replaced = _PLACEHOLDER_RE.sub(replace, text)
    return SubstitutionResult(
        text=replaced,
        used_first_name=used_first_name,
        used_order_number=used_order_number,
        name_fallback_used=name_fallback_used,
        errors=tuple(errors),
    )


# --------------------------------------------------------------------------- #
# Step 6 - identity leak detection
# --------------------------------------------------------------------------- #


def _identity_tokens(*names: object) -> tuple[str, ...]:
    tokens: set[str] = set()
    for name in names:
        if not isinstance(name, str):
            continue
        for token in _NAME_TOKEN_RE.findall(name):
            if token.isdigit():
                continue
            folded = token.casefold()
            if len(folded) < 2 or folded in _STORE_IDENTITY_TOKENS:
                continue
            tokens.add(folded)
    return tuple(sorted(tokens))


def _identity_names_from_facts(facts: object) -> tuple[str, ...]:
    """Defensive identity values from an untyped facts mapping.

    Approved M4 facts never carry these keys. Supporting them here means a
    caller that bypasses the typed models still cannot let the model echo a
    customer name that only appeared in facts.
    """

    facts_map = _facts_mapping(facts)
    if facts_map is None:
        return ()
    names: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, Mapping):
            for key, value in node.items():
                if str(key).casefold() in _IDENTITY_FACT_KEYS:
                    if isinstance(value, str) and value.strip():
                        names.append(value)
                    continue
                walk(value)
        elif isinstance(node, (list, tuple, set, frozenset)):
            for child in node:
                walk(child)

    walk(facts_map)
    return tuple(names)


def detect_identity_leak(
    text: str,
    *,
    first_name: object = None,
    last_name: object = None,
    extra_names: Iterable[object] = (),
) -> tuple[ValidationIssue, ...]:
    """Step 6: reject real name tokens in the raw generated output.

    Approved placeholders are removed first, so the literal
    ``{{first_name}}`` never trips the check. ``extra_names`` carries the
    defensive identity values extracted from facts. Error details never
    include the customer value.
    """

    if not isinstance(text, str) or not text:
        return ()

    scrubbed = text.replace(PLACEHOLDER_FIRST_NAME, " ")
    scrubbed = scrubbed.replace(PLACEHOLDER_ORDER_NUMBER, " ")

    for token in _identity_tokens(first_name, last_name, *extra_names):
        pattern = r"(?<!\w)" + re.escape(token) + r"(?!\w)"
        if re.search(pattern, scrubbed, re.IGNORECASE):
            return (_issue(ValidationErrorCode.IDENTITY_LEAK, "output"),)
    return ()


# --------------------------------------------------------------------------- #
# Step 4 - numbers
# --------------------------------------------------------------------------- #

_PLAIN_NUMBER_PATTERN = r"-?\d+(?:,\d{2,3})*(?:\.\d+)?"
_PLAIN_NUMBER_RE = re.compile(_PLAIN_NUMBER_PATTERN)
_ISO_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

#: Delivery/shipping durations are never verified facts. A number is rejected
#: even when the same value happens to exist in an unrelated fact field (for
#: example ``item_count``), so the draft cannot promise a delivery time.
_DELIVERY_PROMISE_RE = re.compile(
    r"\b(?:arriv(?:al|e|es|ing)|"
    r"deliver(?:y|ed|ies|ing|s)?|"
    r"ship(?:s|ped|ping)?|"
    r"dispatch(?:ed|ing)?)\b"
    r"[^.!?\n]{0,60}?\b(?:in|within)\s+"
    rf"{_PLAIN_NUMBER_PATTERN}\s*"
    r"(?:hours?|days?|weeks?|months?)\b",
    re.IGNORECASE,
)


def _currency_alternation(currencies: Iterable[str]) -> str:
    tokens = set(CURRENCY_TOKENS) | set(_EXTRA_CURRENCY_SYMBOLS)
    tokens |= _DETECTABLE_CURRENCY_CODES
    tokens |= {currency for currency in currencies if currency}
    ordered = sorted(tokens, key=lambda token: (-len(token), token))
    return "|".join(re.escape(token) for token in ordered if token)


def _number_pattern(currencies: Iterable[str]) -> re.Pattern[str]:
    currency = _currency_alternation(currencies)
    return re.compile(
        rf"(?:(?<![A-Za-z])(?P<currency>{currency})(?![A-Za-z])\s*)?"
        rf"(?P<number>{_PLAIN_NUMBER_PATTERN})"
        rf"(?P<percent>\s*(?:%|percent\b|per\s+cent\b))?"
        rf"(?:\s*(?P<suffix>{currency})(?![A-Za-z]))?",
        re.IGNORECASE,
    )


def _to_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return None
        try:
            return Decimal(text)
        except InvalidOperation:
            return None
    return None


def _expand_decimal_places(
    values: Iterable[Decimal],
) -> frozenset[Decimal]:
    """Allow a fact at its exact value and at 0, 1 and 2 decimal places."""

    allowed: set[Decimal] = set()
    for value in values:
        allowed.add(value)
        for places in ALLOWED_DECIMAL_PLACES:
            quantum = Decimal(1).scaleb(-places)
            try:
                allowed.add(value.quantize(quantum, rounding=ROUND_HALF_UP))
            except InvalidOperation:
                continue
    return frozenset(allowed)


def _numbers_in_text(text: str) -> set[Decimal]:
    values: set[Decimal] = set()
    for match in _PLAIN_NUMBER_RE.finditer(text):
        parsed = _to_decimal(match.group(0))
        if parsed is not None:
            values.add(parsed)
    return values


def _numbers_from_value(value: object) -> set[Decimal]:
    if isinstance(value, str):
        return _numbers_in_text(value)
    parsed = _to_decimal(value)
    return {parsed} if parsed is not None else set()


#: Only these fact fields may authorize a number in generated text. An
#: unrelated field (for example ``net_orders`` in an order draft, or
#: ``days_since_order`` in a win-back draft) must never make a claim appear
#: verified.
_FACT_NUMBER_KEYS_BY_PURPOSE = {
    PURPOSE_ORDER_FOLLOW_UP: frozenset(
        {
            "days_since_order",
            "item_count",
            "items",
        }
    ),
    PURPOSE_ORDER_ISSUE_SUPPORT: frozenset(
        {
            "days_since_order",
            "item_count",
            "items",
            "refund_amount",
        }
    ),
    PURPOSE_WIN_BACK: frozenset(
        {
            "net_orders",
            "days_since_last_order",
            "rfm",
            "purchased_products",
        }
    ),
}


def _collect_fact_numbers(facts: object, *, purpose: str) -> set[Decimal]:
    """Return numbers from facts that are relevant to ``purpose``.

    Nested product/item names and their verified counts are included because
    quoting a verified name is not fabrication. Refund money is included only
    for the ``refund_status`` issue type, where the facts model permits it.
    """

    facts_map = _facts_mapping(facts)
    if facts_map is None:
        return set()

    keys = _FACT_NUMBER_KEYS_BY_PURPOSE.get(purpose)
    if not keys:
        return set()
    if (
        purpose == PURPOSE_ORDER_ISSUE_SUPPORT
        and facts_map.get("issue_type") != ISSUE_TYPE_REFUND_STATUS
    ):
        keys = keys - {"refund_amount"}

    values: set[Decimal] = set()

    def collect(node: object) -> None:
        if isinstance(node, Mapping):
            for child in node.values():
                collect(child)
        elif isinstance(node, (list, tuple, set, frozenset)):
            for child in node:
                collect(child)
        elif isinstance(node, str):
            values.update(_numbers_in_text(node))
        elif not isinstance(node, bool):
            parsed = _to_decimal(node)
            if parsed is not None:
                values.add(parsed)

    def nested(node: object, field: str) -> object:
        if isinstance(node, Mapping):
            return node.get(field)
        return getattr(node, field, None)

    def collect_names(raw: object) -> None:
        if not isinstance(raw, (list, tuple)):
            return
        for item in raw:
            collect(nested(item, "name"))

    for key in keys:
        if key not in facts_map:
            continue
        value = facts_map[key]
        if key == "items":
            collect_names(value)
        elif key == "purchased_products":
            collect_names(value)
            if isinstance(value, (list, tuple)):
                for product in value:
                    collect(nested(product, "units"))
        elif key == "rfm":
            for field in ("recency", "frequency", "monetary", "total"):
                collect(nested(value, field))
        else:
            collect(value)
    return values


def _money_facts(
    facts: Mapping[str, object] | None,
) -> tuple[Decimal | None, str | None]:
    """Return the only verified money fact that may appear in a draft."""

    if not facts:
        return None, None
    if facts.get("purpose") != PURPOSE_ORDER_ISSUE_SUPPORT:
        return None, None
    if facts.get("issue_type") != ISSUE_TYPE_REFUND_STATUS:
        return None, None

    amount = _to_decimal(facts.get("refund_amount"))
    if amount is None:
        return None, None
    currency = facts.get("currency")
    if isinstance(currency, str) and _ISO_CURRENCY_RE.fullmatch(currency):
        return amount, currency
    return amount, None


def _currency_for_marker(marker: str) -> str:
    text = marker.strip()
    if text in _SYMBOL_CURRENCIES:
        return _SYMBOL_CURRENCIES[text]
    upper = text.upper().rstrip(".")
    if upper == "RS":
        return "INR"
    return upper


def validate_numbers(
    text: str,
    *,
    purpose: str,
    facts: object = None,
    extra_allowed_values: Iterable[object] = (),
) -> tuple[ValidationIssue, ...]:
    """Step 4: every number must equal a verified fact value.

    Currency-marked numbers are accepted only for an ``order_issue_support``
    draft with ``issue_type="refund_status"`` and only when both the amount and
    the currency match the refund facts. Percentages are always rejected
    because no M4 fact is a percentage. Numbers inside product/item names in
    the facts are allowed, since quoting a verified name is not fabrication.
    """

    if purpose not in PURPOSES:
        return (
            _issue(
                ValidationErrorCode.VOCABULARY_INVALID_PURPOSE,
                "purpose",
            ),
        )
    if not isinstance(text, str) or not text:
        return ()

    facts_map = _facts_mapping(facts)
    refund_amount, refund_currency = _money_facts(facts_map)

    currencies: set[str] = set()
    if refund_currency is not None:
        currencies.add(refund_currency)

    allowed_values = set(HARMLESS_NUMBER_WHITELIST)
    allowed_values |= _collect_fact_numbers(facts_map, purpose=purpose)
    for extra in extra_allowed_values:
        allowed_values |= _numbers_from_value(extra)
    allowed = _expand_decimal_places(allowed_values)
    money_allowed = (
        _expand_decimal_places({refund_amount})
        if refund_amount is not None
        else frozenset()
    )

    # A delivery/shipping duration is never a verified fact, so a number that
    # appears inside such a promise is rejected even when the same value is an
    # unrelated fact (for example ``item_count``).
    delivery_spans = [
        (match.start(), match.end())
        for match in _DELIVERY_PROMISE_RE.finditer(text)
    ]

    errors: list[ValidationIssue] = []
    for match in _number_pattern(currencies).finditer(text):
        parsed = _to_decimal(match.group("number"))
        if parsed is None:
            errors.append(
                _issue(ValidationErrorCode.NUMBER_INVALID, "output")
            )
            continue

        if match.group("percent"):
            errors.append(
                _issue(ValidationErrorCode.NUMBER_PERCENTAGE, "output")
            )
            continue

        if any(
            start <= match.start("number") < end
            for start, end in delivery_spans
        ):
            errors.append(
                _issue(ValidationErrorCode.NUMBER_NOT_ALLOWED, "output")
            )
            continue

        prefix_marker = match.group("currency")
        suffix_marker = match.group("suffix")
        if prefix_marker and suffix_marker:
            if _currency_for_marker(prefix_marker) != _currency_for_marker(
                suffix_marker
            ):
                errors.append(
                    _issue(
                        ValidationErrorCode.NUMBER_CURRENCY_MISMATCH,
                        "output",
                    )
                )
                continue
        marker = prefix_marker or suffix_marker
        if marker:
            if refund_amount is None or refund_currency is None:
                errors.append(
                    _issue(
                        ValidationErrorCode.NUMBER_MONEY_NOT_ALLOWED,
                        "output",
                    )
                )
                continue
            if _currency_for_marker(marker) != refund_currency.upper():
                errors.append(
                    _issue(
                        ValidationErrorCode.NUMBER_CURRENCY_MISMATCH,
                        "output",
                    )
                )
                continue
            if parsed not in money_allowed:
                errors.append(
                    _issue(
                        ValidationErrorCode.NUMBER_MONEY_NOT_ALLOWED,
                        "output",
                    )
                )
                continue
        elif parsed not in allowed:
            errors.append(
                _issue(ValidationErrorCode.NUMBER_NOT_ALLOWED, "output")
            )

    return tuple(errors)


# --------------------------------------------------------------------------- #
# Step 5 - forbidden content
# --------------------------------------------------------------------------- #

_PII_CODE_BY_LABEL = {
    "email": ValidationErrorCode.FORBIDDEN_EMAIL,
    "phone": ValidationErrorCode.FORBIDDEN_PHONE,
    "uuid": ValidationErrorCode.FORBIDDEN_IDENTIFIER,
}


def _contains_term(text: str, term: str) -> bool:
    folded = text.casefold()
    lowered = term.casefold()
    if any(character in lowered for character in (" ", "%", "'")):
        prefix = r"(?<!\w)" if (lowered[0].isalnum() or lowered[0] == "_") else ""
        suffix = (
            r"(?!\w)"
            if (lowered[-1].isalnum() or lowered[-1] == "_")
            else ""
        )
        body = re.escape(lowered).replace(r"\ ", r"\s+")
        return re.search(prefix + body + suffix, folded) is not None
    return lowered in folded


def find_forbidden_content(
    text: str,
) -> tuple[ValidationIssue, ...]:
    """Step 5: reject URLs, PII, commercial claims, meta-AI text and controls.

    Email/phone/UUID detection is delegated to the M4 redaction scanner so the
    two milestones cannot drift apart. Order-number-like strings are left to
    the number stage, which compares them against verified facts.
    """

    if not isinstance(text, str) or not text:
        return ()

    errors: list[ValidationIssue] = []

    if _URL_RE.search(text):
        errors.append(
            _issue(ValidationErrorCode.FORBIDDEN_URL, "output")
        )

    for label in scan_text_for_pii(text):
        code = _PII_CODE_BY_LABEL.get(label)
        if code is not None:
            errors.append(_issue(code, "output"))

    for term in FORBIDDEN_COMMERCIAL_TERMS:
        if _contains_term(text, term):
            errors.append(
                _issue(
                    ValidationErrorCode.FORBIDDEN_COMMERCIAL_TERM,
                    "output",
                )
            )
            break

    for phrase in FORBIDDEN_META_PHRASES:
        if _contains_term(text, phrase):
            errors.append(
                _issue(
                    ValidationErrorCode.FORBIDDEN_META_PHRASE,
                    "output",
                )
            )
            break

    if _C0_CONTROL_RE.search(text):
        errors.append(
            _issue(
                ValidationErrorCode.FORBIDDEN_CONTROL_CHARACTER,
                "output",
            )
        )

    return tuple(errors)


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def _with_field(
    issues: Iterable[ValidationIssue],
    field: str,
) -> tuple[ValidationIssue, ...]:
    return tuple(ValidationIssue(code=issue.code, field=field) for issue in issues)


def _dedupe(
    issues: Iterable[ValidationIssue],
) -> tuple[ValidationIssue, ...]:
    seen: set[tuple[str, str]] = set()
    ordered: list[ValidationIssue] = []
    for issue in issues:
        key = (issue.code.value, issue.field)
        if key in seen:
            continue
        seen.add(key)
        ordered.append(issue)
    return tuple(ordered)


def _substitution_values(
    *,
    purpose: str,
    first_name: object,
    order_number: object,
) -> tuple[str, ...]:
    name = sanitize_substitution_value(
        first_name,
        max_length=FIRST_NAME_MAX_LENGTH,
        fallback=NAME_FALLBACK,
    )
    values = [name]
    if PLACEHOLDER_ORDER_NUMBER in PLACEHOLDERS_BY_PURPOSE[purpose]:
        order = sanitize_substitution_value(
            order_number,
            max_length=ORDER_NUMBER_MAX_LENGTH,
        )
        if order:
            values.append(order)
    return tuple(value for value in values if value)


def _mask_values(text: str, values: Iterable[str]) -> str:
    masked = text
    for value in sorted(values, key=len, reverse=True):
        if not value:
            continue
        masked = re.sub(re.escape(value), " ", masked, flags=re.IGNORECASE)
    return masked


def validate_draft_output(
    raw: object,
    *,
    purpose: str,
    facts: object,
    tone: str | None = None,
    issue_type: str | None = None,
    action: str | None = None,
    first_name: object = None,
    last_name: object = None,
    order_number: object = None,
    supporting_facts: Iterable[object] | None = None,
    substitute: bool = True,
    check_identity: bool = True,
) -> DraftValidationResult:
    """Run the G.4 pipeline and return a typed, deterministic result.

    ``raw`` may be a :class:`DraftOutput`, another Pydantic model, or a
    mapping (for example, parsed Gemini JSON). The real name and order number
    are used only on the server: they are never part of ``facts``.

    With ``substitute=True`` (the default for M6) a valid result carries the
    final, placeholder-free draft in ``output``. With ``substitute=False`` the
    result stops after the pre-substitution checks and ``output`` still
    contains the approved placeholders.

    Step 6 (identity leak) is a check on the *original Gemini output*. The
    deterministic templates contain no identity and pass
    ``check_identity=False``; the raw generated text is still available as
    ``generated`` for the caller to inspect.
    """

    generated, schema_errors = validate_schema(raw)
    if schema_errors:
        return DraftValidationResult(
            valid=False,
            output=None,
            generated=None,
            errors=schema_errors,
        )

    vocabulary_errors = validate_vocabulary(
        purpose=purpose,
        tone=tone,
        issue_type=issue_type,
        action=action,
        facts=facts,
        supporting_facts=supporting_facts,
    )
    if vocabulary_errors:
        return DraftValidationResult(
            valid=False,
            output=None,
            generated=generated,
            errors=vocabulary_errors,
        )

    assert generated is not None  # narrowed by validate_schema above

    facts_identity_names = (
        _identity_names_from_facts(facts) if check_identity else ()
    )

    issues: list[ValidationIssue] = []
    for field in _DRAFT_FIELDS:
        text = getattr(generated, field)
        issues.extend(
            _with_field(
                validate_placeholders(text, purpose=purpose),
                field,
            )
        )
        issues.extend(
            _with_field(
                validate_numbers(
                    text,
                    purpose=purpose,
                    facts=facts,
                ),
                field,
            )
        )
        issues.extend(_with_field(find_forbidden_content(text), field))
        if check_identity:
            issues.extend(
                _with_field(
                    detect_identity_leak(
                        text,
                        first_name=first_name,
                        last_name=last_name,
                        extra_names=facts_identity_names,
                    ),
                    field,
                )
            )

    issues = list(_dedupe(issues))
    if issues:
        return DraftValidationResult(
            valid=False,
            output=None,
            generated=generated,
            errors=tuple(issues),
        )

    if not substitute:
        return DraftValidationResult(
            valid=True,
            output=generated,
            generated=generated,
            errors=(),
            substituted=False,
        )

    substituted_fields: dict[str, str] = {}
    substitution_errors: list[ValidationIssue] = []
    for field in _DRAFT_FIELDS:
        result = substitute_placeholders(
            getattr(generated, field),
            purpose=purpose,
            first_name=first_name,
            order_number=order_number,
        )
        substituted_fields[field] = result.text
        substitution_errors.extend(_with_field(result.errors, field))

    final, final_schema_errors = validate_schema(substituted_fields)
    issues = list(substitution_errors)
    issues.extend(final_schema_errors)
    if final is None:
        return DraftValidationResult(
            valid=False,
            output=None,
            generated=generated,
            errors=_dedupe(issues),
        )

    trusted_values = _substitution_values(
        purpose=purpose,
        first_name=first_name,
        order_number=order_number,
    )
    for field in _DRAFT_FIELDS:
        text = getattr(final, field)
        issues.extend(
            _with_field(
                validate_placeholders(text, purpose=purpose),
                field,
            )
        )
        issues.extend(
            _with_field(
                validate_numbers(
                    text,
                    purpose=purpose,
                    facts=facts,
                    extra_allowed_values=trusted_values,
                ),
                field,
            )
        )
        issues.extend(
            _with_field(
                find_forbidden_content(_mask_values(text, trusted_values)),
                field,
            )
        )

    issues = list(_dedupe(issues))
    if issues:
        return DraftValidationResult(
            valid=False,
            output=None,
            generated=generated,
            errors=tuple(issues),
            substituted=True,
        )

    return DraftValidationResult(
        valid=True,
        output=final,
        generated=generated,
        errors=(),
        substituted=True,
    )
