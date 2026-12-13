"""Deterministic draft fallback templates (AI Phase 3, M5).

When Gemini output fails validation after one repair, M6 uses one of these
templates instead. They are pure functions of verified facts: no clock, no
database, no Gemini and no randomness. They never invent a date, amount,
discount, offer, delivery time or refund promise.

The templates use the same approved placeholders as Gemini (only
``{{first_name}}`` and, for order purposes, ``{{order_number}}``). They are
validated and substituted by :mod:`app.services.ai.validation`, so the final
output is schema-valid, placeholder-free and safe to store.

Store identity is the fixed generic wording ``"The team"``; there is no store
name and no ``{{store_name}}`` placeholder.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import cast

from app.services.ai.communication_rules import (
    DEFAULT_TONE,
    INSIGHT_ACTION_DRAFT_WIN_BACK,
    INSIGHT_ACTION_MONITOR,
    INSIGHT_ACTION_NO_ACTION,
    ISSUE_TYPE_DELIVERY_DELAY,
    ISSUE_TYPE_GENERAL_UPDATE,
    ISSUE_TYPE_ITEM_ISSUE,
    ISSUE_TYPE_REFUND_STATUS,
    ORDER_STATUS_COMPLETED,
    ORDER_STATUS_ON_HOLD,
    ORDER_STATUS_PROCESSING,
    PLACEHOLDER_FIRST_NAME,
    PLACEHOLDER_ORDER_NUMBER,
    PRODUCT_NAME_MAX_LENGTH,
    PURPOSE_ORDER_FOLLOW_UP,
    PURPOSE_ORDER_ISSUE_SUPPORT,
    PURPOSE_WIN_BACK,
    PURPOSES,
    STORE_IDENTITY,
    TONES,
)
from app.services.ai.validation import (
    ORDER_NUMBER_MAX_LENGTH,
    DraftValidationResult,
    InsightValidationResult,
    ValidationErrorCode,
    find_forbidden_content,
    sanitize_substitution_value,
    validate_draft_output,
    validate_insight_output,
)

__all__ = [
    "FallbackTemplateError",
    "build_fallback_draft",
    "build_fallback_insight",
]

_MAX_TEMPLATE_NAMES = 3

_STATUS_WORDING = {
    ORDER_STATUS_PROCESSING: "processing",
    ORDER_STATUS_COMPLETED: "completed",
    ORDER_STATUS_ON_HOLD: "on hold",
}

_UNKNOWN_ORDER_STATUS_PHRASE = "The latest order status is being reviewed."

_REFUND_STATE_WORDING = {
    "full": "full refund",
    "partial": "partial refund",
}


class FallbackTemplateError(ValueError):
    """A deterministic template unexpectedly failed the validation pipeline.

    The message is generic. ``error_codes`` carries the stable validation
    codes for diagnostics without any customer value or generated text.
    """

    def __init__(self, error_codes: Iterable[str] = ()) -> None:
        self.error_codes = tuple(error_codes)
        super().__init__("deterministic fallback template failed validation")


def _facts_map(facts: object) -> dict[str, object]:
    if isinstance(facts, Mapping):
        return {str(key): value for key, value in facts.items()}
    dump = getattr(facts, "model_dump", None)
    if callable(dump):
        dumped = dump()
        if isinstance(dumped, dict):
            return cast(dict[str, object], dumped)
    raise FallbackTemplateError((ValidationErrorCode.SCHEMA_INVALID.value,))


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    return None


def _as_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            return Decimal(value)
        except ArithmeticError:
            return None
    return None


def _plural(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def _template_safe_names(values: object) -> tuple[str, ...]:
    """Keep verified names that cannot trip the content validators.

    Product names are already sanitized by M4. This second filter protects the
    fallback itself: a name containing a commercial term, a percentage, a
    currency marker or a forbidden pattern would make the deterministic text
    fail validation, so it is omitted instead.
    """

    if not isinstance(values, (list, tuple)):
        return ()

    names: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        name = value.strip()
        if not name or len(name) > PRODUCT_NAME_MAX_LENGTH:
            continue
        key = name.casefold()
        if key in seen:
            continue
        if any(
            character in name
            for character in (
                "{",
                "}",
                "%",
                "$",
                "\u20b9",
                "\u20ac",
                "\u00a3",
                "\u00a5",
            )
        ):
            continue
        if find_forbidden_content(name):
            continue
        seen.add(key)
        names.append(name)
    return tuple(names[:_MAX_TEMPLATE_NAMES])


def _item_names(facts: Mapping[str, object]) -> tuple[str, ...]:
    raw_items = facts.get("items")
    if not isinstance(raw_items, (list, tuple)):
        return ()
    names = []
    for item in raw_items:
        if isinstance(item, Mapping):
            names.append(item.get("name"))
        else:
            names.append(getattr(item, "name", None))
    return _template_safe_names(names)


def _purchased_names(facts: Mapping[str, object]) -> tuple[str, ...]:
    raw_items = facts.get("purchased_products")
    if not isinstance(raw_items, (list, tuple)):
        return ()
    names = []
    for item in raw_items:
        if isinstance(item, Mapping):
            names.append(item.get("name"))
        else:
            names.append(getattr(item, "name", None))
    return _template_safe_names(names)


def _join_names(names: tuple[str, ...]) -> str:
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def _status_phrase(facts: Mapping[str, object]) -> str:
    status = facts.get("order_status")
    if not isinstance(status, str):
        return ""
    wording = _STATUS_WORDING.get(status)
    if wording is None:
        return _UNKNOWN_ORDER_STATUS_PHRASE
    return f"The current status is {wording}."


def _order_age_phrase(facts: Mapping[str, object]) -> str:
    days = _as_int(facts.get("days_since_order"))
    if days is None or days <= 0:
        return ""
    return f"It has been {_plural(days, 'day', 'days')} since you placed it."


def _last_order_phrase(facts: Mapping[str, object]) -> str:
    days = _as_int(facts.get("days_since_last_order"))
    if days is None or days <= 0:
        return ""
    return f"It has been {_plural(days, 'day', 'days')} since your last order."


def _item_count_phrase(facts: Mapping[str, object]) -> str:
    count = _as_int(facts.get("item_count"))
    if count is None or count <= 0:
        return ""
    return f"The order includes {_plural(count, 'item', 'items')}."


def _order_contents_phrase(facts: Mapping[str, object]) -> str:
    names = _join_names(_item_names(facts))
    count = _as_int(facts.get("item_count"))
    if names and count is not None and count > 0:
        return (
            f"The order includes {_plural(count, 'item', 'items')}, "
            f"including {names}."
        )
    if names:
        return f"The order includes {names}."
    return _item_count_phrase(facts)


def _refund_phrase(facts: Mapping[str, object]) -> str:
    state = facts.get("refund_state")
    if state == "none":
        return "No refund has been recorded for this order yet."
    wording = _REFUND_STATE_WORDING.get(cast(str, state))
    if wording is None:
        return ""
    amount = _as_decimal(facts.get("refund_amount"))
    currency = facts.get("currency")
    if amount is None or not isinstance(currency, str):
        return ""
    return (
        f"A {wording} of {currency} {amount:.2f} has been recorded "
        "for this order."
    )


def _issue_phrase(facts: Mapping[str, object]) -> str:
    issue_type = facts.get("issue_type")
    if issue_type == ISSUE_TYPE_DELIVERY_DELAY:
        return (
            "We are sorry that delivery is taking longer than expected. "
            "We are looking into it and will share an update when we can."
        )
    if issue_type == ISSUE_TYPE_ITEM_ISSUE:
        return (
            "We are sorry to hear that an item in your order is not as "
            "expected. We are reviewing the details you shared."
        )
    if issue_type == ISSUE_TYPE_REFUND_STATUS:
        return _refund_phrase(facts)
    if issue_type == ISSUE_TYPE_GENERAL_UPDATE:
        return (
            "We wanted to share a quick update about your order and let you "
            "know we are still working on it."
        )
    return ""


def _order_number_available(order_number: object) -> bool:
    return bool(
        sanitize_substitution_value(
            order_number,
            max_length=ORDER_NUMBER_MAX_LENGTH,
        )
    )


def _order_follow_up_template(
    facts: Mapping[str, object],
    *,
    order_number: object,
) -> dict[str, str]:
    subject = (
        f"Checking in on your order {PLACEHOLDER_ORDER_NUMBER}"
        if _order_number_available(order_number)
        else "Checking in on your recent order"
    )

    lines = [
        f"Hi {PLACEHOLDER_FIRST_NAME},",
        "",
        "We wanted to check in on your recent order.",
    ]
    status = _status_phrase(facts)
    if status:
        lines.append(status)
    age = _order_age_phrase(facts)
    if age:
        lines.append(age)
    contents = _order_contents_phrase(facts)
    if contents:
        lines.append(contents)
    lines.extend(
        [
            "If you have any questions, just reply to this email.",
            "",
            "Best regards,",
            STORE_IDENTITY,
        ]
    )

    return {
        "subject": subject,
        "body": "\n".join(lines),
        "rationale": (
            "Deterministic fallback for order follow-up using verified "
            "order facts."
        ),
    }


def _order_issue_support_template(
    facts: Mapping[str, object],
    *,
    order_number: object,
) -> dict[str, str]:
    subject = (
        f"Support with your order {PLACEHOLDER_ORDER_NUMBER}"
        if _order_number_available(order_number)
        else "Support with your recent order"
    )

    lines = [
        f"Hi {PLACEHOLDER_FIRST_NAME},",
        "",
        "Thank you for reaching out about your order.",
    ]
    status = _status_phrase(facts)
    if status:
        lines.append(status)
    age = _order_age_phrase(facts)
    if age:
        lines.append(age)
    issue = _issue_phrase(facts)
    if issue:
        lines.append(issue)
    contents = _order_contents_phrase(facts)
    if contents:
        lines.append(contents)
    lines.extend(
        [
            "If you need anything else, just reply to this email.",
            "",
            "Best regards,",
            STORE_IDENTITY,
        ]
    )

    return {
        "subject": subject,
        "body": "\n".join(lines),
        "rationale": (
            "Deterministic fallback for order issue support using verified "
            "order facts."
        ),
    }


def _win_back_template(
    facts: Mapping[str, object],
) -> dict[str, str]:
    subject = f"We would love to see you again, {PLACEHOLDER_FIRST_NAME}"

    lines = [
        f"Hi {PLACEHOLDER_FIRST_NAME},",
        "",
        "We have not seen you in a while and wanted to check in.",
    ]
    net_orders = _as_int(facts.get("net_orders"))
    if net_orders is not None and net_orders > 0:
        lines.append(
            f"You have placed {_plural(net_orders, 'order', 'orders')} "
            "with us so far."
        )
    age = _last_order_phrase(facts)
    if age:
        lines.append(age)
    names = _join_names(_purchased_names(facts))
    if names:
        lines.append(
            f"We would be glad to help you with items such as {names}."
        )
    lines.extend(
        [
            "Whenever you are ready, we are here to help. Just reply to "
            "this email if you have any questions.",
            "",
            "Best regards,",
            STORE_IDENTITY,
        ]
    )

    return {
        "subject": subject,
        "body": "\n".join(lines),
        "rationale": (
            "Deterministic fallback for win-back using verified customer "
            "facts."
        ),
    }


def build_fallback_draft(
    *,
    purpose: str,
    facts: object,
    first_name: object = None,
    order_number: object = None,
) -> DraftValidationResult:
    """Build and validate the deterministic fallback for ``purpose``.

    The returned result is always valid; if a template ever fails the shared
    pipeline, :class:`FallbackTemplateError` is raised with the stable error
    codes. The final ``output`` contains the real first name (or ``"there"``)
    and, for order purposes, the real order number, with no placeholders.
    """

    if purpose not in PURPOSES:
        raise FallbackTemplateError(
            (ValidationErrorCode.VOCABULARY_INVALID_PURPOSE.value,)
        )

    facts_map = _facts_map(facts)
    tone = facts_map.get("tone")
    if not isinstance(tone, str) or tone not in TONES:
        tone = DEFAULT_TONE

    issue_type: str | None = None
    if purpose == PURPOSE_ORDER_ISSUE_SUPPORT:
        raw_issue = facts_map.get("issue_type")
        issue_type = raw_issue if isinstance(raw_issue, str) else None

    if purpose == PURPOSE_ORDER_FOLLOW_UP:
        raw = _order_follow_up_template(
            facts_map,
            order_number=order_number,
        )
    elif purpose == PURPOSE_ORDER_ISSUE_SUPPORT:
        raw = _order_issue_support_template(
            facts_map,
            order_number=order_number,
        )
    elif purpose == PURPOSE_WIN_BACK:
        raw = _win_back_template(facts_map)
    else:  # pragma: no cover - guarded by the purpose check above
        raise FallbackTemplateError(
            (ValidationErrorCode.VOCABULARY_INVALID_PURPOSE.value,)
        )

    result = validate_draft_output(
        raw,
        purpose=purpose,
        facts=facts,
        tone=tone,
        issue_type=issue_type,
        first_name=first_name,
        last_name=None,
        order_number=order_number,
        check_identity=False,
    )
    if not result.valid or result.output is None:
        raise FallbackTemplateError(result.error_codes)
    return result


# --------------------------------------------------------------------------- #
# M8 deterministic customer insight
# --------------------------------------------------------------------------- #


def _string_items(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(
        item for item in value if isinstance(item, str) and item
    )


def _insight_facts_map(facts: object) -> dict[str, object]:
    return _facts_map(facts)


def build_fallback_insight(
    *,
    facts: object,
    facts_used_keys: Iterable[str],
) -> InsightValidationResult:
    """Build and validate the deterministic insight fallback.

    The narrative uses only verified profile facts. Money is deliberately
    omitted because the fallback text is generated without formatting the
    primary currency; counts and relative recency are enough to be honest.
    """

    facts_map = _insight_facts_map(facts)
    lifecycle = facts_map.get("lifecycle_status")
    lifecycle_text = (
        lifecycle if isinstance(lifecycle, str) else "unknown"
    )
    flags = _string_items(facts_map.get("flags"))
    net_orders = _as_int(facts_map.get("net_orders"))
    days = _as_int(facts_map.get("days_since_last_order"))
    rfm = facts_map.get("rfm")

    at_risk = "at_risk" in flags
    inactive = lifecycle_text == "inactive"
    no_purchase = lifecycle_text == "no_purchase"
    no_net_value = lifecycle_text == "no_net_value"

    if inactive or at_risk:
        headline = "Customer needs attention"
        if inactive and days is not None:
            summary = f"The customer has not ordered for {days} days."
        elif at_risk:
            summary = "The customer shows at-risk signals in the current profile."
        else:
            summary = "The customer is currently inactive."
        action = INSIGHT_ACTION_DRAFT_WIN_BACK
        rationale = "The customer is inactive or at risk."
    elif no_purchase:
        headline = "No purchase history"
        summary = "This customer has no recorded purchase history."
        action = INSIGHT_ACTION_NO_ACTION
        rationale = "There is no purchase history to act on."
    elif no_net_value:
        headline = "No net value"
        summary = "The customer has no net revenue after refunds."
        action = INSIGHT_ACTION_NO_ACTION
        rationale = "There is no net revenue to act on."
    else:
        headline = "Customer is active"
        summary = "The customer has ordered recently."
        action = INSIGHT_ACTION_MONITOR
        rationale = "Continue monitoring the customer."

    observations: list[dict[str, object]] = [
        {
            "text": f"Lifecycle status: {lifecycle_text}.",
            "supporting_facts": ["lifecycle_status"],
        }
    ]
    if net_orders is not None:
        observations.append(
            {
                "text": f"Net orders: {net_orders}.",
                "supporting_facts": ["net_orders"],
            }
        )
    if days is not None:
        observations.append(
            {
                "text": f"Days since the last order: {days}.",
                "supporting_facts": ["days_since_last_order"],
            }
        )
    if flags:
        observations.append(
            {
                "text": f"Customer flags: {', '.join(flags)}.",
                "supporting_facts": ["flags"],
            }
        )
    if isinstance(rfm, Mapping):
        recency = _as_int(rfm.get("recency"))
        frequency = _as_int(rfm.get("frequency"))
        monetary = _as_int(rfm.get("monetary"))
        if None not in (recency, frequency, monetary):
            observations.append(
                {
                    "text": (
                        f"RFM scores: R{recency}F{frequency}M{monetary}."
                    ),
                    "supporting_facts": ["rfm"],
                }
            )

    raw = {
        "headline": headline,
        "summary": summary,
        "observations": observations[:4],
        "recommended_actions": [
            {"action": action, "rationale": rationale}
        ],
    }

    result = validate_insight_output(
        raw,
        facts=facts,
        facts_used_keys=facts_used_keys,
    )
    if not result.valid or result.output is None:
        raise FallbackTemplateError(result.error_codes)
    return result
