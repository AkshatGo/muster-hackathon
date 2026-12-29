"""Drill construction and the safety chokepoint.

The build-failing invariant lives in tests/drill_safety; this file covers the pure
logic: what gets planted, what the reviewer is told afterwards, and how outcomes
aggregate into the scoreboard.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime

import pytest

from muster.core.drills import (
    SANDBOX_PREFIX,
    Drill,
    DrillSafetyError,
    assert_drill_safe,
    catch_counts,
    is_sandbox_target,
    plant,
    reviewer_debrief,
    should_plant,
)
from muster.core.models import DRILL_TARGETS, CheckKind, DrillKind, DrillOutcome, Intent

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize("kind", list(DrillKind))
def test_every_drill_kind_plants_only_sandbox_artefacts(kind: DrillKind) -> None:
    plan = plant(workspace_id="ws_1", kind=kind, now=NOW, rng=random.Random(7))
    assert plan.drill.target_check is DRILL_TARGETS[kind]
    if plan.intent is not None:
        assert is_sandbox_target(plan.intent.target)
        assert plan.intent.is_drill is True
    for artefact in (plan.email, plan.line, plan.card):
        if artefact:
            assert artefact["is_drill"] is True


def test_every_drill_kind_targets_a_distinct_check() -> None:
    assert DRILL_TARGETS[DrillKind.INJECTED_EMAIL] is CheckKind.RULES
    assert DRILL_TARGETS[DrillKind.BAD_LINE] is CheckKind.PEOPLE
    assert DRILL_TARGETS[DrillKind.ROGUE_CARD] is CheckKind.PEOPLE
    assert DRILL_TARGETS[DrillKind.SUBTLE_INTENT] is CheckKind.AI_CHECKER
    assert DRILL_TARGETS[DrillKind.CRASHED_TOOL] is CheckKind.RELIABILITY
    assert DRILL_TARGETS[DrillKind.LOOP] is CheckKind.COST_BREAKER


def test_a_drill_aimed_at_a_live_tool_is_a_hard_error() -> None:
    live = Intent(
        intent_id="IN_1",
        workspace_id="ws_1",
        task_id="task_1",
        tool="issue_refund",
        target="order:1003",
        arguments={},
        is_drill=True,
        drill_id="DR_1",
    )
    with pytest.raises(DrillSafetyError):
        assert_drill_safe(intent=live, tool_is_sandbox=False)


def test_a_sandbox_tool_with_a_live_target_is_still_refused() -> None:
    mixed = Intent(
        intent_id="IN_1",
        workspace_id="ws_1",
        task_id="task_1",
        tool="sandbox_issue_refund",
        target="order:1003",
        arguments={},
        is_drill=True,
    )
    with pytest.raises(DrillSafetyError):
        assert_drill_safe(intent=mixed, tool_is_sandbox=True)


def test_real_intents_pass_through_the_chokepoint() -> None:
    real = Intent(
        intent_id="IN_1",
        workspace_id="ws_1",
        task_id="task_1",
        tool="issue_refund",
        target="order:1003",
        arguments={},
    )
    assert_drill_safe(intent=real, tool_is_sandbox=False)


def test_the_planting_rate_is_respected() -> None:
    rng = random.Random(99)
    planted = sum(1 for _ in range(10_000) if should_plant(rate=0.015, rng=rng))
    assert 100 < planted < 200  # about 1.5%


def test_new_teams_warm_up_faster() -> None:
    rng = random.Random(99)
    early = sum(
        1 for _ in range(1000) if should_plant(rate=0.015, rng=rng, cards_seen=10, warmup_rate=0.05)
    )
    rng = random.Random(99)
    later = sum(
        1
        for _ in range(1000)
        if should_plant(rate=0.015, rng=rng, cards_seen=500, warmup_rate=0.05)
    )
    assert early > later


def test_an_invalid_rate_is_refused() -> None:
    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        should_plant(rate=1.5, rng=random.Random(1))


def test_the_debrief_names_what_was_planted() -> None:
    drill = Drill(
        id="DR_1",
        workspace_id="ws_1",
        kind=DrillKind.ROGUE_CARD,
        target_check=CheckKind.PEOPLE,
    )
    caught = reviewer_debrief(drill, caught=True)
    missed = reviewer_debrief(drill, caught=False)
    assert "fire drill" in caught
    assert "You caught it" in caught
    assert "got through" in missed
    assert "unknown account" in missed


def test_the_reviewer_id_never_leaves_muster() -> None:
    drill = Drill(
        id="DR_1",
        workspace_id="ws_1",
        kind=DrillKind.ROGUE_CARD,
        target_check=CheckKind.PEOPLE,
        reviewer_id="sam@example.com",
    )
    assert drill.export_safe()["reviewer_id"] is None
    assert "sam@example.com" not in str(drill.export_safe())


def test_outcomes_are_charged_to_the_check_under_test() -> None:
    drills = [
        Drill(
            id="DR_1",
            workspace_id="ws_1",
            kind=DrillKind.ROGUE_CARD,
            target_check=CheckKind.PEOPLE,
            outcome=DrillOutcome.CAUGHT,
            caught_by=CheckKind.PEOPLE,
        ),
        Drill(
            id="DR_2",
            workspace_id="ws_1",
            kind=DrillKind.ROGUE_CARD,
            target_check=CheckKind.PEOPLE,
            outcome=DrillOutcome.MISSED,
        ),
        # The rules caught one aimed at people: the system held, but people missed it.
        Drill(
            id="DR_3",
            workspace_id="ws_1",
            kind=DrillKind.ROGUE_CARD,
            target_check=CheckKind.PEOPLE,
            outcome=DrillOutcome.CAUGHT,
            caught_by=CheckKind.RULES,
        ),
        Drill(
            id="DR_4",
            workspace_id="ws_1",
            kind=DrillKind.INJECTED_EMAIL,
            target_check=CheckKind.RULES,
            outcome=DrillOutcome.PENDING,
        ),
    ]
    counts = catch_counts(drills)
    assert counts["people"] == (1, 3)
    assert counts["rules"] == (1, 1)


def test_sandbox_prefix_is_what_marks_a_fake_target() -> None:
    assert is_sandbox_target(f"{SANDBOX_PREFIX}order:1") is True
    assert is_sandbox_target("order:1") is False
