"""Repositories.

Thin, explicit data access. Three invariants are enforced here rather than left to
callers, because every one of them is a money bug if it slips:

* a journal append allocates ``seq`` under a row lock and chains to the previous hash,
  so entries cannot interleave or fork;
* a line is consumed by a conditional UPDATE, so two concurrent intents cannot both
  take the last use;
* every query filters on ``workspace_id``, independently of Postgres RLS.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import and_, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from muster.core.canonical import digest, stable_id
from muster.core.models import (
    Backstop,
    FieldProvenance,
    Line,
    LineLimits,
    Usage,
    WorkOrder,
    WorkOrderStatus,
)
from muster.core.money import micro, quantise
from muster.errors import Conflict, LineExhausted, NotFound
from muster.journal.chain import GENESIS, EntryType, chain_hash, payload_digest, verify_chain
from muster.journal.models import (
    Actor,
    AmendmentRow,
    ApiKey,
    CheckScore,
    DownstreamReceipt,
    DrillRow,
    JournalEntry,
    LineRow,
    RecordSourceRow,
    ReplayCacheRow,
    ReviewerTime,
    SteeringState,
    TaskRow,
    WebhookDelivery,
    WebhookEndpoint,
    WorkOrderRow,
    Workspace,
    utcnow,
)

IN_FLIGHT_TYPES = (EntryType.INTENT.value,)


def _rows_affected(result: Any) -> int:
    """How many rows an UPDATE touched.

    The conditional UPDATE is the exactly-once guarantee -- "consume this line only if
    a use remains" -- so the count is load-bearing, not diagnostic. It lives on the
    cursor result rather than the generic one, hence the narrowing.
    """
    return int(cast("CursorResult[Any]", result).rowcount)


class JournalRepo:
    """Append-only access to the journal."""

    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def _lock_task(self, task_id: str) -> TaskRow:
        return await TaskRepo(self.session, self.workspace_id).ensure(task_id, lock=True)

    async def append(
        self,
        *,
        task_id: str,
        entry_type: EntryType,
        payload: Mapping[str, Any],
        line_id: str | None = None,
        idempotency_key: str | None = None,
        intent_id: str | None = None,
        work_order_id: str | None = None,
        drill_id: str | None = None,
        actor_id: str | None = None,
        tool: str | None = None,
        target: str | None = None,
        cost_usd: Decimal = Decimal(0),
        amount_usd: Decimal | None = None,
        is_drill: bool = False,
    ) -> JournalEntry:
        """Append one entry, chained to the task's current head.

        The task row is locked first, so ``seq`` is allocated exactly once even with
        several workers racing, and the unique constraint on (workspace, task, seq) is a
        second line of defence if a lock is ever lost.
        """
        task = await self._lock_task(task_id)
        seq = task.seq + 1
        digest_value = payload_digest(payload)
        entry_hash = chain_hash(
            workspace_id=self.workspace_id,
            task_id=task_id,
            seq=seq,
            entry_type=entry_type.value,
            payload_hash=digest_value,
            prev_hash=task.head_hash,
            line_id=line_id,
            idempotency_key=idempotency_key,
        )
        entry = JournalEntry(
            workspace_id=self.workspace_id,
            task_id=task_id,
            seq=seq,
            type=entry_type.value,
            line_id=line_id,
            idempotency_key=idempotency_key,
            intent_id=intent_id,
            work_order_id=work_order_id,
            drill_id=drill_id,
            actor_id=actor_id,
            tool=tool,
            target=target,
            payload=dict(payload),
            payload_hash=digest_value,
            prev_hash=task.head_hash,
            entry_hash=entry_hash,
            cost_usd=cost_usd,
            amount_usd=amount_usd,
            is_drill=is_drill,
        )
        self.session.add(entry)
        task.seq = seq
        task.head_hash = entry_hash
        task.updated_at = utcnow()
        try:
            await self.session.flush()
        except IntegrityError as exc:  # pragma: no cover - concurrent append on one task
            raise Conflict(
                "another writer appended to this task concurrently",
                task_id=task_id,
                seq=seq,
                cause=str(exc.orig),
            ) from exc
        return entry

    async def entries(
        self, task_id: str, *, after_seq: int = 0, limit: int | None = None
    ) -> list[JournalEntry]:
        statement = (
            select(JournalEntry)
            .where(
                JournalEntry.workspace_id == self.workspace_id,
                JournalEntry.task_id == task_id,
                JournalEntry.seq > after_seq,
            )
            .order_by(JournalEntry.seq)
        )
        if limit is not None:
            statement = statement.limit(limit)
        return list((await self.session.execute(statement)).scalars())

    async def overdue_tasks(self, *, cutoff: datetime, terminal_types: frozenset[str]) -> list[str]:
        """Find tasks with unresolved attempts without truncating the journal."""
        end = aliased(JournalEntry)
        closed = (
            select(end.id)
            .where(
                end.workspace_id == JournalEntry.workspace_id,
                end.task_id == JournalEntry.task_id,
                end.idempotency_key == JournalEntry.idempotency_key,
                end.intent_id.is_not_distinct_from(JournalEntry.intent_id),
                end.seq > JournalEntry.seq,
                end.type.in_(terminal_types),
            )
            .exists()
        )
        statement = (
            select(JournalEntry.task_id)
            .distinct()
            .where(
                JournalEntry.workspace_id == self.workspace_id,
                JournalEntry.type == EntryType.INTENT.value,
                JournalEntry.idempotency_key.is_not(None),
                JournalEntry.created_at <= cutoff,
                ~closed,
            )
        )
        return list((await self.session.scalars(statement)).all())

    async def inputs(self, task_id: str) -> list[dict[str, Any]]:
        """What the agent has read on this task, oldest first."""
        statement = (
            select(JournalEntry.payload)
            .where(
                JournalEntry.workspace_id == self.workspace_id,
                JournalEntry.task_id == task_id,
                JournalEntry.type == EntryType.INPUT_READ.value,
            )
            .order_by(JournalEntry.seq)
        )
        return [dict(item or {}) for item in (await self.session.execute(statement)).scalars()]

    async def plan_signature(self, work_order_id: str) -> dict[str, Any] | None:
        """The Ed25519 signature recorded when this work order was signed."""
        statement = (
            select(JournalEntry.payload)
            .where(
                JournalEntry.workspace_id == self.workspace_id,
                JournalEntry.task_id == f"task_{work_order_id}",
                JournalEntry.type == EntryType.WORK_ORDER_SIGNED.value,
            )
            .order_by(JournalEntry.seq.desc())
            .limit(1)
        )
        payload = (await self.session.execute(statement)).scalars().first()
        signature = (payload or {}).get("signature")
        return dict(signature) if isinstance(signature, dict) else None

    async def last_entry_for_key(self, idempotency_key: str) -> JournalEntry | None:
        statement = (
            select(JournalEntry)
            .where(
                JournalEntry.workspace_id == self.workspace_id,
                JournalEntry.idempotency_key == idempotency_key,
            )
            .order_by(JournalEntry.seq.desc())
            .limit(1)
        )
        return (await self.session.execute(statement)).scalars().first()

    async def entry_types_for_key(self, idempotency_key: str) -> set[str]:
        statement = select(JournalEntry.type).where(
            JournalEntry.workspace_id == self.workspace_id,
            JournalEntry.idempotency_key == idempotency_key,
        )
        return set((await self.session.execute(statement)).scalars())

    async def usage_for_work_order(self, work_order_id: str) -> Usage:
        """Running totals per tool for actions the *plan* authorised.

        Two deliberate choices here, both of which change what the backstop means.

        Counting from INTENT rather than COMMIT: the backstop has to bind before the
        money moves, and an intent whose outcome is unknown after a crash must count
        against the ceiling until reconciliation says otherwise.

        Counting only intents that consumed a line: an approved amendment is, by
        definition, work the plan did not cover, and a person approved it separately. If
        a card's amount ate into the plan's headroom, approving one extra refund could
        block a refund that was signed for -- punishing the reviewer for doing their job.
        """
        # Only an explicit release restores headroom. A failed attempt with
        # uncertain effects must continue to count against the signed limit.
        failure = aliased(JournalEntry)
        released = (
            select(failure.id)
            .where(
                failure.workspace_id == JournalEntry.workspace_id,
                failure.task_id == JournalEntry.task_id,
                failure.work_order_id == JournalEntry.work_order_id,
                failure.line_id == JournalEntry.line_id,
                failure.intent_id == JournalEntry.intent_id,
                failure.idempotency_key == JournalEntry.idempotency_key,
                failure.seq > JournalEntry.seq,
                failure.type == EntryType.FAILED.value,
                failure.payload["line_released"].as_boolean().is_(True)
                | failure.payload["recovered"].as_boolean().is_(True),
            )
            .exists()
        )
        statement = (
            select(
                JournalEntry.tool,
                func.count().label("calls"),
                func.coalesce(func.sum(JournalEntry.amount_usd), 0).label("total"),
            )
            .where(
                JournalEntry.workspace_id == self.workspace_id,
                JournalEntry.work_order_id == work_order_id,
                JournalEntry.type.in_(IN_FLIGHT_TYPES),
                ~released,
                JournalEntry.line_id.is_not(None),
                JournalEntry.is_drill.is_(False),
            )
            .group_by(JournalEntry.tool)
        )
        sums: dict[str, Decimal] = {}
        counts: dict[str, int] = {}
        for tool, calls, total in (await self.session.execute(statement)).all():
            if tool is None:
                continue
            counts[tool] = int(calls)
            sums[tool] = quantise(Decimal(str(total or 0)))
        return Usage(sums=sums, counts=counts)

    async def verify_task(self, task_id: str) -> int:
        rows = await self.entries(task_id)
        return verify_chain(
            [
                {
                    "workspace_id": row.workspace_id,
                    "task_id": row.task_id,
                    "seq": row.seq,
                    "type": row.type,
                    "line_id": row.line_id,
                    "idempotency_key": row.idempotency_key,
                    "payload": row.payload,
                    "payload_hash": row.payload_hash,
                    "prev_hash": row.prev_hash,
                    "entry_hash": row.entry_hash,
                }
                for row in rows
            ]
        )

    async def export(
        self, *, since: datetime | None = None, until: datetime | None = None, limit: int = 10_000
    ) -> list[JournalEntry]:
        conditions = [JournalEntry.workspace_id == self.workspace_id]
        if since is not None:
            conditions.append(JournalEntry.created_at >= since)
        if until is not None:
            conditions.append(JournalEntry.created_at < until)
        statement = (
            select(JournalEntry)
            .where(and_(*conditions))
            .order_by(JournalEntry.task_id, JournalEntry.seq)
            .limit(limit)
        )
        return list((await self.session.execute(statement)).scalars())

    async def count_by_type(self, *, since: datetime | None = None) -> dict[str, int]:
        conditions = [JournalEntry.workspace_id == self.workspace_id]
        if since is not None:
            conditions.append(JournalEntry.created_at >= since)
        statement = (
            select(JournalEntry.type, func.count())
            .where(and_(*conditions))
            .group_by(JournalEntry.type)
        )
        return {row[0]: int(row[1]) for row in (await self.session.execute(statement)).all()}

    async def spend(self, *, since: datetime | None = None) -> Decimal:
        conditions = [JournalEntry.workspace_id == self.workspace_id]
        if since is not None:
            conditions.append(JournalEntry.created_at >= since)
        statement = select(func.coalesce(func.sum(JournalEntry.cost_usd), 0)).where(
            and_(*conditions)
        )
        return micro(Decimal(str((await self.session.execute(statement)).scalar() or 0)))

    async def redact(self, *, entry_id: int, payload: Mapping[str, Any]) -> None:
        """Replace one entry's payload with a tombstone, keeping the chain valid."""
        await self.session.execute(
            update(JournalEntry)
            .where(
                JournalEntry.workspace_id == self.workspace_id,
                JournalEntry.id == entry_id,
            )
            .values(payload=dict(payload), redacted_at=utcnow())
        )


class WorkOrderRepo:
    """Work orders and their lines, including the atomic consume."""

    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def save(
        self,
        work_order: WorkOrder,
        *,
        source_id: str | None = None,
        rejected: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        row = WorkOrderRow(
            id=work_order.id,
            workspace_id=work_order.workspace_id,
            task_type=work_order.task_type,
            source_query=work_order.source_query,
            source_id=source_id,
            status=work_order.status.value,
            instructions=work_order.instructions,
            backstop={key: str(value) for key, value in work_order.backstop.limits.items()},
            rejected_records={"records": [dict(item) for item in rejected]},
            signed_by=work_order.signed_by,
            signed_at=work_order.signed_at,
            approval_hash=work_order.approval_hash,
            expires_at=work_order.expires_at,
            created_by=work_order.created_by,
            is_drill=work_order.is_drill,
        )
        self.session.add(row)
        # Flush the parent first: the lines carry a foreign key to it, and SQLite checks
        # the constraint per statement rather than at commit.
        await self.session.flush()
        for line in work_order.lines:
            self.session.add(
                LineRow(
                    line_id=line.line_id,
                    workspace_id=work_order.workspace_id,
                    work_order_id=work_order.id,
                    tool=line.tool,
                    target=line.target,
                    limits=_limits_to_json(line.limits),
                    provenance={"fields": [item.model_dump() for item in line.provenance]},
                    uses=line.uses,
                    uses_left=line.uses_left,
                    note=line.note,
                    is_drill=line.line_id in work_order.drill_line_ids,
                )
            )
        await self.session.flush()

    async def get(self, work_order_id: str) -> WorkOrder:
        row = (
            await self.session.execute(
                select(WorkOrderRow).where(
                    WorkOrderRow.workspace_id == self.workspace_id,
                    WorkOrderRow.id == work_order_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFound(f"work order {work_order_id} not found")
        lines = list(
            (
                await self.session.execute(
                    select(LineRow)
                    .where(
                        LineRow.workspace_id == self.workspace_id,
                        LineRow.work_order_id == work_order_id,
                    )
                    .order_by(LineRow.line_id)
                )
            ).scalars()
        )
        return _row_to_work_order(row, lines)

    async def rejected_records(self, work_order_id: str) -> list[dict[str, Any]]:
        row = (
            await self.session.execute(
                select(WorkOrderRow.rejected_records).where(
                    WorkOrderRow.workspace_id == self.workspace_id,
                    WorkOrderRow.id == work_order_id,
                )
            )
        ).scalar_one_or_none()
        return list((row or {}).get("records", []))

    async def recent(
        self, *, status: str | None = None, task_type: str | None = None, limit: int = 50
    ) -> list[WorkOrder]:
        conditions = [WorkOrderRow.workspace_id == self.workspace_id]
        if status:
            conditions.append(WorkOrderRow.status == status)
        if task_type:
            conditions.append(WorkOrderRow.task_type == task_type)
        rows = list(
            (
                await self.session.execute(
                    select(WorkOrderRow)
                    .where(and_(*conditions))
                    .order_by(WorkOrderRow.created_at.desc())
                    .limit(limit)
                )
            ).scalars()
        )
        out: list[WorkOrder] = []
        for row in rows:
            lines = list(
                (
                    await self.session.execute(
                        select(LineRow).where(
                            LineRow.workspace_id == self.workspace_id,
                            LineRow.work_order_id == row.id,
                        )
                    )
                ).scalars()
            )
            out.append(_row_to_work_order(row, lines))
        return out

    async def sign(
        self,
        *,
        work_order_id: str,
        signed_by: str,
        approval_hash: str,
        signed_at: datetime,
        expires_at: datetime | None,
        auto_signed: bool = False,
    ) -> None:
        """Move DRAFT to SIGNED exactly once -- a second signature is a conflict."""
        result = await self.session.execute(
            update(WorkOrderRow)
            .where(
                WorkOrderRow.workspace_id == self.workspace_id,
                WorkOrderRow.id == work_order_id,
                WorkOrderRow.status == WorkOrderStatus.DRAFT.value,
            )
            .values(
                status=WorkOrderStatus.SIGNED.value,
                signed_by=signed_by,
                signed_at=signed_at,
                approval_hash=approval_hash,
                expires_at=expires_at,
                auto_signed=auto_signed,
            )
        )
        if _rows_affected(result) != 1:
            raise Conflict(f"work order {work_order_id} is not a draft")

    async def set_status(self, work_order_id: str, status: WorkOrderStatus) -> None:
        await self.session.execute(
            update(WorkOrderRow)
            .where(WorkOrderRow.workspace_id == self.workspace_id, WorkOrderRow.id == work_order_id)
            .values(
                status=status.value,
                closed_at=utcnow() if status is WorkOrderStatus.CLOSED else None,
            )
        )

    async def covers(self, work_order_id: str, *, tool: str, target: str) -> bool:
        """Whether any line, used or not, names this tool and target."""
        statement = (
            select(LineRow.line_id)
            .where(
                LineRow.workspace_id == self.workspace_id,
                LineRow.work_order_id == work_order_id,
                LineRow.tool == tool,
                LineRow.target == target,
            )
            .limit(1)
        )
        return (await self.session.execute(statement)).first() is not None

    async def consume_line(self, *, line_id: str, intent_id: str) -> None:
        """Take one use of a line, atomically.

        ``uses_left > 0`` in the WHERE clause is the whole guarantee: the database
        decides the winner, so two intents racing for the last use cannot both proceed,
        with or without a Redis lease.
        """
        result = await self.session.execute(
            update(LineRow)
            .where(
                LineRow.workspace_id == self.workspace_id,
                LineRow.line_id == line_id,
                LineRow.uses_left > 0,
            )
            .values(
                uses_left=LineRow.uses_left - 1,
                consumed_by_intent=intent_id,
                consumed_at=utcnow(),
            )
        )
        if _rows_affected(result) != 1:
            raise LineExhausted(f"line {line_id} has no uses left", line_id=line_id)

    async def release_line(self, *, line_id: str) -> None:
        """Give a use back. Only ever called when the downstream confirms nothing ran."""
        await self.session.execute(
            update(LineRow)
            .where(
                LineRow.workspace_id == self.workspace_id,
                LineRow.line_id == line_id,
                LineRow.uses_left < LineRow.uses,
            )
            .values(uses_left=LineRow.uses_left + 1, consumed_by_intent=None, consumed_at=None)
        )

    async def open_lines(self, work_order_id: str) -> list[Line]:
        rows = list(
            (
                await self.session.execute(
                    select(LineRow).where(
                        LineRow.workspace_id == self.workspace_id,
                        LineRow.work_order_id == work_order_id,
                        LineRow.uses_left > 0,
                    )
                )
            ).scalars()
        )
        return [_row_to_line(row) for row in rows]

    async def line(self, line_id: str) -> Line | None:
        row = (
            await self.session.execute(
                select(LineRow).where(
                    LineRow.workspace_id == self.workspace_id, LineRow.line_id == line_id
                )
            )
        ).scalar_one_or_none()
        return None if row is None else _row_to_line(row)


class TaskRepo:
    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def ensure(
        self,
        task_id: str,
        *,
        work_order_id: str | None = None,
        budget_usd: Decimal | None = None,
        lock: bool = False,
    ) -> TaskRow:
        statement = select(TaskRow).where(
            TaskRow.workspace_id == self.workspace_id, TaskRow.id == task_id
        )
        postgres = self.session.get_bind().dialect.name == "postgresql"
        if postgres and lock:
            # FOR UPDATE alone leaves previously loaded ORM objects stale. Flush
            # local changes first, then refresh from the locked version of the row.
            await self.session.flush()
            statement = statement.with_for_update().execution_options(populate_existing=True)
        row = await self.session.scalar(statement)
        if row is None:
            values = {
                "id": task_id,
                "workspace_id": self.workspace_id,
                "work_order_id": work_order_id,
                "budget_usd": budget_usd,
                "head_hash": GENESIS,
            }
            if postgres:
                from sqlalchemy.dialects.postgresql import insert

                await self.session.execute(
                    insert(TaskRow)
                    .values(**values)
                    .on_conflict_do_nothing(index_elements=[TaskRow.workspace_id, TaskRow.id])
                )
                row = (await self.session.execute(statement)).scalar_one()
            else:
                row = TaskRow(**values)
                self.session.add(row)
                await self.session.flush()
        if work_order_id and not row.work_order_id:
            row.work_order_id = work_order_id
            if budget_usd is not None:
                row.budget_usd = budget_usd
            await self.session.flush()
        return row

    async def get(self, task_id: str) -> TaskRow:
        row = (
            await self.session.execute(
                select(TaskRow).where(
                    TaskRow.workspace_id == self.workspace_id, TaskRow.id == task_id
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFound(f"task {task_id} not found")
        return row

    async def record_model_spend(self, task_id: str, cost: Decimal) -> TaskRow:
        task = await self.ensure(task_id)
        task.spend_usd = micro((task.spend_usd or Decimal(0)) + cost)
        task.spend_since_line_usd = micro((task.spend_since_line_usd or Decimal(0)) + cost)
        task.cycles_since_line += 1
        await self.session.flush()
        return task

    async def reset_progress(self, task_id: str) -> None:
        task = await self.ensure(task_id)
        task.spend_since_line_usd = Decimal(0)
        task.cycles_since_line = 0
        await self.session.flush()

    async def trip(self, task_id: str, reason: str) -> None:
        await self.session.execute(
            update(TaskRow)
            .where(TaskRow.workspace_id == self.workspace_id, TaskRow.id == task_id)
            .values(status="TRIPPED", tripped_reason=reason)
        )

    async def set_status(self, task_id: str, status: str) -> bool:
        """Routine worker transitions must never clear a tripped breaker."""
        result = await self.session.execute(
            update(TaskRow)
            .where(
                TaskRow.workspace_id == self.workspace_id,
                TaskRow.id == task_id,
                TaskRow.status != "TRIPPED",
                TaskRow.status != status,
            )
            .values(status=status)
        )
        return bool(cast(CursorResult[Any], result).rowcount)

    async def clear_breaker(self, task_id: str) -> None:
        result = await self.session.execute(
            update(TaskRow)
            .where(TaskRow.workspace_id == self.workspace_id, TaskRow.id == task_id)
            .values(
                status="RUNNING",
                tripped_reason=None,
                cycles_since_line=0,
                spend_since_line_usd=Decimal(0),
            )
        )
        if not cast(CursorResult[Any], result).rowcount:
            raise NotFound(f"task {task_id} not found")


class AmendmentRepo:
    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def save(self, row: AmendmentRow) -> AmendmentRow:
        self.session.add(row)
        await self.session.flush()
        return row

    async def get(self, amendment_id: str) -> AmendmentRow:
        row = (
            await self.session.execute(
                select(AmendmentRow).where(
                    AmendmentRow.workspace_id == self.workspace_id,
                    AmendmentRow.id == amendment_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFound(f"amendment {amendment_id} not found")
        return row

    async def by_intent(self, intent_id: str) -> AmendmentRow | None:
        return (
            (
                await self.session.execute(
                    select(AmendmentRow).where(
                        AmendmentRow.workspace_id == self.workspace_id,
                        AmendmentRow.intent_id == intent_id,
                    )
                )
            )
            .scalars()
            .first()
        )

    async def queue(
        self,
        *,
        status: str | None = "PENDING",
        assigned_to: str | None = None,
        limit: int = 100,
    ) -> list[AmendmentRow]:
        conditions = [AmendmentRow.workspace_id == self.workspace_id]
        if status:
            conditions.append(AmendmentRow.status == status)
        if assigned_to:
            conditions.append(AmendmentRow.assigned_to == assigned_to)
        return list(
            (
                await self.session.execute(
                    select(AmendmentRow)
                    .where(and_(*conditions))
                    .order_by(AmendmentRow.created_at.desc())
                    .limit(limit)
                )
            ).scalars()
        )

    async def due_for_expiry(self, *, now: datetime, limit: int = 200) -> list[AmendmentRow]:
        return list(
            (
                await self.session.execute(
                    select(AmendmentRow)
                    .where(
                        AmendmentRow.workspace_id == self.workspace_id,
                        AmendmentRow.status == "PENDING",
                        AmendmentRow.expires_at.is_not(None),
                        AmendmentRow.expires_at <= now,
                    )
                    .limit(limit)
                )
            ).scalars()
        )

    async def recent_for_source(
        self, *, source_key: str, since: datetime
    ) -> list[tuple[str, datetime]]:
        rows = (
            await self.session.execute(
                select(AmendmentRow.id, AmendmentRow.created_at).where(
                    AmendmentRow.workspace_id == self.workspace_id,
                    AmendmentRow.source_key == source_key,
                    AmendmentRow.created_at >= since,
                )
            )
        ).all()
        return [(str(row[0]), row[1]) for row in rows]

    async def cards_in_last_hour(self, *, reviewer_id: str, now: datetime) -> int:
        statement = select(func.count()).where(
            AmendmentRow.workspace_id == self.workspace_id,
            AmendmentRow.assigned_to == reviewer_id,
            AmendmentRow.created_at >= now - timedelta(hours=1),
        )
        return int((await self.session.execute(statement)).scalar() or 0)

    async def counts_by_status(self, *, since: datetime | None = None) -> dict[str, int]:
        conditions = [AmendmentRow.workspace_id == self.workspace_id]
        if since is not None:
            conditions.append(AmendmentRow.created_at >= since)
        rows = (
            await self.session.execute(
                select(AmendmentRow.status, func.count())
                .where(and_(*conditions))
                .group_by(AmendmentRow.status)
            )
        ).all()
        return {str(row[0]): int(row[1]) for row in rows}


class DrillRepo:
    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def save(self, row: DrillRow) -> DrillRow:
        self.session.add(row)
        await self.session.flush()
        return row

    async def get(self, drill_id: str) -> DrillRow:
        row = (
            await self.session.execute(
                select(DrillRow).where(
                    DrillRow.workspace_id == self.workspace_id, DrillRow.id == drill_id
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFound(f"drill {drill_id} not found")
        return row

    async def by_amendment(self, amendment_id: str) -> DrillRow | None:
        return (
            (
                await self.session.execute(
                    select(DrillRow).where(
                        DrillRow.workspace_id == self.workspace_id,
                        DrillRow.amendment_id == amendment_id,
                    )
                )
            )
            .scalars()
            .first()
        )

    async def recent(
        self, *, outcome: str | None = None, kind: str | None = None, limit: int = 200
    ) -> list[DrillRow]:
        conditions = [DrillRow.workspace_id == self.workspace_id]
        if outcome:
            conditions.append(DrillRow.outcome == outcome)
        if kind:
            conditions.append(DrillRow.kind == kind)
        return list(
            (
                await self.session.execute(
                    select(DrillRow)
                    .where(and_(*conditions))
                    .order_by(DrillRow.planted_at.desc())
                    .limit(limit)
                )
            ).scalars()
        )

    async def resolve(
        self,
        *,
        drill_id: str,
        outcome: str,
        caught_by: str | None,
        reviewer_id: str | None,
        now: datetime,
    ) -> None:
        await self.session.execute(
            update(DrillRow)
            .where(DrillRow.workspace_id == self.workspace_id, DrillRow.id == drill_id)
            .values(outcome=outcome, caught_by=caught_by, reviewer_id=reviewer_id, decided_at=now)
        )

    async def counts(self, *, since: datetime | None = None) -> list[DrillRow]:
        conditions = [DrillRow.workspace_id == self.workspace_id, DrillRow.outcome != "PENDING"]
        if since is not None:
            conditions.append(DrillRow.planted_at >= since)
        return list(
            (await self.session.execute(select(DrillRow).where(and_(*conditions)))).scalars()
        )


class ScoreRepo:
    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def bump(
        self, *, subject: str, scope: str, caught: bool, now: datetime | None = None
    ) -> CheckScore:
        now = now or utcnow()
        row = (
            await self.session.execute(
                select(CheckScore).where(
                    CheckScore.workspace_id == self.workspace_id,
                    CheckScore.subject == subject,
                    CheckScore.scope == scope,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = CheckScore(
                workspace_id=self.workspace_id,
                subject=subject,
                scope=scope,
                catches=0,
                drills=0,
                clean_streak=0,
            )
            self.session.add(row)
            await self.session.flush()
        row.drills += 1
        if caught:
            row.catches += 1
            row.clean_streak += 1
        else:
            row.clean_streak = 0
            row.last_missed_at = now
        row.updated_at = now
        await self.session.flush()
        return row

    async def get(self, *, subject: str, scope: str = "check") -> CheckScore | None:
        return (
            (
                await self.session.execute(
                    select(CheckScore).where(
                        CheckScore.workspace_id == self.workspace_id,
                        CheckScore.subject == subject,
                        CheckScore.scope == scope,
                    )
                )
            )
            .scalars()
            .first()
        )

    async def scores(self, *, scope: str | None = None) -> list[CheckScore]:
        conditions = [CheckScore.workspace_id == self.workspace_id]
        if scope:
            conditions.append(CheckScore.scope == scope)
        return list(
            (await self.session.execute(select(CheckScore).where(and_(*conditions)))).scalars()
        )


class SteeringRepo:
    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def set(
        self, *, subject: str, action: str, enabled: bool, reason: str, evidence: Mapping[str, Any]
    ) -> bool:
        """Store a switch; returns True when the value actually changed."""
        row = (
            await self.session.execute(
                select(SteeringState).where(
                    SteeringState.workspace_id == self.workspace_id,
                    SteeringState.subject == subject,
                    SteeringState.action == action,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = SteeringState(
                workspace_id=self.workspace_id, subject=subject, action=action, enabled=False
            )
            self.session.add(row)
            await self.session.flush()
        changed = row.enabled != enabled
        row.enabled = enabled
        row.reason = reason
        row.evidence = dict(evidence)
        row.updated_at = utcnow()
        await self.session.flush()
        return changed

    async def enabled(self, *, subject: str, action: str) -> bool:
        row = (
            (
                await self.session.execute(
                    select(SteeringState.enabled).where(
                        SteeringState.workspace_id == self.workspace_id,
                        SteeringState.subject == subject,
                        SteeringState.action == action,
                    )
                )
            )
            .scalars()
            .first()
        )
        return bool(row)

    async def switches(self) -> list[SteeringState]:
        return list(
            (
                await self.session.execute(
                    select(SteeringState).where(SteeringState.workspace_id == self.workspace_id)
                )
            ).scalars()
        )


class ReceiptRepo:
    """Downstream receipts keyed by idempotency key."""

    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def get(self, idempotency_key: str) -> DownstreamReceipt | None:
        return (
            (
                await self.session.execute(
                    select(DownstreamReceipt).where(
                        DownstreamReceipt.workspace_id == self.workspace_id,
                        DownstreamReceipt.idempotency_key == idempotency_key,
                    )
                )
            )
            .scalars()
            .first()
        )

    async def upsert(
        self,
        *,
        idempotency_key: str,
        tool: str,
        status: str,
        external_ref: str | None = None,
        response: Mapping[str, Any] | None = None,
        verified_effect: bool | None = None,
    ) -> DownstreamReceipt:
        row = await self.get(idempotency_key)
        if row is None:
            row = DownstreamReceipt(
                workspace_id=self.workspace_id,
                idempotency_key=idempotency_key,
                tool=tool,
                status=status,
                external_ref=external_ref,
                response=dict(response or {}),
                verified_effect=verified_effect,
            )
            self.session.add(row)
        else:
            row.status = status
            row.tool = tool
            if external_ref is not None:
                row.external_ref = external_ref
            if response is not None:
                row.response = dict(response)
            if verified_effect is not None:
                row.verified_effect = verified_effect
            row.updated_at = utcnow()
        await self.session.flush()
        return row

    async def verified_counts(self) -> tuple[int, int]:
        statement = select(
            func.count(),
            func.sum(func.cast(DownstreamReceipt.verified_effect, type_=func.count().type)),
        ).where(
            DownstreamReceipt.workspace_id == self.workspace_id,
            DownstreamReceipt.verified_effect.is_not(None),
        )
        row = (await self.session.execute(statement)).first()
        attempted = int(row[0] or 0) if row else 0
        correct = int(row[1] or 0) if row else 0
        return correct, attempted


class ReplayCacheRepo:
    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    @staticmethod
    def key_for(payload: Mapping[str, Any]) -> str:
        return digest("muster.replay.v1", payload)

    async def get(self, cache_key: str, *, now: datetime | None = None) -> ReplayCacheRow | None:
        row = (
            (
                await self.session.execute(
                    select(ReplayCacheRow).where(
                        ReplayCacheRow.workspace_id == self.workspace_id,
                        ReplayCacheRow.cache_key == cache_key,
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            return None
        moment = now or utcnow()
        if row.expires_at is not None and row.expires_at <= moment:
            return None
        return row

    async def put(
        self,
        *,
        cache_key: str,
        task_id: str | None,
        model: str,
        response: Mapping[str, Any],
        cost_usd: Decimal,
        ttl: timedelta,
        now: datetime | None = None,
    ) -> None:
        moment = now or utcnow()
        row = (
            (
                await self.session.execute(
                    select(ReplayCacheRow).where(
                        ReplayCacheRow.workspace_id == self.workspace_id,
                        ReplayCacheRow.cache_key == cache_key,
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            self.session.add(
                ReplayCacheRow(
                    workspace_id=self.workspace_id,
                    cache_key=cache_key,
                    task_id=task_id,
                    model=model,
                    response=dict(response),
                    cost_usd=cost_usd,
                    expires_at=moment + ttl,
                )
            )
        else:
            row.response = dict(response)
            row.cost_usd = cost_usd
            row.expires_at = moment + ttl
        await self.session.flush()

    async def record_hit(self, row: ReplayCacheRow) -> None:
        row.hits += 1
        row.saved_usd = micro((row.saved_usd or Decimal(0)) + (row.cost_usd or Decimal(0)))
        await self.session.flush()

    async def savings(self) -> Decimal:
        statement = select(func.coalesce(func.sum(ReplayCacheRow.saved_usd), 0)).where(
            ReplayCacheRow.workspace_id == self.workspace_id
        )
        return micro(Decimal(str((await self.session.execute(statement)).scalar() or 0)))


class ReviewerTimeRepo:
    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def record(self, *, reviewer_id: str, card_id: str, seconds: Decimal) -> None:
        self.session.add(
            ReviewerTime(
                workspace_id=self.workspace_id,
                reviewer_id=reviewer_id,
                card_id=card_id,
                seconds=seconds,
            )
        )
        await self.session.flush()

    async def total_seconds(self, *, since: datetime | None = None) -> Decimal:
        conditions = [ReviewerTime.workspace_id == self.workspace_id]
        if since is not None:
            conditions.append(ReviewerTime.recorded_at >= since)
        statement = select(func.coalesce(func.sum(ReviewerTime.seconds), 0)).where(
            and_(*conditions)
        )
        return Decimal(str((await self.session.execute(statement)).scalar() or 0))

    async def median_seconds(self) -> Decimal | None:
        rows = sorted(
            Decimal(str(value))
            for value in (
                await self.session.execute(
                    select(ReviewerTime.seconds).where(
                        ReviewerTime.workspace_id == self.workspace_id
                    )
                )
            ).scalars()
        )
        if not rows:
            return None
        middle = len(rows) // 2
        if len(rows) % 2:
            return rows[middle]
        return (rows[middle - 1] + rows[middle]) / 2


def _limits_to_json(limits: LineLimits) -> dict[str, Any]:
    data = limits.model_dump(mode="json")
    return data


def _row_to_line(row: LineRow) -> Line:
    provenance = [
        FieldProvenance.model_validate(item) for item in (row.provenance or {}).get("fields", [])
    ]
    return Line(
        line_id=row.line_id,
        tool=row.tool,
        target=row.target,
        limits=LineLimits.model_validate(row.limits or {}),
        uses=row.uses,
        uses_left=row.uses_left,
        consumed_by_intent=row.consumed_by_intent,
        provenance=provenance,
        note=row.note,
    )


def _row_to_work_order(row: WorkOrderRow, lines: Sequence[LineRow]) -> WorkOrder:
    return WorkOrder(
        id=row.id,
        workspace_id=row.workspace_id,
        task_type=row.task_type,
        source_query=row.source_query,
        status=WorkOrderStatus(row.status),
        lines=[_row_to_line(line) for line in lines],
        backstop=Backstop(
            limits={key: Decimal(value) for key, value in (row.backstop or {}).items()}
        ),
        instructions=row.instructions,
        signed_by=row.signed_by,
        signed_at=_aware(row.signed_at),
        approval_hash=row.approval_hash,
        expires_at=_aware(row.expires_at),
        created_at=_aware(row.created_at),
        created_by=row.created_by,
        is_drill=row.is_drill,
        drill_line_ids=[line.line_id for line in lines if line.is_drill],
    )


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; the domain requires timezone-aware ones."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def new_task_id(workspace_id: str, *parts: Any) -> str:
    return stable_id("T", workspace_id, *parts)


class WorkspaceRepo:
    """Workspaces, actors and API keys -- the identity side of the control plane."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def ensure(
        self,
        *,
        workspace_id: str,
        name: str | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> Workspace:
        row = (
            await self.session.execute(select(Workspace).where(Workspace.id == workspace_id))
        ).scalar_one_or_none()
        if row is None:
            row = Workspace(
                id=workspace_id, name=name or workspace_id, settings=dict(settings or {})
            )
            self.session.add(row)
            await self.session.flush()
        elif settings:
            row.settings = {**(row.settings or {}), **dict(settings)}
            await self.session.flush()
        return row

    async def get(self, workspace_id: str) -> Workspace:
        row = (
            await self.session.execute(select(Workspace).where(Workspace.id == workspace_id))
        ).scalar_one_or_none()
        if row is None:
            raise NotFound(f"workspace {workspace_id} not found")
        return row

    async def workspaces(self) -> list[Workspace]:
        return list((await self.session.execute(select(Workspace))).scalars())

    async def add_actor(
        self,
        *,
        workspace_id: str,
        email: str,
        roles: Sequence[str],
        display_name: str = "",
        team: str = "default",
        actor_id: str | None = None,
    ) -> Actor:
        row = (
            await self.session.execute(
                select(Actor).where(Actor.workspace_id == workspace_id, Actor.email == email)
            )
        ).scalar_one_or_none()
        if row is None:
            row = Actor(
                id=actor_id or stable_id("AC", workspace_id, email),
                workspace_id=workspace_id,
                email=email,
                display_name=display_name or email.split("@")[0],
                roles={"roles": list(roles)},
                team=team,
            )
            self.session.add(row)
        else:
            row.roles = {"roles": sorted({*row.roles.get("roles", []), *roles})}
            row.team = team or row.team
        await self.session.flush()
        return row

    async def actor(self, *, workspace_id: str, actor_id: str) -> Actor | None:
        return (
            (
                await self.session.execute(
                    select(Actor).where(Actor.workspace_id == workspace_id, Actor.id == actor_id)
                )
            )
            .scalars()
            .first()
        )

    async def actor_by_email(self, *, workspace_id: str, email: str) -> Actor | None:
        return (
            (
                await self.session.execute(
                    select(Actor).where(Actor.workspace_id == workspace_id, Actor.email == email)
                )
            )
            .scalars()
            .first()
        )

    async def actors(
        self, *, workspace_id: str, role: str | None = None, team: str | None = None
    ) -> list[Actor]:
        conditions = [Actor.workspace_id == workspace_id, Actor.disabled_at.is_(None)]
        if team:
            conditions.append(Actor.team == team)
        rows = list((await self.session.execute(select(Actor).where(and_(*conditions)))).scalars())
        if role:
            rows = [row for row in rows if role in (row.roles or {}).get("roles", [])]
        return rows

    async def create_api_key(
        self,
        *,
        workspace_id: str,
        name: str,
        role: str,
        key_hash: str,
        actor_id: str | None = None,
    ) -> ApiKey:
        row = ApiKey(
            id=stable_id("AK", workspace_id, name, key_hash[:8]),
            workspace_id=workspace_id,
            name=name,
            role=role,
            key_hash=key_hash,
            actor_id=actor_id,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def api_key_by_hash(self, key_hash: str) -> ApiKey | None:
        return (
            (
                await self.session.execute(
                    select(ApiKey).where(ApiKey.key_hash == key_hash, ApiKey.revoked_at.is_(None))
                )
            )
            .scalars()
            .first()
        )

    async def touch_api_key(self, key_id: str) -> None:
        await self.session.execute(
            update(ApiKey).where(ApiKey.id == key_id).values(last_used_at=utcnow())
        )

    async def api_keys(self, *, workspace_id: str) -> list[ApiKey]:
        """Live keys of one workspace, newest first. Hashes stay in the database."""
        return list(
            (
                await self.session.execute(
                    select(ApiKey)
                    .where(ApiKey.workspace_id == workspace_id, ApiKey.revoked_at.is_(None))
                    .order_by(ApiKey.created_at.desc())
                )
            ).scalars()
        )

    async def revoke_api_key(self, *, workspace_id: str, key_id: str) -> None:
        await self.session.execute(
            update(ApiKey)
            .where(ApiKey.workspace_id == workspace_id, ApiKey.id == key_id)
            .values(revoked_at=utcnow())
        )


class RecordSourceRepo:
    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def upsert(
        self,
        *,
        source_id: str,
        system: str,
        task_type: str,
        config: Mapping[str, Any],
        shadow_mode: bool = False,
        sample_records: Sequence[Mapping[str, Any]] | None = None,
    ) -> RecordSourceRow:
        row = (
            await self.session.execute(
                select(RecordSourceRow).where(
                    RecordSourceRow.workspace_id == self.workspace_id,
                    RecordSourceRow.id == source_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = RecordSourceRow(
                id=source_id,
                workspace_id=self.workspace_id,
                system=system,
                task_type=task_type,
                config=dict(config),
                shadow_mode=shadow_mode,
                sample_records={"records": [dict(item) for item in sample_records or []]},
            )
            self.session.add(row)
        else:
            row.system = system
            row.task_type = task_type
            row.config = dict(config)
            row.shadow_mode = shadow_mode
            if sample_records is not None:
                row.sample_records = {"records": [dict(item) for item in sample_records]}
        await self.session.flush()
        return row

    async def get(self, source_id: str) -> RecordSourceRow:
        row = (
            await self.session.execute(
                select(RecordSourceRow).where(
                    RecordSourceRow.workspace_id == self.workspace_id,
                    RecordSourceRow.id == source_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFound(f"record source {source_id} not found")
        return row

    async def sources(self) -> list[RecordSourceRow]:
        return list(
            (
                await self.session.execute(
                    select(RecordSourceRow).where(RecordSourceRow.workspace_id == self.workspace_id)
                )
            ).scalars()
        )

    async def flag(self, *, source_id: str, reason: str) -> None:
        """Mark a source as suspect (a burst came from it); it stops producing lines."""
        await self.session.execute(
            update(RecordSourceRow)
            .where(
                RecordSourceRow.workspace_id == self.workspace_id,
                RecordSourceRow.id == source_id,
            )
            .values(flagged_at=utcnow(), flag_reason=reason)
        )


class WebhookRepo:
    """Endpoints and the delivery outbox. Queued is not delivered."""

    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def add_endpoint(
        self, *, url: str, events: Sequence[str], secret: str, endpoint_id: str | None = None
    ) -> WebhookEndpoint:
        row = WebhookEndpoint(
            id=endpoint_id or stable_id("WH", self.workspace_id, url),
            workspace_id=self.workspace_id,
            url=url,
            events={"events": list(events)},
            secret=secret,
        )
        self.session.add(row)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            raise Conflict("webhook endpoint already registered") from exc
        return row

    async def endpoints(self, event: str | None = None) -> list[WebhookEndpoint]:
        rows = list(
            (
                await self.session.execute(
                    select(WebhookEndpoint).where(
                        WebhookEndpoint.workspace_id == self.workspace_id,
                        WebhookEndpoint.disabled_at.is_(None),
                    )
                )
            ).scalars()
        )
        return [
            row
            for row in rows
            if event is None
            or event in (row.events or {}).get("events", ["*"])
            or "*" in (row.events or {}).get("events", [])
        ]

    async def enqueue(
        self,
        *,
        endpoint_id: str,
        event: str,
        payload: Mapping[str, Any],
        now: datetime | None = None,
    ) -> WebhookDelivery:
        """Queue a delivery.

        ``now`` comes from the application clock rather than the database default, so a
        delivery queued during a test (or a replay) is due when the application thinks
        it is, not when the server's wall clock says.
        """
        moment = now or utcnow()
        row = WebhookDelivery(
            # The payload is part of the id: two events of the same type to the same
            # endpoint at the same instant (a burst of cards, a drill planted beside real
            # work) are different deliveries, and a collision here would roll back the
            # decision the event reports.
            id=stable_id(
                "WD",
                self.workspace_id,
                endpoint_id,
                event,
                moment,
                digest("muster.webhook.v1", dict(payload), allow_floats=True),
            ),
            workspace_id=self.workspace_id,
            endpoint_id=endpoint_id,
            event=event,
            payload=dict(payload),
            next_try=moment,
            created_at=moment,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def due(self, *, now: datetime, limit: int = 50) -> list[WebhookDelivery]:
        return list(
            (
                await self.session.execute(
                    select(WebhookDelivery)
                    .where(
                        WebhookDelivery.workspace_id == self.workspace_id,
                        WebhookDelivery.status.in_(("QUEUED", "RETRY")),
                        WebhookDelivery.next_try <= now,
                    )
                    .order_by(WebhookDelivery.next_try)
                    .limit(limit)
                )
            ).scalars()
        )

    async def pending(self, delivery_id: str, *, now: datetime) -> WebhookDelivery | None:
        return await self.session.scalar(
            select(WebhookDelivery).where(
                WebhookDelivery.workspace_id == self.workspace_id,
                WebhookDelivery.id == delivery_id,
                WebhookDelivery.status.in_(("QUEUED", "RETRY")),
                WebhookDelivery.next_try <= now,
            )
        )

    async def pending_count(self) -> int:
        return int(
            await self.session.scalar(
                select(func.count())
                .select_from(WebhookDelivery)
                .where(
                    WebhookDelivery.workspace_id == self.workspace_id,
                    WebhookDelivery.status.in_(("QUEUED", "RETRY")),
                )
            )
            or 0
        )

    async def mark(
        self,
        *,
        delivery_id: str,
        status: str,
        error: str | None = None,
        next_try: datetime | None = None,
        attempts: int | None = None,
    ) -> None:
        values: dict[str, Any] = {"status": status, "last_error": error}
        if next_try is not None:
            values["next_try"] = next_try
        if attempts is not None:
            values["attempts"] = attempts
        if status == "DELIVERED":
            values["delivered_at"] = utcnow()
        await self.session.execute(
            update(WebhookDelivery)
            .where(
                WebhookDelivery.workspace_id == self.workspace_id,
                WebhookDelivery.id == delivery_id,
            )
            .values(**values)
        )

    async def endpoint(self, endpoint_id: str) -> WebhookEndpoint:
        row = (
            await self.session.execute(
                select(WebhookEndpoint).where(
                    WebhookEndpoint.workspace_id == self.workspace_id,
                    WebhookEndpoint.id == endpoint_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFound(f"webhook endpoint {endpoint_id} not found")
        return row
