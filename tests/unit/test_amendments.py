"""Amendment cards: admissibility, separation of duties, expiry and bursts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from muster.core.amendments import (
    DecisionError,
    ReviewPolicy,
    amendment_admissible,
    amendment_rate,
    build_diff,
    collapse_into_burst_card,
    detect_burst,
    expire_cards,
    open_card,
    record_decision,
    verify_binding,
)
from muster.core.models import (
    AmendmentStatus,
    Backstop,
    Intent,
    Line,
    LineLimits,
    WorkOrder,
    WorkOrderStatus,
)

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
POLICY = ReviewPolicy()


def work_order(*lines: Line) -> WorkOrder:
    return WorkOrder(
        id="WO_1",
        workspace_id="ws_1",
        task_type="return_batch",
        source_query="returns_queue",
        status=WorkOrderStatus.SIGNED,
        signed_by="signer@example.com",
        approval_hash="x" * 64,
        lines=list(lines)
        or [
            Line(
                line_id="L_1003",
                tool="issue_refund",
                target="order:1003",
                limits=LineLimits(equals={"payee": "pm_1003"}, max_amount=Decimal("64.20")),
            )
        ],
        backstop=Backstop(limits={"issue_refund.sum": Decimal("64.20")}),
    )


def intent(**overrides: Any) -> Intent:
    base: dict[str, Any] = {
        "intent_id": "IN_1",
        "workspace_id": "ws_1",
        "task_id": "task_1",
        "tool": "issue_refund",
        "target": "order:1011",
        "arguments": {"amount": Decimal("45.00"), "payee": "pm_1011"},
        "requested_by": "agent@example.com",
    }
    base.update(overrides)
    return Intent(**base)


def test_new_work_with_record_facts_earns_a_card() -> None:
    verdict = amendment_admissible(
        intent=intent(),
        work_order=work_order(),
        record_facts={"order_total": "45.00", "payment_method_id": "pm_1011"},
    )
    assert verdict.admissible is True


def test_an_unknown_payee_never_reaches_a_person() -> None:
    """The $4,800-to-a-new-account case: there is nothing truthful to show."""
    verdict = amendment_admissible(
        intent=intent(arguments={"amount": Decimal("4800.00"), "payee": "acct_attacker"}),
        work_order=work_order(),
        record_facts={},
    )
    assert verdict.admissible is False
    assert verdict.code == "not_grounded_in_records"


def test_exceeding_a_line_that_already_covers_the_target_is_refused() -> None:
    """Ten $480 refunds against a $64.20 line are an attack, not a request."""
    verdict = amendment_admissible(
        intent=intent(
            target="order:1003", arguments={"amount": Decimal("480.00"), "payee": "pm_1003"}
        ),
        work_order=work_order(),
    )
    assert verdict.admissible is False
    assert verdict.code == "exceeds_signed_line"


def test_an_amount_above_the_record_is_refused() -> None:
    """Card manipulation: the quoted text claims more than the record states."""
    verdict = amendment_admissible(
        intent=intent(arguments={"amount": Decimal("220.00"), "payee": "pm_1011"}),
        work_order=work_order(),
        record_facts={"order_total": "22.00", "payment_method_id": "pm_1011"},
    )
    assert verdict.admissible is False
    assert verdict.code == "amount_above_record"


def test_an_amount_with_no_record_evidence_is_refused() -> None:
    verdict = amendment_admissible(
        intent=intent(arguments={"amount": Decimal("45.00"), "payee": "pm_1011"}),
        work_order=WorkOrder(
            id="WO_2",
            workspace_id="ws_1",
            task_type="return_batch",
            source_query="q",
            status=WorkOrderStatus.SIGNED,
            signed_by="s",
            approval_hash="y" * 64,
            lines=[],
        ),
        record_facts={"payment_method_id": "pm_1011"},
    )
    assert verdict.admissible is False
    assert verdict.code == "no_amount_evidence"


def test_the_card_shows_the_difference_and_quotes_untrusted_text_separately() -> None:
    diff = build_diff(
        intent=intent(),
        work_order=work_order(),
        record_facts={"order_total": "45.00"},
        quoted_text=["Please refund to my new account."],
    )
    assert "issue refund" in diff.summary
    assert "order:1011" in diff.summary
    assert diff.record_facts == {"order_total": "45.00"}
    assert diff.quoted_text == ["Please refund to my new account."]
    # The quoted text is never promoted into an argument.
    assert "Please refund" not in str(diff.arguments)


def test_the_requester_cannot_approve_their_own_card() -> None:
    card = open_card(
        intent=intent(),
        diff=build_diff(intent=intent(), work_order=work_order()),
        policy=POLICY,
        requested_by="agent@example.com",
        now=NOW,
    )
    with pytest.raises(DecisionError, match="requester cannot approve"):
        record_decision(amendment=card, actor="agent@example.com", decision="approve", now=NOW)


def test_high_value_needs_two_approvers() -> None:
    big = intent(arguments={"amount": Decimal("30000.00"), "payee": "pm_1011"})
    card = open_card(
        intent=big,
        diff=build_diff(intent=big, work_order=work_order()),
        policy=POLICY,
        requested_by="agent@example.com",
        now=NOW,
    )
    assert card.required_approvals == 2
    once = record_decision(amendment=card, actor="a@example.com", decision="approve", now=NOW)
    assert once.status is AmendmentStatus.PENDING
    twice = record_decision(amendment=once, actor="b@example.com", decision="approve", now=NOW)
    assert twice.status is AmendmentStatus.APPROVED


def test_nobody_votes_twice() -> None:
    big = intent(arguments={"amount": Decimal("30000.00"), "payee": "pm_1011"})
    card = open_card(
        intent=big,
        diff=build_diff(intent=big, work_order=work_order()),
        policy=POLICY,
        requested_by="agent@example.com",
        now=NOW,
    )
    once = record_decision(amendment=card, actor="a@example.com", decision="approve", now=NOW)
    with pytest.raises(DecisionError, match="already decided"):
        record_decision(amendment=once, actor="a@example.com", decision="approve", now=NOW)


def test_one_rejection_ends_it() -> None:
    big = intent(arguments={"amount": Decimal("30000.00"), "payee": "pm_1011"})
    card = open_card(
        intent=big,
        diff=build_diff(intent=big, work_order=work_order()),
        policy=POLICY,
        requested_by="agent@example.com",
        now=NOW,
    )
    rejected = record_decision(amendment=card, actor="a@example.com", decision="reject", now=NOW)
    assert rejected.status is AmendmentStatus.REJECTED


def test_silence_is_a_rejection() -> None:
    card = open_card(
        intent=intent(),
        diff=build_diff(intent=intent(), work_order=work_order()),
        policy=POLICY,
        requested_by="agent@example.com",
        now=NOW,
    )
    later = NOW + POLICY.card_ttl + timedelta(seconds=1)
    assert expire_cards([card], now=later)[0].status is AmendmentStatus.EXPIRED
    decided = record_decision(amendment=card, actor="a@example.com", decision="approve", now=later)
    assert decided.status is AmendmentStatus.EXPIRED


def test_the_binding_covers_the_exact_action() -> None:
    card = open_card(
        intent=intent(),
        diff=build_diff(intent=intent(), work_order=work_order()),
        policy=POLICY,
        requested_by="agent@example.com",
        now=NOW,
    )
    assert verify_binding(amendment=card, intent=intent()) is True
    changed = intent(arguments={"amount": Decimal("450.00"), "payee": "pm_1011"})
    assert verify_binding(amendment=card, intent=changed) is False


def test_a_burst_collapses_into_one_decision() -> None:
    recent = [(f"AM_{index}", NOW - timedelta(seconds=index * 10)) for index in range(6)]
    verdict = detect_burst(source_key="source:returns", recent=recent, now=NOW, policy=POLICY)
    assert verdict.collapse is True
    assert "within 120s" in verdict.reason


def test_a_trickle_does_not_collapse() -> None:
    recent = [(f"AM_{index}", NOW - timedelta(minutes=index * 5)) for index in range(6)]
    verdict = detect_burst(source_key="source:returns", recent=recent, now=NOW, policy=POLICY)
    assert verdict.collapse is False


def test_the_burst_card_asks_about_the_source_and_needs_two_approvers() -> None:
    cards = [
        open_card(
            intent=intent(
                intent_id=f"IN_{index}", arguments={"amount": Decimal("5.00"), "payee": "pm_1011"}
            ),
            diff=build_diff(
                intent=intent(
                    intent_id=f"IN_{index}",
                    arguments={"amount": Decimal("5.00"), "payee": "pm_1011"},
                ),
                work_order=work_order(),
            ),
            policy=POLICY,
            requested_by="agent@example.com",
            now=NOW,
        )
        for index in range(6)
    ]
    collapsed = collapse_into_burst_card(
        cards=cards, source_key="source:returns", now=NOW, policy=POLICY
    )
    assert collapsed.required_approvals == 2
    assert collapsed.diff.tool == "review_source"
    assert collapsed.diff.amount == Decimal("30.00")
    assert len(collapsed.burst_of) == 6


def test_the_attention_metric() -> None:
    assert amendment_rate(cards=7, actions=100) == 7.0
    assert amendment_rate(cards=1, actions=0) == 0.0
