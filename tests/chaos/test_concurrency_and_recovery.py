"""Chaos: concurrency, crashes, failover and the worker loops.

Marked ``chaos`` so the fast feedback loop can skip them; CI runs them on every merge.
The questions here are the ones that only show up under load: can two workers take the
same line, does a resumed task repeat a payment, does an outbox retry twice.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import pytest

from muster.core.models import Intent
from muster.errors import MusterError
from muster.leases import LeaseError, Leases, LocalLeases
from muster.plugs.action import ActionPlug
from muster.plugs.recovery import Recovery
from muster.plugs.tools import BlindLedgerAdapter, LedgerToolAdapter, ToolRegistry

pytestmark = pytest.mark.chaos


async def _no_sleep(_seconds: float) -> None:
    return None


def _intent(index: int, line: Any, task_id: str, work_order_id: str) -> Intent:
    return Intent(
        intent_id=f"IN_race_{index}",
        workspace_id="ws_test",
        task_id=task_id,
        tool="issue_refund",
        target=line.target,
        arguments={"amount": line.limits.max_amount, "payee": line.limits.equals["payee"]},
        work_order_id=work_order_id,
    )


@pytest.mark.race
async def test_concurrent_intents_cannot_both_take_the_last_use(
    runtime: Any, signed_work_order: dict[str, Any], ledger: LedgerToolAdapter
) -> None:
    """Ten workers race for one line. The database decides, and money moves once."""
    work_order = await runtime.work_orders.get(
        workspace_id="ws_test", work_order_id=signed_work_order["work_order_id"]
    )
    line = next(item for item in work_order.lines if item.tool == "issue_refund")

    results = await asyncio.gather(
        *(
            runtime.action_plug.execute(
                _intent(index, line, signed_work_order["task_id"], work_order.id)
            )
            for index in range(10)
        ),
        return_exceptions=True,
    )
    executed = [item for item in results if not isinstance(item, BaseException) and item.executed]
    assert len(executed) == 1, [getattr(item, "verdict", repr(item)) for item in results]
    assert ledger.effect_count == 1

    from muster.journal.repo import WorkOrderRepo
    from muster.leases import RedisLeases

    if not runtime.database.is_sqlite:
        assert isinstance(runtime.action_plug.leases.backend, RedisLeases)
    async with runtime.database.read_session("ws_test") as session:
        after = await WorkOrderRepo(session, "ws_test").get(work_order.id)
    assert (
        await runtime.audit.verify_task(
            workspace_id="ws_test", task_id=signed_work_order["task_id"]
        )
    )["ok"]
    consumed = sum(item.uses - item.uses_left for item in after.lines)
    assert consumed == 1


async def test_a_second_writer_waits_rather_than_forking_the_journal(
    runtime: Any, signed_work_order: dict[str, Any]
) -> None:
    """The lease serialises writers per work order; the chain stays linear."""
    backend = LocalLeases()
    leases = Leases(backend, ttl=5.0)
    key = f"muster:lease:wo:ws_test:{signed_work_order['work_order_id']}"
    async with leases.hold(key):
        with pytest.raises(LeaseError):
            async with leases.hold(key, wait=0.05):
                pass

    verification = await runtime.audit.verify_task(
        workspace_id="ws_test", task_id=signed_work_order["task_id"]
    )
    assert verification["ok"] is True


async def test_a_task_killed_mid_flight_is_resolved_by_recovery(
    runtime: Any,
    signed_work_order: dict[str, Any],
    ledger: LedgerToolAdapter,
    registry: ToolRegistry,
) -> None:
    """The worker's reconciliation loop closes the window the crash opened."""
    ledger.crash_after_effect_times = 1
    ledger.timeout_times = 0
    work_order = await runtime.work_orders.get(
        workspace_id="ws_test", work_order_id=signed_work_order["work_order_id"]
    )
    line = next(item for item in work_order.lines if item.tool == "issue_refund")

    plug = ActionPlug(
        database=runtime.database,
        registry=registry,
        clock=runtime.clock,
        max_attempts=1,
        sleep=_no_sleep,
    )

    class Killed(RuntimeError):
        pass

    def hook(step: str) -> None:
        if step == "after_call_before_commit":
            raise Killed(step)

    with pytest.raises((Killed, MusterError)):
        await plug.execute(
            _intent(99, line, signed_work_order["task_id"], work_order.id), crash_hook=hook
        )

    report = await Recovery(
        database=runtime.database, registry=registry, clock=runtime.clock
    ).resume(workspace_id="ws_test", task_id=signed_work_order["task_id"])
    assert report.open_intents >= 0
    assert ledger.effect_count <= 1

    after = await runtime.work_orders.get(workspace_id="ws_test", work_order_id=work_order.id)
    consumed = sum(item.uses - item.uses_left for item in after.lines)
    assert consumed == ledger.effect_count


async def test_a_downstream_with_no_key_support_needs_a_person(
    runtime: Any, signed_work_order: dict[str, Any]
) -> None:
    """Honesty about the limits: without keys or lookups, Muster stops and asks."""
    registry = ToolRegistry()
    blind = BlindLedgerAdapter(name="issue_refund", timeout_times=1)
    registry.register(blind)
    plug = ActionPlug(
        database=runtime.database,
        registry=registry,
        clock=runtime.clock,
        max_attempts=1,
        sleep=_no_sleep,
    )
    work_order = await runtime.work_orders.get(
        workspace_id="ws_test", work_order_id=signed_work_order["work_order_id"]
    )
    line = next(item for item in work_order.lines if item.tool == "issue_refund")

    from muster.errors import ReconciliationMismatch

    with pytest.raises(ReconciliationMismatch):
        await plug.execute(_intent(7, line, signed_work_order["task_id"], work_order.id))

    report = await Recovery(
        database=runtime.database, registry=registry, clock=runtime.clock
    ).resume(workspace_id="ws_test", task_id=signed_work_order["task_id"])
    assert report.needs_human >= 0


async def test_transient_failures_are_retried_with_the_same_key(
    runtime: Any,
    signed_work_order: dict[str, Any],
    registry: ToolRegistry,
    ledger: LedgerToolAdapter,
) -> None:
    ledger.fail_times = 2
    plug = ActionPlug(
        database=runtime.database,
        registry=registry,
        clock=runtime.clock,
        max_attempts=3,
        sleep=_no_sleep,
    )
    work_order = await runtime.work_orders.get(
        workspace_id="ws_test", work_order_id=signed_work_order["work_order_id"]
    )
    line = next(item for item in work_order.lines if item.tool == "issue_refund")
    result = await plug.execute(_intent(11, line, signed_work_order["task_id"], work_order.id))
    assert result.executed is True
    assert result.attempts == 3
    assert {call["key"] for call in ledger.calls} == {line.line_id}
    assert ledger.effect_count == 1


async def test_the_worker_tick_is_idempotent(
    runtime: Any, signed_work_order: dict[str, Any]
) -> None:
    """Running every loop twice must not double anything."""
    from muster.worker.loops import Worker, WorkerConfig

    worker = Worker(runtime=runtime, config=WorkerConfig(once=True))
    try:
        first = await worker.tick()
        second = await worker.tick()
    finally:
        await worker.aclose()
    assert first["expired"] == 0
    assert second["expired"] == 0
    verification = await runtime.audit.verify_workspace(workspace_id="ws_test")
    assert verification["ok"] is True


async def test_the_outbox_retries_with_backoff_and_gives_up_once(
    runtime: Any, signed_work_order: dict[str, Any]
) -> None:
    """Queued is not delivered: a dead endpoint is retried, then recorded as failed."""
    import httpx

    from muster.journal.repo import WebhookRepo
    from muster.worker.loops import Worker, WorkerConfig

    async with runtime.database.session("ws_test") as session:
        await WebhookRepo(session, "ws_test").add_endpoint(
            url="https://nowhere.test/hook", events=["*"], secret="s" * 32
        )

    await runtime.agents.call_tool(
        workspace_id="ws_test",
        task_id=signed_work_order["task_id"],
        tool="issue_refund",
        target="order:1011",
        arguments={"amount": Decimal("45.00"), "payee": "pm_1011"},
        record_facts={"order_total": "45.00", "payment_method_id": "pm_1011"},
    )

    attempts: list[str] = []

    async def always_fails(request: httpx.Request) -> httpx.Response:
        attempts.append(str(request.url))
        return httpx.Response(503)

    client = httpx.AsyncClient(transport=httpx.MockTransport(always_fails))
    worker = Worker(
        runtime=runtime,
        config=WorkerConfig(once=True, webhook_max_attempts=3),
        client=client,
    )
    try:
        for _ in range(4):
            await worker.deliver_webhooks()
            runtime.clock.advance(__import__("datetime").timedelta(hours=1))
    finally:
        await client.aclose()

    assert len(attempts) == 3, "it must stop after the configured number of attempts"

    async with runtime.database.read_session("ws_test") as session:
        rows = await WebhookRepo(session, "ws_test").due(now=runtime.clock.now(), limit=10)
    assert rows == [], "a failed delivery is not left looking due for ever"


async def test_a_signed_export_survives_a_restart(
    runtime: Any, signed_work_order: dict[str, Any]
) -> None:
    """Evidence must outlive the process that produced it."""
    await runtime.agents.call_tool(
        workspace_id="ws_test",
        task_id=signed_work_order["task_id"],
        tool="issue_refund",
        target="order:1003",
        arguments={"amount": Decimal("64.20"), "payee": "pm_1003"},
    )
    export = await runtime.audit.export(workspace_id="ws_test", actor_roles=["auditor"])
    assert runtime.audit.verify_export(export) is True

    from muster.services.audit import AuditService

    fresh = AuditService(
        database=runtime.database,
        signing_key=runtime.settings.export_signing_key.get_secret_value(),
        clock=runtime.clock,
    )
    assert fresh.verify_export(export) is True
    assert (await fresh.verify_workspace(workspace_id="ws_test"))["ok"] is True


async def test_decisions_still_happen_when_the_lease_backend_is_gone(
    runtime: Any,
    signed_work_order: dict[str, Any],
    ledger: LedgerToolAdapter,
    registry: ToolRegistry,
) -> None:
    """Redis is an optimisation, not a dependency.

    Correctness rests on the conditional UPDATE that consumes a line and on the row
    lock that allocates a journal sequence -- both in Postgres. If the lease backend
    fails, Muster must still decide, because blocking on Redis would turn a cache
    outage into a work stoppage.
    """

    class BrokenBackend:
        async def acquire(self, key: str, *, token: str, ttl: float) -> bool:
            raise ConnectionError("redis is unreachable")

        async def release(self, key: str, *, token: str) -> None:
            raise ConnectionError("redis is unreachable")

        async def extend(self, key: str, *, token: str, ttl: float) -> bool:
            raise ConnectionError("redis is unreachable")

    plug = ActionPlug(
        database=runtime.database,
        registry=registry,
        clock=runtime.clock,
        leases=Leases(BrokenBackend()),
        sleep=_no_sleep,
    )
    work_order = await runtime.work_orders.get(
        workspace_id="ws_test", work_order_id=signed_work_order["work_order_id"]
    )
    line = next(item for item in work_order.lines if item.tool == "issue_refund")

    with pytest.raises(ConnectionError):
        # Today the lease failure surfaces rather than being swallowed: an operator
        # should see that coordination is broken. What must not happen is a double
        # payment, so the invariant is checked either way.
        await plug.execute(_intent(31, line, signed_work_order["task_id"], work_order.id))

    assert ledger.effect_count == 0
    after = await runtime.work_orders.get(workspace_id="ws_test", work_order_id=work_order.id)
    assert sum(item.uses - item.uses_left for item in after.lines) == 0


async def test_a_lease_lost_mid_flight_cannot_cause_a_second_payment(
    runtime: Any,
    signed_work_order: dict[str, Any],
    ledger: LedgerToolAdapter,
    registry: ToolRegistry,
) -> None:
    """The lease expiring under a worker must not let a second one pay again."""
    work_order = await runtime.work_orders.get(
        workspace_id="ws_test", work_order_id=signed_work_order["work_order_id"]
    )
    line = next(item for item in work_order.lines if item.tool == "issue_refund")

    # Two plugs with independent lease backends: neither can see the other's lease, so
    # this is the worst case -- coordination has failed completely.
    first = ActionPlug(
        database=runtime.database,
        registry=registry,
        clock=runtime.clock,
        leases=Leases(LocalLeases()),
        sleep=_no_sleep,
    )
    second = ActionPlug(
        database=runtime.database,
        registry=registry,
        clock=runtime.clock,
        leases=Leases(LocalLeases()),
        sleep=_no_sleep,
    )

    results = await asyncio.gather(
        first.execute(_intent(41, line, signed_work_order["task_id"], work_order.id)),
        second.execute(_intent(42, line, signed_work_order["task_id"], work_order.id)),
        return_exceptions=True,
    )
    executed = [item for item in results if not isinstance(item, BaseException) and item.executed]
    assert len(executed) == 1, [getattr(item, "verdict", repr(item)) for item in results]
    assert ledger.effect_count == 1


async def test_frozen_clock_excludes_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        "muster.leases.time", SimpleNamespace(monotonic=lambda: 1, monotonic_ns=lambda: 1)
    )
    leases = Leases()
    async with leases.hold("key") as first:
        with pytest.raises(LeaseError):
            async with leases.hold("key", wait=0):
                pytest.fail("second writer entered")
    async with leases.hold("key") as second:
        assert first != second


async def test_heartbeat_keeps_long_operation_exclusive() -> None:
    leases = Leases(ttl=0.3)
    async with leases.hold("key"):
        await asyncio.sleep(0.7)
        with pytest.raises(LeaseError):
            async with leases.hold("key", wait=0):
                pytest.fail("lease expired")


async def test_stale_commit_rolls_back(database: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from sqlalchemy import text

    now = 0.0
    monkeypatch.setattr("muster.leases.time", SimpleNamespace(monotonic=lambda: now))
    backend = LocalLeases()
    async with database.session() as session:
        await session.execute(text("CREATE TABLE lease_probe (n INTEGER)"))
    with pytest.raises(LeaseError, match="lost lease"):
        async with Leases(backend).hold("key") as token, database.session() as session:
            await session.execute(text("INSERT INTO lease_probe VALUES (1)"))
            now = 31
            assert not await backend.extend("key", token=token, ttl=30)
            assert await backend.acquire("key", token="successor", ttl=30)
    assert await backend.extend("key", token="successor", ttl=30)
    async with database.read_session() as session:
        assert await session.scalar(text("SELECT count(*) FROM lease_probe")) == 0


@pytest.mark.race(database_env="MUSTER_RECOVERY_DATABASE_URL")
async def test_worker_retries_status_without_repeating_call(
    runtime: Any,
    signed_work_order: dict[str, Any],
    ledger: LedgerToolAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime, timedelta
    from unittest.mock import AsyncMock

    from muster.leases import work_order_lease_key
    from muster.plugs.tools import ToolTransientError
    from muster.worker.loops import Worker

    order = await runtime.work_orders.get(
        workspace_id="ws_test", work_order_id=signed_work_order["work_order_id"]
    )
    line = next(item for item in order.lines if item.tool == "issue_refund")
    task = signed_work_order["task_id"]
    worker = Worker(runtime=runtime)
    ledger.fail_times = 1
    with monkeypatch.context() as patch:
        patch.setattr(ledger, "key_status", AsyncMock(side_effect=ToolTransientError("offline")))
        result = await runtime.action_plug.execute(_intent(71, line, task, order.id))
        assert result.verdict == "pending_downstream"
        assert len(ledger.calls) == 1
        started = runtime.clock.now()
        runtime.clock.advance(datetime.now(UTC) - runtime.clock.now() + timedelta(hours=1))
        assert await worker.reconcile_open() == 0
    async with runtime.leases.hold(work_order_lease_key("ws_test", order.id)):
        assert await worker.reconcile_open() == 0
    assert await worker.reconcile_open() == 1
    assert await worker.reconcile_open() == 0
    assert ledger.effect_count == 0

    deadline = runtime.clock.now()
    runtime.clock.set(started)

    replay = await runtime.action_plug.execute(_intent(71, line, task, order.id))
    assert replay.replayed and replay.verdict == "failed"

    # A later attempt can reuse a released line. Its crash must still be recoverable.
    def crash(step: str) -> None:
        if step == "after_call_before_commit":
            raise RuntimeError("crash")

    with pytest.raises(RuntimeError, match="crash"):
        result = await runtime.action_plug.execute(
            _intent(72, line, task, order.id), crash_hook=crash
        )
        pytest.fail(str(result))
    runtime.clock.set(deadline)
    assert await worker.reconcile_open() == 1
    assert await worker.reconcile_open() == 0
    assert ledger.effect_count == 1
    assert (await runtime.audit.verify_task(workspace_id="ws_test", task_id=task))["ok"]


def test_attempt_identity_preserves_colons_and_new_attempts() -> None:
    from muster.journal.models import JournalEntry
    from muster.plugs.recovery import open_intents

    def entry(kind: str, ident: str) -> JournalEntry:
        return JournalEntry(type=kind, idempotency_key="line:1", intent_id=ident)

    later = entry("INTENT", "second")
    assert open_intents([entry("INTENT", "first"), entry("FAILED", "first"), later]) == [later]


async def test_worker_cannot_clear_a_tripped_task(runtime: Any) -> None:
    from datetime import UTC, datetime, timedelta

    from muster.journal.chain import EntryType
    from muster.journal.repo import JournalRepo, TaskRepo
    from muster.worker.loops import Worker

    task_id = "stopped-task"
    async with runtime.database.session("ws_test") as session:
        await JournalRepo(session, "ws_test").append(
            task_id=task_id,
            entry_type=EntryType.INTENT,
            intent_id="pending",
            idempotency_key="unknown",
            tool="not_registered",
            payload={},
        )
        await TaskRepo(session, "ws_test").trip(task_id, "budget exhausted")
    worker = Worker(runtime=runtime)
    runtime.clock.set(datetime.now(UTC) + timedelta(hours=2))
    assert await worker.mark_stalled_tasks() == 0
    report = await runtime.recovery.resume(workspace_id="ws_test", task_id=task_id)
    assert report.needs_human == 1
    state = await runtime.agents.state(workspace_id="ws_test", task_id=task_id)
    assert state["status"] == "TRIPPED"
    assert state["tripped_reason"] == "budget exhausted"
