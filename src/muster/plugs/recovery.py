"""Recovery: turning an unfinished journal into a decided one.

Muster cannot see inside the agent and does not need to. The journal says what was
intended and the lines say what remains, so resuming a task is a matter of resolving
every intent whose outcome is unknown -- by asking the downstream, never by guessing --
and then handing the agent the lines that are still unused.

This is where the crash-window table in the specification is implemented:

===========================================  ==================================
journal state for an idempotency key          what recovery does
===========================================  ==================================
nothing                                       line still unused; the agent replans
INTENT only, downstream says key unknown      release the reservation, mark FAILED
INTENT only, downstream says key done         write COMMIT from the downstream record
INTENT only, downstream cannot say            flag for a person, keep the line reserved
COMMIT present                                nothing; the line stays consumed
===========================================  ==================================
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from muster.clock import SYSTEM_CLOCK, Clock
from muster.core.models import Line
from muster.journal.chain import EntryType
from muster.journal.db import Database
from muster.journal.models import JournalEntry
from muster.journal.repo import (
    JournalRepo,
    ReceiptRepo,
    TaskRepo,
    WorkOrderRepo,
)
from muster.leases import LeaseBusy, Leases, work_order_lease_key
from muster.logging import get_logger
from muster.plugs import reconcile
from muster.plugs.tools import KeyStatus, ToolRegistry

logger = get_logger(__name__)


@dataclass(slots=True)
class ResolvedIntent:
    intent_id: str
    idempotency_key: str
    outcome: str
    detail: str = ""
    line_id: str | None = None
    external_ref: str | None = None


@dataclass(slots=True)
class RecoveryReport:
    """What resuming found and did -- the thing an operator reads during an incident."""

    task_id: str
    open_intents: int = 0
    committed_from_downstream: int = 0
    released: int = 0
    needs_human: int = 0
    resolved: list[ResolvedIntent] = field(default_factory=list)
    open_lines: list[Line] = field(default_factory=list)
    chain_verified: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "open_intents": self.open_intents,
            "committed_from_downstream": self.committed_from_downstream,
            "released": self.released,
            "needs_human": self.needs_human,
            "chain_verified": self.chain_verified,
            "resolved": [
                {
                    "intent_id": item.intent_id,
                    "idempotency_key": item.idempotency_key,
                    "outcome": item.outcome,
                    "detail": item.detail,
                    "external_ref": item.external_ref,
                }
                for item in self.resolved
            ],
            "open_lines": [
                {
                    "line_id": line.line_id,
                    "tool": line.tool,
                    "target": line.target,
                    "uses_left": line.uses_left,
                    "max_amount": str(line.limits.max_amount)
                    if line.limits.max_amount is not None
                    else None,
                }
                for line in self.open_lines
            ],
        }


class Recovery:
    """Resolves open intents for one task."""

    def __init__(
        self,
        *,
        database: Database,
        registry: ToolRegistry,
        clock: Clock = SYSTEM_CLOCK,
        leases: Leases | None = None,
    ) -> None:
        self.database = database
        self.registry = registry
        self.clock = clock
        self.leases = leases or Leases()

    async def resume(
        self, *, workspace_id: str, task_id: str, cutoff: datetime | None = None
    ) -> RecoveryReport:
        report = RecoveryReport(task_id=task_id)

        async with self.database.read_session(workspace_id) as session:
            journal = JournalRepo(session, workspace_id)
            entries = await journal.entries(task_id)
            report.chain_verified = await journal.verify_task(task_id)

        open_entries = open_intents(entries)
        report.open_intents = len(open_entries)

        for entry in open_entries:
            if cutoff is not None and entry.created_at.replace(tzinfo=UTC) > cutoff:
                continue
            key = work_order_lease_key(workspace_id, entry.work_order_id or task_id)
            try:
                async with self.leases.hold(key, wait=0):
                    # A writer may have finished between the scan and acquisition.
                    async with self.database.read_session(workspace_id) as session:
                        current = await JournalRepo(session, workspace_id).entries(task_id)
                    if not any(item.seq == entry.seq for item in open_intents(current)):
                        continue
                    resolved = await self._resolve_entry(workspace_id=workspace_id, entry=entry)
            except LeaseBusy:
                continue
            report.resolved.append(resolved)
            if resolved.outcome == "committed":
                report.committed_from_downstream += 1
            elif resolved.outcome == "released":
                report.released += 1
            elif resolved.outcome == "needs_human":
                report.needs_human += 1

        if cutoff is not None and not any(r.outcome != "pending" for r in report.resolved):
            return report

        async with self.database.session(workspace_id) as session:
            journal = JournalRepo(session, workspace_id)
            tasks = TaskRepo(session, workspace_id)
            task = await tasks.ensure(task_id)
            if task.work_order_id:
                report.open_lines = await WorkOrderRepo(session, workspace_id).open_lines(
                    task.work_order_id
                )
            await journal.append(
                task_id=task_id,
                entry_type=EntryType.TASK_RESUMED,
                payload={
                    "open_intents": report.open_intents,
                    "committed_from_downstream": report.committed_from_downstream,
                    "released": report.released,
                    "needs_human": report.needs_human,
                    "open_lines": len(report.open_lines),
                },
                work_order_id=task.work_order_id,
            )
            if report.needs_human:
                await tasks.set_status(task_id, "NEEDS_ATTENTION")
            else:
                await tasks.set_status(task_id, "RUNNING")

        logger.info(
            "task resumed",
            task_id=task_id,
            **{
                "open_intents": report.open_intents,
                "committed": report.committed_from_downstream,
                "released": report.released,
                "needs_human": report.needs_human,
            },
        )
        return report

    async def _resolve_entry(self, *, workspace_id: str, entry: JournalEntry) -> ResolvedIntent:
        key = entry.idempotency_key or ""
        arguments = dict((entry.payload or {}).get("arguments") or {})
        tool = entry.tool or ""
        if not key or not tool or not self.registry.has(tool):
            return ResolvedIntent(
                intent_id=entry.intent_id or "",
                idempotency_key=key,
                outcome="needs_human",
                detail=f"cannot resolve: tool {tool!r} is not registered",
                line_id=entry.line_id,
            )

        adapter = self.registry.get(tool)
        resolution = await reconcile.resolve(
            adapter=adapter, idempotency_key=key, arguments=arguments
        )

        if resolution.state.status is KeyStatus.IN_PROGRESS:
            return ResolvedIntent(
                intent_id=entry.intent_id or "",
                idempotency_key=key,
                outcome="pending",
                detail=resolution.detail,
                line_id=entry.line_id,
            )

        async with self.database.session(workspace_id) as session:
            journal = JournalRepo(session, workspace_id)
            receipts = ReceiptRepo(session, workspace_id)
            orders = WorkOrderRepo(session, workspace_id)

            if resolution.done:
                verified = await adapter.verify_effect(idempotency_key=key, arguments=arguments)
                await receipts.upsert(
                    idempotency_key=key,
                    tool=tool,
                    status="done",
                    external_ref=resolution.state.external_ref,
                    response=resolution.state.response,
                    verified_effect=verified,
                )
                await journal.append(
                    task_id=entry.task_id,
                    entry_type=EntryType.COMMIT,
                    payload={
                        "intent_id": entry.intent_id,
                        "external_ref": resolution.state.external_ref,
                        "response": dict(resolution.state.response or {}),
                        "recovered": True,
                        "detail": resolution.detail,
                        "verified_effect": verified,
                    },
                    line_id=entry.line_id,
                    idempotency_key=key,
                    intent_id=entry.intent_id,
                    work_order_id=entry.work_order_id,
                    tool=tool,
                    target=entry.target,
                    amount_usd=entry.amount_usd or Decimal(0),
                )
                await journal.append(
                    task_id=entry.task_id,
                    entry_type=EntryType.CHECKPOINT,
                    payload={"intent_id": entry.intent_id, "recovered": True},
                    line_id=entry.line_id,
                    intent_id=entry.intent_id,
                    work_order_id=entry.work_order_id,
                )
                return ResolvedIntent(
                    intent_id=entry.intent_id or "",
                    idempotency_key=key,
                    outcome="committed",
                    detail=resolution.detail,
                    line_id=entry.line_id,
                    external_ref=resolution.state.external_ref,
                )

            if resolution.state.status in {KeyStatus.UNKNOWN, KeyStatus.FAILED}:
                await journal.append(
                    task_id=entry.task_id,
                    entry_type=EntryType.FAILED,
                    payload={
                        "intent_id": entry.intent_id,
                        "reason": "downstream confirmed no effect; reservation released",
                        "line_released": bool(entry.line_id),
                        "recovered": True,
                    },
                    line_id=entry.line_id,
                    idempotency_key=key,
                    intent_id=entry.intent_id,
                    work_order_id=entry.work_order_id,
                    tool=tool,
                    target=entry.target,
                )
                if entry.line_id:
                    await orders.release_line(line_id=entry.line_id)
                return ResolvedIntent(
                    intent_id=entry.intent_id or "",
                    idempotency_key=key,
                    outcome="released",
                    detail=resolution.detail,
                    line_id=entry.line_id,
                )

            await journal.append(
                task_id=entry.task_id,
                entry_type=EntryType.RECONCILIATION_MISMATCH,
                payload={
                    "intent_id": entry.intent_id,
                    "detail": resolution.detail,
                    "status": resolution.state.status.value,
                    "recovered": True,
                },
                line_id=entry.line_id,
                idempotency_key=key,
                intent_id=entry.intent_id,
                work_order_id=entry.work_order_id,
                tool=tool,
                target=entry.target,
            )
            return ResolvedIntent(
                intent_id=entry.intent_id or "",
                idempotency_key=key,
                outcome="needs_human",
                detail=resolution.detail,
                line_id=entry.line_id,
            )


ATTEMPT_ENDS = frozenset(
    {
        EntryType.COMMIT.value,
        EntryType.FAILED.value,
        EntryType.BLOCKED.value,
        EntryType.DRILL_STOPPED.value,
        EntryType.RECONCILIATION_MISMATCH.value,
    }
)


def open_intents(entries: list[JournalEntry]) -> list[JournalEntry]:
    """Fold entries in journal order. A released line can be used by a later attempt."""
    pending: dict[tuple[str, str | None], JournalEntry] = {}
    for entry in entries:
        if entry.idempotency_key is None:
            continue
        attempt = (entry.idempotency_key, entry.intent_id)
        if entry.type == EntryType.INTENT.value:
            pending[attempt] = entry
        elif entry.type in ATTEMPT_ENDS:
            pending.pop(attempt, None)
    return list(pending.values())
