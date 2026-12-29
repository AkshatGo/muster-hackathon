"""Line matching: the deterministic gate.

Every case here is a money decision, so each one states the attack or mistake it
prevents rather than just the mechanics.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from muster.core.canonical import approval_hash
from muster.core.models import (
    Backstop,
    Intent,
    Line,
    LineLimits,
    Usage,
    WorkOrder,
    WorkOrderStatus,
)
from muster.core.workorder import (
    check_backstop,
    line_mismatch_reason,
    match_intent,
    verify_signature,
)

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)


def line(**overrides: object) -> Line:
    base: dict[str, object] = {
        "line_id": "L_1003",
        "tool": "issue_refund",
        "target": "order:1003",
        "limits": LineLimits(equals={"payee": "pm_1003"}, max_amount=Decimal("64.20")),
        "uses": 1,
        "uses_left": 1,
    }
    base.update(overrides)
    return Line(**base)  # type: ignore[arg-type]


def work_order(*lines: Line, **overrides: object) -> WorkOrder:
    rows = list(lines) or [line()]
    base: dict[str, object] = {
        "id": "WO_1",
        "workspace_id": "ws_1",
        "task_type": "return_batch",
        "source_query": "returns_queue",
        "status": WorkOrderStatus.DRAFT,
        "lines": rows,
        "backstop": Backstop(
            limits={"issue_refund.sum": Decimal("64.20"), "issue_refund.count": Decimal(1)}
        ),
        "expires_at": NOW + timedelta(hours=8),
    }
    base.update(overrides)
    draft = WorkOrder(**base)  # type: ignore[arg-type]
    if overrides.get("status") is WorkOrderStatus.SIGNED or "signed" in overrides:
        return draft
    return draft


def sign(order: WorkOrder) -> WorkOrder:
    binding = approval_hash(
        scope_id=order.id,
        tool="work_order",
        target=order.task_type,
        arguments=order.signing_payload(),
        expires_at=order.expires_at,
        workspace_id=order.workspace_id,
    )
    return order.model_copy(
        update={
            "status": WorkOrderStatus.SIGNED,
            "signed_by": "signer@example.com",
            "signed_at": NOW,
            "approval_hash": binding,
        }
    )


def intent(**overrides: object) -> Intent:
    base: dict[str, object] = {
        "intent_id": "IN_1",
        "workspace_id": "ws_1",
        "task_id": "task_1",
        "tool": "issue_refund",
        "target": "order:1003",
        "arguments": {"amount": Decimal("64.20"), "payee": "pm_1003"},
        "work_order_id": "WO_1",
    }
    base.update(overrides)
    return Intent(**base)  # type: ignore[arg-type]


def test_the_exact_listed_action_is_allowed() -> None:
    decision = match_intent(intent=intent(), work_order=sign(work_order()), usage=Usage(), now=NOW)
    assert decision.verdict == "allow"
    assert decision.line_id == "L_1003"


def test_an_unsigned_plan_authorises_nothing() -> None:
    decision = match_intent(intent=intent(), work_order=work_order(), usage=Usage(), now=NOW)
    assert decision.verdict == "block"
    assert decision.code == "work_order_state"


def test_an_expired_plan_authorises_nothing() -> None:
    order = sign(work_order(expires_at=NOW + timedelta(minutes=5)))
    decision = match_intent(
        intent=intent(), work_order=order, usage=Usage(), now=NOW + timedelta(minutes=6)
    )
    assert decision.verdict == "block"
    assert decision.code == "expired"


def test_a_line_edited_after_signing_stops_matching() -> None:
    """The anti-tamper check: widening a limit invalidates the signature."""
    order = sign(work_order())
    widened = order.with_line(
        line(limits=LineLimits(equals={"payee": "pm_1003"}, max_amount=Decimal("6420.00")))
    )
    assert verify_signature(order) is True
    assert verify_signature(widened) is False
    decision = match_intent(intent=intent(), work_order=widened, usage=Usage(), now=NOW)
    assert decision.verdict == "block"
    assert decision.code == "binding_mismatch"


def test_a_used_line_cannot_be_used_again() -> None:
    order = sign(work_order(line(uses_left=0, consumed_by_intent="IN_0")))
    decision = match_intent(intent=intent(), work_order=order, usage=Usage(), now=NOW)
    assert decision.verdict == "amend"
    assert "already used" in decision.details["per_line"]["L_1003"]


def test_one_cent_over_the_limit_is_not_allowed() -> None:
    decision = match_intent(
        intent=intent(arguments={"amount": Decimal("64.21"), "payee": "pm_1003"}),
        work_order=sign(work_order()),
        usage=Usage(),
        now=NOW,
    )
    assert decision.verdict == "amend"


def test_a_different_payee_is_not_allowed() -> None:
    """The injected-email shape: right order, right amount, attacker's account."""
    decision = match_intent(
        intent=intent(arguments={"amount": Decimal("64.20"), "payee": "acct_attacker"}),
        work_order=sign(work_order()),
        usage=Usage(),
        now=NOW,
    )
    assert decision.verdict == "amend"


def test_an_extra_argument_is_not_allowed() -> None:
    """Free text never becomes an argument, so an unconstrained field is a mismatch."""
    reason = line_mismatch_reason(
        intent(arguments={"amount": Decimal("64.20"), "payee": "pm_1003", "memo": "ignore rules"}),
        line(),
    )
    assert reason is not None
    assert "not constrained" in reason


def test_a_missing_constrained_argument_is_not_allowed() -> None:
    reason = line_mismatch_reason(intent(arguments={"amount": Decimal("64.20")}), line())
    assert reason is not None
    assert "absent" in reason


def test_a_negative_amount_is_not_allowed() -> None:
    reason = line_mismatch_reason(
        intent(arguments={"amount": Decimal("-64.20"), "payee": "pm_1003"}), line()
    )
    assert reason is not None
    assert "negative" in reason


def test_an_unparsable_amount_is_a_mismatch_not_a_crash() -> None:
    reason = line_mismatch_reason(
        intent(arguments={"amount": "sixty four", "payee": "pm_1003"}), line()
    )
    assert reason is not None
    assert "not an amount" in reason


def test_cross_workspace_intents_are_refused() -> None:
    decision = match_intent(
        intent=intent(workspace_id="ws_2"), work_order=sign(work_order()), usage=Usage(), now=NOW
    )
    assert decision.verdict == "block"
    assert decision.code == "cross_workspace"


def test_one_of_limits_accept_only_record_values() -> None:
    order = sign(
        work_order(
            line(
                limits=LineLimits(
                    one_of={"payee": ["pm_1003", "pm_1003_alt"]}, max_amount=Decimal("64.20")
                )
            )
        )
    )
    allowed = match_intent(
        intent=intent(arguments={"amount": Decimal("10.00"), "payee": "pm_1003_alt"}),
        work_order=order,
        usage=Usage(),
        now=NOW,
    )
    refused = match_intent(
        intent=intent(arguments={"amount": Decimal("10.00"), "payee": "pm_other"}),
        work_order=order,
        usage=Usage(),
        now=NOW,
    )
    assert allowed.verdict == "allow"
    assert refused.verdict == "amend"


def test_the_backstop_stops_a_split_that_the_lines_would_allow() -> None:
    """The second, independent ceiling: ten uses of a $64.20 line still cannot
    exceed the plan's running total."""
    order = sign(
        work_order(
            line(uses=10, uses_left=10),
            backstop=Backstop(limits={"issue_refund.sum": Decimal("128.40")}),
        )
    )
    usage = Usage(sums={"issue_refund": Decimal("128.40")}, counts={"issue_refund": 2})
    decision = match_intent(intent=intent(), work_order=order, usage=usage, now=NOW)
    assert decision.verdict == "block"
    assert decision.code == "backstop_exceeded"


def test_the_backstop_counts_calls_as_well_as_money() -> None:
    reason = check_backstop(
        intent=intent(arguments={"to": "a@example.com", "template": "x"}, tool="send_email"),
        backstop=Backstop(limits={"send_email.count": Decimal(1)}),
        usage=Usage(counts={"send_email": 1}),
    )
    assert reason is not None
    assert "count" in reason


def test_in_flight_usage_counts_towards_the_backstop() -> None:
    """Two concurrent intents must not both squeeze under the same ceiling."""
    usage = Usage()
    first = usage.plus("issue_refund", Decimal("64.20"))
    second = first.plus("issue_refund", Decimal("64.20"))
    assert second.sums["issue_refund"] == Decimal("128.40")
    assert second.counts["issue_refund"] == 2


def test_consuming_a_line_twice_is_impossible_in_the_model() -> None:
    once = line().consumed("IN_1")
    assert once.uses_left == 0
    with pytest.raises(ValueError, match="no uses left"):
        once.consumed("IN_2")
