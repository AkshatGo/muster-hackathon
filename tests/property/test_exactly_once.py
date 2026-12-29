"""The invariant the product is sold on: executed effects never exceed consumed lines,
at every crash point, and after recovery the two are equal.

The executor exposes a ``crash_hook`` purely so this suite can place a crash at each
named step. Hypothesis drives the crash point, the downstream's behaviour and the retry
pattern; the assertion is the same every time.
"""

from __future__ import annotations

import itertools
from contextlib import suppress
from datetime import timedelta
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from muster.core.models import Intent
from muster.errors import MusterError
from muster.plugs.action import ActionPlug
from muster.plugs.recovery import Recovery
from muster.plugs.tools import LedgerToolAdapter, ToolRegistry

# Each generated example needs its own intent id. Deriving one from hash() of the drawn
# values would be salted per process and could repeat within a run, and a repeated
# intent id means the second example exercises the replay path instead of the crash
# path -- quietly weakening the test rather than failing it.
_EXAMPLE = itertools.count()

CRASH_POINTS = [
    "before_reserve",
    "after_intent",
    "before_call_attempt_1",
    "after_call_before_commit",
    "after_commit_before_checkpoint",
    None,
]


class Crash(RuntimeError):
    """Stands in for the process dying at an exact instant."""


async def _consumed_lines(runtime: Any, workspace_id: str, work_order_id: str) -> int:
    order = await runtime.work_orders.get(workspace_id=workspace_id, work_order_id=work_order_id)
    return sum(line.uses - line.uses_left for line in order.lines)


@pytest.mark.parametrize("crash_at", CRASH_POINTS)
@pytest.mark.parametrize("downstream_fault", ["none", "timeout_before", "crash_after_effect"])
async def test_effects_never_exceed_consumed_lines(
    runtime: Any,
    signed_work_order: dict[str, Any],
    ledger: LedgerToolAdapter,
    crash_at: str | None,
    downstream_fault: str,
) -> None:
    """One refund, attempted through a crash and a downstream fault."""
    if downstream_fault == "timeout_before":
        ledger.timeout_times = 1
    elif downstream_fault == "crash_after_effect":
        ledger.crash_after_effect_times = 1

    work_order_id = signed_work_order["work_order_id"]
    task_id = signed_work_order["task_id"]
    order = await runtime.work_orders.get(workspace_id="ws_test", work_order_id=work_order_id)
    line = next(item for item in order.lines if item.tool == "issue_refund")

    intent = Intent(
        intent_id="IN_crash",
        workspace_id="ws_test",
        task_id=task_id,
        tool="issue_refund",
        target=line.target,
        arguments={"amount": line.limits.max_amount, "payee": line.limits.equals["payee"]},
        work_order_id=work_order_id,
    )

    def hook(step: str) -> None:
        if crash_at is not None and step == crash_at:
            raise Crash(step)

    with suppress(Crash, MusterError):
        await runtime.action_plug.execute(intent, crash_hook=hook)

    effects = ledger.effect_count
    consumed = await _consumed_lines(runtime, "ws_test", work_order_id)
    assert effects <= consumed, (
        f"money moved {effects} time(s) but only {consumed} line use(s) were taken "
        f"(crash at {crash_at}, fault {downstream_fault})"
    )

    report = await Recovery(
        database=runtime.database, registry=runtime.registry, clock=runtime.clock
    ).resume(workspace_id="ws_test", task_id=task_id)

    effects = ledger.effect_count
    consumed = await _consumed_lines(runtime, "ws_test", work_order_id)
    assert effects == consumed or report.needs_human, (
        f"after recovery: {effects} effect(s) against {consumed} consumed line(s) "
        f"(crash at {crash_at}, fault {downstream_fault})"
    )
    assert effects <= 1, "a single line must never pay twice"


async def test_retrying_the_same_intent_after_a_crash_pays_once(
    runtime: Any, signed_work_order: dict[str, Any], ledger: LedgerToolAdapter
) -> None:
    """The window the specification calls out: the tool acted, the reply was lost."""
    ledger.crash_after_effect_times = 1
    work_order_id = signed_work_order["work_order_id"]
    task_id = signed_work_order["task_id"]
    order = await runtime.work_orders.get(workspace_id="ws_test", work_order_id=work_order_id)
    line = next(item for item in order.lines if item.tool == "issue_refund")

    intent = Intent(
        intent_id="IN_lost_reply",
        workspace_id="ws_test",
        task_id=task_id,
        tool="issue_refund",
        target=line.target,
        arguments={"amount": line.limits.max_amount, "payee": line.limits.equals["payee"]},
        work_order_id=work_order_id,
    )
    first = await runtime.action_plug.execute(intent)
    # The downstream deduplicated on the line id, so the status query found the effect
    # and the journal was completed from its record rather than by calling again.
    assert first.verdict == "executed"
    assert ledger.effect_count == 1

    again = await runtime.action_plug.execute(intent)
    assert again.replayed is True
    assert ledger.effect_count == 1


@settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    faults=st.lists(st.sampled_from(["timeout", "transient", "clean"]), min_size=1, max_size=4),
    crash_at=st.sampled_from(CRASH_POINTS),
)
async def test_random_fault_sequences_never_double_pay(
    runtime: Any,
    ledger: LedgerToolAdapter,
    registry: ToolRegistry,
    faults: list[str],
    crash_at: str | None,
) -> None:
    """Every example gets its own signed plan.

    Hypothesis shares a function-scoped fixture across all examples, so without a fresh
    work order each example would consume lines the next one needs -- and the test would
    fail on an exhausted fixture rather than on a real invariant violation.
    """
    ledger.effects.clear()
    ledger.calls.clear()
    ledger.timeout_times = faults.count("timeout")
    ledger.fail_times = faults.count("transient")

    work_order_id, task_id = await _fresh_plan(runtime)
    order = await runtime.work_orders.get(workspace_id="ws_test", work_order_id=work_order_id)
    line = next(item for item in order.lines if item.tool == "issue_refund")

    plug = ActionPlug(
        database=runtime.database,
        registry=registry,
        clock=runtime.clock,
        max_attempts=3,
        sleep=_no_sleep,
    )
    intent = Intent(
        intent_id=f"IN_example_{next(_EXAMPLE)}",
        workspace_id="ws_test",
        task_id=task_id,
        tool="issue_refund",
        target=line.target,
        arguments={"amount": line.limits.max_amount, "payee": line.limits.equals["payee"]},
        work_order_id=work_order_id,
    )

    def hook(step: str) -> None:
        if crash_at is not None and step == crash_at:
            raise Crash(step)

    with suppress(Crash, MusterError):
        await plug.execute(intent, crash_hook=hook)

    await Recovery(database=runtime.database, registry=registry, clock=runtime.clock).resume(
        workspace_id="ws_test", task_id=task_id
    )

    assert ledger.effect_count <= 1
    keys = {call["key"] for call in ledger.calls}
    assert len(keys) <= 1, "every attempt must reuse the same idempotency key"
    if ledger.calls:
        assert keys == {line.line_id}, "the line id is the idempotency key"


async def _fresh_plan(runtime: Any) -> tuple[str, str]:
    """Build and sign a new work order, and start a task against it.

    The clock moves first: work order ids are derived from their contents *and the
    instant*, which is what makes a build reproducible, so two builds frozen at the same
    moment are the same work order. A real clock never stands still.
    """
    runtime.clock.advance(timedelta(minutes=1))
    build = await runtime.work_orders.build(
        workspace_id="ws_test", source_id="returns_queue", created_by="signer@example.com"
    )
    await runtime.work_orders.sign(
        workspace_id="ws_test",
        work_order_id=build.work_order.id,
        signer="signer@example.com",
        signer_roles=["signer"],
    )
    task = await runtime.agents.start_task(
        workspace_id="ws_test", work_order_id=build.work_order.id
    )
    return build.work_order.id, task["task_id"]


async def _no_sleep(_seconds: float) -> None:
    return None
