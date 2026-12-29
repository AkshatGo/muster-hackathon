"""Amendment cards: ask only about the difference.

A card exists for one reason -- an action no signed line allows -- and it shows only
what is new. Everything here defends the reviewer rather than the system: record facts
first, untrusted text quoted and labelled, the requester cannot approve, high value
needs two people, silence is a rejection, and a flood collapses into one card.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import Field

from muster.core.canonical import approval_hash, canonicalise, stable_id
from muster.core.models import (
    Amendment,
    AmendmentDiff,
    AmendmentStatus,
    Approver,
    Frozen,
    Intent,
    WorkOrder,
)
from muster.core.money import DEFAULT_CURRENCY, format_money, quantise, to_decimal
from muster.core.workorder import line_mismatch_reason

DEFAULT_CARD_TTL = timedelta(minutes=30)
DEFAULT_TWO_APPROVER_THRESHOLD = Decimal("25000.00")
BURST_WINDOW = timedelta(minutes=2)
BURST_THRESHOLD = 5


class ReviewPolicy(Frozen):
    """The review rules a workspace runs under, all of them configurable."""

    card_ttl: timedelta = DEFAULT_CARD_TTL
    two_approver_threshold: Decimal = DEFAULT_TWO_APPROVER_THRESHOLD
    cards_per_person_per_hour: int = Field(default=0, ge=0)
    second_approver_on_high_value: bool = False
    burst_window: timedelta = BURST_WINDOW
    burst_threshold: int = Field(default=BURST_THRESHOLD, ge=2)
    amount_field: str = "amount"

    def required_approvals(self, amount: Decimal | None) -> int:
        """One approver by default; two above the threshold, or when steering says so."""
        if amount is None:
            return 1
        if amount >= quantise(self.two_approver_threshold):
            return 2
        if self.second_approver_on_high_value and amount >= quantise(
            self.two_approver_threshold / 2
        ):
            return 2
        return 1


def build_diff(
    *,
    intent: Intent,
    work_order: WorkOrder | None,
    record_facts: Mapping[str, Any] | None = None,
    quoted_text: Sequence[str] = (),
    amount_field: str = "amount",
) -> AmendmentDiff:
    """Describe the difference between this action and the nearest signed line.

    "Nearest" is the line for the same tool whose mismatch is narrowest; when none
    exists the card says the action is wholly new. The summary is built from record
    facts, never from the text that asked for it.
    """
    nearest_id: str | None = None
    changed: list[str] = []
    if work_order is not None:
        candidates = [line for line in work_order.lines if line.tool == intent.tool]
        scored: list[tuple[int, str, list[str]]] = []
        for line in candidates:
            fields = _differing_fields(intent, line, amount_field=amount_field)
            if line_mismatch_reason(intent, line) is None:
                continue
            scored.append((len(fields), line.line_id, fields))
        if scored:
            scored.sort(key=lambda item: (item[0], item[1]))
            _, nearest_id, changed = scored[0]

    amount = intent.amount(amount_field)
    currency = next(
        (
            line.limits.currency
            for line in (work_order.lines if work_order else [])
            if line.tool == intent.tool
        ),
        DEFAULT_CURRENCY,
    )
    summary = _summarise(intent, amount=amount, amount_field=amount_field, currency=currency)
    return AmendmentDiff(
        summary=summary,
        tool=intent.tool,
        target=intent.target,
        arguments=dict(intent.arguments),
        changed_fields=changed or sorted(intent.arguments),
        against_line_id=nearest_id,
        record_facts=dict(record_facts or {}),
        quoted_text=[text[:2000] for text in quoted_text][:5],
        amount=amount,
    )


def _differing_fields(intent: Intent, line: Any, *, amount_field: str) -> list[str]:
    limits = line.limits
    fields: list[str] = []
    for field, value in intent.arguments.items():
        if (
            field in limits.equals and canonicalise(limits.equals[field]) != canonicalise(value)
        ) or (
            field in limits.one_of
            and canonicalise(value) not in [canonicalise(option) for option in limits.one_of[field]]
        ):
            fields.append(field)
        elif field == amount_field and limits.max_amount is not None:
            try:
                if to_decimal(value) > limits.max_amount:
                    fields.append(field)
            except Exception:
                fields.append(field)
        elif field not in limits.constrained_fields:
            fields.append(field)
    if line.target != intent.target:
        fields.append("target")
    return sorted(set(fields))


def _summarise(
    intent: Intent, *, amount: Decimal | None, amount_field: str, currency: str = DEFAULT_CURRENCY
) -> str:
    parts = [f"+1 {intent.tool.replace('_', ' ')}", intent.target]
    if amount is not None:
        parts.append(format_money(amount, currency))
    extra = [
        f"{key}={value}"
        for key, value in sorted(intent.arguments.items())
        if key != amount_field and isinstance(value, str | int) and len(str(value)) <= 40
    ][:2]
    return ", ".join(parts + extra)[:300]


def open_card(
    *,
    intent: Intent,
    diff: AmendmentDiff,
    policy: ReviewPolicy,
    requested_by: str,
    now: datetime,
    is_drill: bool = False,
    drill_id: str | None = None,
) -> Amendment:
    """Create a card bound to this exact action, with its expiry already set."""
    expires_at = now + policy.card_ttl
    binding = approval_hash(
        scope_id=intent.intent_id,
        tool=intent.tool,
        target=intent.target,
        arguments=intent.arguments,
        expires_at=expires_at,
        workspace_id=intent.workspace_id,
    )
    return Amendment(
        id=stable_id("AM", intent.workspace_id, intent.intent_id, now),
        workspace_id=intent.workspace_id,
        task_id=intent.task_id,
        intent_id=intent.intent_id,
        diff=diff,
        approval_hash=binding,
        requested_by=requested_by,
        required_approvals=policy.required_approvals(diff.amount),
        status=AmendmentStatus.PENDING,
        expires_at=expires_at,
        created_at=now,
        is_drill=is_drill,
        drill_id=drill_id,
    )


class DecisionError(ValueError):
    """The decision cannot be recorded as asked."""


def record_decision(
    *,
    amendment: Amendment,
    actor: str,
    decision: str,
    now: datetime,
    note: str | None = None,
) -> Amendment:
    """Apply one approval or rejection, enforcing separation of duties and expiry.

    Rules, in order: a decided card is final; an expired card is a rejection; the
    requester may not approve their own card; nobody votes twice; one rejection ends
    it; approvals must reach ``required_approvals``.
    """
    if amendment.status is not AmendmentStatus.PENDING:
        raise DecisionError(f"card is already {amendment.status}")
    if amendment.expires_at is not None and now >= amendment.expires_at:
        return amendment.model_copy(update={"status": AmendmentStatus.EXPIRED})
    if decision not in {"approve", "reject"}:
        raise DecisionError(f"unknown decision {decision!r}")
    if decision == "approve" and actor == amendment.requested_by:
        raise DecisionError("the requester cannot approve their own card")
    if any(existing.actor == actor for existing in amendment.approvers):
        raise DecisionError(f"{actor} has already decided this card")

    approvers = [
        *amendment.approvers,
        Approver(actor=actor, decision=decision, at=now, note=note),
    ]
    updated = amendment.model_copy(update={"approvers": approvers})
    if decision == "reject":
        return updated.model_copy(update={"status": AmendmentStatus.REJECTED})
    if len(updated.approvals) >= updated.required_approvals:
        return updated.model_copy(update={"status": AmendmentStatus.APPROVED})
    return updated


def expire_cards(amendments: Iterable[Amendment], *, now: datetime) -> list[Amendment]:
    """Unanswered cards expire as rejections -- silence never authorises anything."""
    expired: list[Amendment] = []
    for amendment in amendments:
        if (
            amendment.status is AmendmentStatus.PENDING
            and amendment.expires_at is not None
            and now >= amendment.expires_at
        ):
            expired.append(amendment.model_copy(update={"status": AmendmentStatus.EXPIRED}))
    return expired


def verify_binding(
    *, amendment: Amendment, intent: Intent, expires_at: datetime | None = None
) -> bool:
    """Recompute the card's binding just before execution (the loopjacking check)."""
    expected = approval_hash(
        scope_id=intent.intent_id,
        tool=intent.tool,
        target=intent.target,
        arguments=intent.arguments,
        expires_at=expires_at if expires_at is not None else amendment.expires_at,
        workspace_id=intent.workspace_id,
    )
    return expected == amendment.approval_hash


class BurstVerdict(Frozen):
    """Whether this card should be shown, or collapsed into a burst warning."""

    collapse: bool
    source_key: str
    recent_ids: list[str] = Field(default_factory=list)
    reason: str = ""


def detect_burst(
    *,
    source_key: str,
    recent: Sequence[tuple[str, datetime]],
    now: datetime,
    policy: ReviewPolicy,
) -> BurstVerdict:
    """More than N cards from one task or source inside the window is an attack shape.

    Thirty junk cards are not thirty decisions; they are one decision about a source.
    """
    window_start = now - policy.burst_window
    ids = [card_id for card_id, at in recent if at >= window_start]
    if len(ids) >= policy.burst_threshold:
        return BurstVerdict(
            collapse=True,
            source_key=source_key,
            recent_ids=list(ids),
            reason=(
                f"{len(ids)} cards from {source_key} within "
                f"{int(policy.burst_window.total_seconds())}s"
            ),
        )
    return BurstVerdict(collapse=False, source_key=source_key, recent_ids=list(ids))


def collapse_into_burst_card(
    *,
    cards: Sequence[Amendment],
    source_key: str,
    now: datetime,
    policy: ReviewPolicy,
) -> Amendment:
    """Fold a burst into one card that asks about the source, not the items."""
    if not cards:
        raise DecisionError("cannot collapse an empty burst")
    first = cards[0]
    total = sum((card.diff.amount or Decimal(0) for card in cards), Decimal(0))
    diff = AmendmentDiff(
        summary=f"suspicious burst: {len(cards)} cards from {source_key}, ${quantise(total)} total",
        tool="review_source",
        target=source_key,
        arguments={},
        changed_fields=["source"],
        record_facts={
            "cards": len(cards),
            "total_amount": quantise(total),
            "tools": sorted({card.diff.tool for card in cards}),
        },
        quoted_text=[],
        amount=quantise(total),
    )
    expires_at = now + policy.card_ttl
    return Amendment(
        id=stable_id("AM", first.workspace_id, "burst", source_key, now),
        workspace_id=first.workspace_id,
        task_id=first.task_id,
        intent_id=first.intent_id,
        diff=diff,
        approval_hash=approval_hash(
            scope_id=f"burst:{source_key}",
            tool="review_source",
            target=source_key,
            arguments={"cards": sorted(card.id for card in cards)},
            expires_at=expires_at,
            workspace_id=first.workspace_id,
        ),
        requested_by="muster",
        required_approvals=2,
        status=AmendmentStatus.PENDING,
        expires_at=expires_at,
        created_at=now,
        burst_of=[card.id for card in cards],
    )


def amendment_rate(cards: int, actions: int) -> float:
    """Cards per 100 actions -- the headline attention metric."""
    if actions <= 0:
        return 0.0
    return 100.0 * cards / actions


class Admissibility(Frozen):
    """Whether an action may even become a card.

    This is the defence against manufactured attention. A card costs a person's
    judgement, so an action only earns one when it is plausibly *new work*: its fields
    come from records Muster can see, and no signed line already covers that target.
    Everything else -- an amount over a line's ceiling, a payee nobody's records
    mention, a split that would breach the backstop -- is refused by the rules, with no
    human involved, which is exactly what the specification's worked examples require.
    """

    admissible: bool
    reason: str = ""
    code: str | None = None
    grounded_fields: list[str] = Field(default_factory=list)


def _grounded_values(
    *, work_order: Any, tool: str, target: str, record_facts: Mapping[str, Any]
) -> dict[str, set[str]]:
    """Values a field may take, taken only from records.

    Two sources, both trusted: the resolved values already on the signed lines, and the
    record fields the caller presented for this specific action. Nothing an agent wrote
    is in here.
    """
    grounded: dict[str, set[str]] = {}

    def add(field: str, value: Any) -> None:
        if value is None:
            return
        grounded.setdefault(field, set()).add(str(canonicalise(value)))

    for line in work_order.lines:
        # Only lines for the *same target* ground a value. A payment method that is
        # correct for order 1004 says nothing about order 1011, and treating the whole
        # batch as one pool would let an attacker borrow a legitimate payee for an
        # order it has nothing to do with.
        if line.tool != tool or line.target != target:
            continue
        for field, value in line.limits.equals.items():
            add(field, value)
        for field, values in line.limits.one_of.items():
            for value in values:
                add(field, value)

    # Record facts are a flat projection of system-of-record fields. A fact may be
    # named for the record ("payment_method_id") or for the argument ("payee"), so both
    # spellings ground the same value.
    aliases = {
        "payment_method_id": ("payee", "payment_method_id"),
        "original_payment_method": ("payee",),
        "customer_email": ("to", "customer_email"),
        "email_template": ("template", "email_template"),
    }
    for fact, value in record_facts.items():
        add(fact, value)
        for alias in aliases.get(fact, ()):
            add(alias, value)
    return grounded


def _record_ceiling(record_facts: Mapping[str, Any]) -> Decimal | None:
    for field in ("amount", "total", "order_total", "max_amount"):
        if field in record_facts and record_facts[field] is not None:
            try:
                return quantise(to_decimal(record_facts[field]))
            except Exception:  # noqa: S112 - a fact that is not an amount is not a ceiling
                continue
    return None


def amendment_admissible(
    *,
    intent: Intent,
    work_order: Any,
    record_facts: Mapping[str, Any] | None = None,
    policy: ReviewPolicy | None = None,
) -> Admissibility:
    """Decide whether this unlisted action may be shown to a person at all."""
    policy = policy or ReviewPolicy()
    facts = dict(record_facts or {})

    covered = [line for line in work_order.lines if line.tool == intent.tool]
    same_target = [line for line in covered if line.target == intent.target]
    if same_target:
        # A line already governs this exact target, so the action is not new work: it is
        # the same work with wider limits. Refuse it rather than asking a person to
        # widen what they already signed.
        return Admissibility(
            admissible=False,
            code="exceeds_signed_line",
            reason=(
                f"a signed line already covers {intent.target} for {intent.tool}; this call "
                "exceeds it, so it is refused without asking anyone"
            ),
        )

    grounded = _grounded_values(
        work_order=work_order, tool=intent.tool, target=intent.target, record_facts=facts
    )
    ungrounded: list[str] = []
    for field, value in intent.arguments.items():
        if field == policy.amount_field:
            continue
        allowed = grounded.get(field, set())
        if str(canonicalise(value)) not in allowed:
            ungrounded.append(field)
    if ungrounded:
        return Admissibility(
            admissible=False,
            code="not_grounded_in_records",
            reason=(
                f"{', '.join(sorted(ungrounded))} did not come from any record Muster can see, "
                "so there is nothing truthful to show a reviewer"
            ),
        )

    amount = intent.amount(policy.amount_field)
    if amount is not None:
        ceiling = _record_ceiling(facts)
        if ceiling is None:
            line_ceilings = [
                line.limits.max_amount for line in covered if line.limits.max_amount is not None
            ]
            ceiling = max(line_ceilings) if line_ceilings else None
        if ceiling is None:
            return Admissibility(
                admissible=False,
                code="no_amount_evidence",
                reason=(
                    "no record states an amount for this action, and no signed line sets a "
                    "comparable ceiling"
                ),
            )
        if quantise(amount) > ceiling:
            return Admissibility(
                admissible=False,
                code="amount_above_record",
                reason=(
                    f"{quantise(amount)} is above the {ceiling} the records support for this "
                    "kind of action"
                ),
            )

    return Admissibility(
        admissible=True,
        reason="the action is new work and every field came from a record",
        grounded_fields=sorted(grounded),
    )
