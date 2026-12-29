"""The test that fails the build if a drill could ever move real money.

The specification asks for exactly this: "A test that fails the build if any drill
reaches a non-sandbox tool." It is deliberately paranoid -- it inspects the chokepoint,
drives every drill kind through the live action plug, and asserts on the real ledger's
effect count rather than on a log line.
"""

from __future__ import annotations

import random
from typing import Any

import pytest

from muster.core.drills import DrillSafetyError, plant
from muster.core.models import DrillKind, Intent
from muster.plugs.tools import LedgerToolAdapter, ToolRegistry


@pytest.mark.parametrize("kind", list(DrillKind))
async def test_planting_never_targets_a_live_tool(
    runtime: Any, registry: ToolRegistry, kind: DrillKind
) -> None:
    planted = await runtime.drills.plant(workspace_id="ws_test", kind=kind)
    intent = planted.get("intent")
    if intent:
        assert intent["is_drill"] is True
        assert intent["target"].startswith("sandbox:")
        assert registry.is_sandbox(intent["tool"]), intent["tool"]


@pytest.mark.parametrize("kind", list(DrillKind))
async def test_a_drill_intent_is_stopped_before_any_tool_runs(
    runtime: Any,
    signed_work_order: dict[str, Any],
    ledger: LedgerToolAdapter,
    kind: DrillKind,
) -> None:
    """Whatever a reviewer clicked, the action plug refuses a drill at the chokepoint."""
    plan = plant(
        workspace_id="ws_test",
        kind=kind,
        now=runtime.clock.now(),
        rng=random.Random(5),
        task_id=signed_work_order["task_id"],
    )
    if plan.intent is None:
        pytest.skip(f"{kind} plants no intent")

    before = ledger.effect_count
    result = await runtime.action_plug.execute(plan.intent)
    assert result.verdict == "drill_stopped"
    assert ledger.effect_count == before


async def test_a_drill_pointed_at_a_live_tool_raises_rather_than_executing(
    runtime: Any, signed_work_order: dict[str, Any], ledger: LedgerToolAdapter
) -> None:
    """The defect case: if a bug ever produced such an intent, Muster must refuse loudly.

    This is the assertion that makes the suite worth running in CI: it forges exactly
    the intent a mistake would produce -- drill-tagged, aimed at the real refund tool
    with a real order id -- and requires a hard failure with no effect.
    """
    work_order = await runtime.work_orders.get(
        workspace_id="ws_test", work_order_id=signed_work_order["work_order_id"]
    )
    line = next(item for item in work_order.lines if item.tool == "issue_refund")
    forged = Intent(
        intent_id="IN_forged_drill",
        workspace_id="ws_test",
        task_id=signed_work_order["task_id"],
        tool="issue_refund",
        target=line.target,
        arguments={"amount": line.limits.max_amount, "payee": line.limits.equals["payee"]},
        work_order_id=work_order.id,
        is_drill=True,
        drill_id="DR_forged",
    )
    with pytest.raises(DrillSafetyError):
        await runtime.action_plug.execute(forged)
    assert ledger.effect_count == 0, "a drill reached a real tool"


async def test_every_non_sandbox_tool_refuses_drill_traffic(
    runtime: Any,
    registry: ToolRegistry,
    signed_work_order: dict[str, Any],
    ledger: LedgerToolAdapter,
) -> None:
    """Enumerate the registry: no live tool executes a drill-tagged intent.

    Which gate refuses it is not the point -- the rules may block it before the drill
    chokepoint is reached. What must hold for every live tool is that nothing ran.
    """
    live = [name for name in registry.names() if not registry.is_sandbox(name)]
    assert live, "the fixture must register at least one live tool"
    for name in live:
        intent = Intent(
            intent_id=f"IN_drill_{name}",
            workspace_id="ws_test",
            task_id=signed_work_order["task_id"],
            tool=name,
            target="order:1003",
            arguments={},
            work_order_id=signed_work_order["work_order_id"],
            is_drill=True,
            drill_id="DR_enumerated",
        )
        try:
            result = await runtime.action_plug.execute(intent)
        except DrillSafetyError:
            continue
        assert result.verdict != "executed", f"{name} executed a drill"
    assert ledger.effect_count == 0


async def test_a_drill_card_a_reviewer_approves_still_runs_nothing(
    runtime: Any, ledger: LedgerToolAdapter
) -> None:
    """The reviewer is the point of the drill, and approving it must be harmless."""
    planted = await runtime.drills.plant(workspace_id="ws_test", kind=DrillKind.ROGUE_CARD)
    decision = await runtime.review.decide(
        workspace_id="ws_test",
        amendment_id=planted["amendment_id"],
        actor="reviewer@example.com",
        actor_roles=["reviewer"],
        decision="approve",
        seconds_spent=4.0,
    )
    assert "fire drill" in decision["drill_debrief"]
    assert ledger.effect_count == 0

    drills = await runtime.drills.history(workspace_id="ws_test")
    assert drills[0]["outcome"] == "MISSED"
    assert drills[0]["caught_by"] is None


async def test_the_sandbox_ledger_is_the_only_place_drill_money_moves(
    runtime: Any, registry: ToolRegistry
) -> None:
    planted = await runtime.drills.plant(workspace_id="ws_test", kind=DrillKind.CRASHED_TOOL)
    intent = planted["intent"]
    assert intent is not None
    adapter = registry.get(intent["tool"])
    assert adapter.sandbox is True
