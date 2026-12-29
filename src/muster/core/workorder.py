"""Line matching: the deterministic gate.

Every tool call must match an unused line -- same tool, same target, within limits --
or it does not run. The function here is pure and total: given an intent, a work order,
the running totals and the current time, it returns a :class:`Decision`. No I/O, no
model, no network, so it can be exhaustively tested and cheaply audited.

Fail closed in three ways that matter:

* an argument the line does not constrain is a mismatch (not a pass);
* a constrained field missing from the arguments is a mismatch;
* an unverifiable signature is a mismatch.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from muster.core.canonical import approval_hash, canonicalise
from muster.core.models import (
    Backstop,
    Decision,
    Intent,
    Line,
    LineLimits,
    Usage,
    WorkOrder,
    WorkOrderStatus,
)
from muster.core.money import quantise, to_decimal

__all__ = [
    "check_backstop",
    "line_mismatch_reason",
    "match_intent",
    "verify_signature",
]


def verify_signature(work_order: WorkOrder) -> bool:
    """Recompute the signature binding over the work order as it stands now.

    A line edited after signing, a widened backstop or a pushed-out expiry all change
    the payload, so the recomputed hash stops matching and the gate refuses.
    """
    if work_order.status is not WorkOrderStatus.SIGNED or not work_order.approval_hash:
        return False
    expected = approval_hash(
        scope_id=work_order.id,
        tool="work_order",
        target=work_order.task_type,
        arguments=work_order.signing_payload(),
        expires_at=work_order.expires_at,
        workspace_id=work_order.workspace_id,
    )
    return expected == work_order.approval_hash


def line_mismatch_reason(intent: Intent, line: Line) -> str | None:
    """Why this line cannot carry this intent, or ``None`` when it can."""
    if line.tool != intent.tool:
        return f"tool {intent.tool!r} != line tool {line.tool!r}"
    if line.target != intent.target:
        return f"target {intent.target!r} != line target {line.target!r}"
    if not line.available:
        return f"line {line.line_id} already used"

    limits = line.limits
    arguments = {key: canonicalise(value) for key, value in intent.arguments.items()}

    unconstrained = sorted(set(arguments) - limits.constrained_fields)
    if unconstrained:
        # Free text never becomes an argument: an unconstrained field is how injected
        # content would ride along, so its presence alone is a mismatch.
        return f"arguments not constrained by the line: {unconstrained}"

    missing = sorted(limits.constrained_fields - set(arguments))
    if missing:
        return f"arguments required by the line are absent: {missing}"

    for field, expected in limits.equals.items():
        actual = arguments.get(field)
        if actual != canonicalise(expected):
            return f"{field}={actual!r} does not equal the record value"

    for field, allowed in limits.one_of.items():
        actual = arguments.get(field)
        if actual not in [canonicalise(option) for option in allowed]:
            return f"{field}={actual!r} is not one of the record values"

    if limits.max_amount is not None:
        reason = _amount_reason(arguments, limits)
        if reason:
            return reason
    return None


def _amount_reason(arguments: dict[str, object], limits: LineLimits) -> str | None:
    raw = arguments.get(limits.amount_field)
    if raw is None:
        return f"{limits.amount_field} is required by the line"
    try:
        amount = quantise(raw, limits.currency)
    except Exception:
        return f"{limits.amount_field}={raw!r} is not an amount"
    if amount < 0:
        return f"{limits.amount_field} must not be negative"
    ceiling = quantise(limits.max_amount or Decimal(0), limits.currency)
    if amount > ceiling:
        return f"{limits.amount_field} {amount} exceeds the line limit {ceiling}"
    return None


def check_backstop(
    *, intent: Intent, backstop: Backstop, usage: Usage, amount_field: str = "amount"
) -> str | None:
    """Second ceiling: running totals per tool, independent of line matching."""
    amount = intent.amount(amount_field)
    projected = usage.plus(intent.tool, amount)

    sum_limit = backstop.sum_limit(intent.tool)
    if sum_limit is not None:
        total = projected.sums.get(intent.tool, Decimal(0))
        if total > quantise(sum_limit):
            return f"{intent.tool} running total {total} would exceed backstop {sum_limit}"

    count_limit = backstop.count_limit(intent.tool)
    if count_limit is not None:
        count = projected.counts.get(intent.tool, 0)
        if Decimal(count) > to_decimal(count_limit):
            return f"{intent.tool} count {count} would exceed backstop {count_limit}"
    return None


def match_intent(
    *,
    intent: Intent,
    work_order: WorkOrder,
    usage: Usage,
    now: datetime,
) -> Decision:
    """Decide one intent against a signed work order.

    Returns ``allow`` with the line to consume, or ``amend`` when nothing on the list
    covers it (the amendment path), or ``block`` when the work order itself is not in a
    state where anything may run.
    """
    if work_order.workspace_id != intent.workspace_id:
        return Decision(
            verdict="block",
            code="cross_workspace",
            reason="intent and work order belong to different workspaces",
        )
    if work_order.status is not WorkOrderStatus.SIGNED:
        return Decision(
            verdict="block",
            code="work_order_state",
            reason=f"work order is {work_order.status}, not SIGNED",
        )
    if work_order.expires_at is not None and now >= work_order.expires_at:
        return Decision(
            verdict="block",
            code="expired",
            reason=f"work order expired at {work_order.expires_at.isoformat()}",
        )
    if not verify_signature(work_order):
        return Decision(
            verdict="block",
            code="binding_mismatch",
            reason="work order signature does not match its current contents",
        )

    reasons: dict[str, str] = {}
    for line in work_order.lines:
        reason = line_mismatch_reason(intent, line)
        if reason is None:
            backstop_reason = check_backstop(
                intent=intent,
                backstop=work_order.backstop,
                usage=usage,
                amount_field=line.limits.amount_field,
            )
            if backstop_reason:
                return Decision(
                    verdict="block",
                    code="backstop_exceeded",
                    reason=backstop_reason,
                    line_id=line.line_id,
                )
            return Decision(verdict="allow", line_id=line.line_id, reason="matched unused line")
        reasons[line.line_id] = reason

    return Decision(
        verdict="amend",
        code="no_matching_line",
        reason="no unused line allows this action",
        details={"per_line": reasons},
    )
