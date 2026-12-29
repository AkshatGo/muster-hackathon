"""Building and signing work orders."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError

from muster.clock import SYSTEM_CLOCK, Clock
from muster.core.canonical import approval_hash
from muster.core.models import Role, WorkOrder, WorkOrderStatus
from muster.core.records import (
    BuildResult,
    RecordRuleError,
    RecordSource,
    build_line,
    build_work_order,
)
from muster.core.signing import PlanSigner
from muster.core.workorder import verify_signature
from muster.errors import Conflict, Forbidden, NotFound, WorkOrderState
from muster.journal.chain import EntryType
from muster.journal.db import Database
from muster.journal.repo import (
    JournalRepo,
    RecordSourceRepo,
    ScoreRepo,
    SteeringRepo,
    TaskRepo,
    WorkOrderRepo,
)
from muster.logging import get_logger
from muster.webhooks.emitter import EventEmitter, WebhookEvent

logger = get_logger(__name__)

DEFAULT_WORK_ORDER_TTL = timedelta(hours=8)


class RecordFetcher:
    """Where records come from.

    Deliberately an interface: a design partner plugs in Shopify, Stripe or an ERP, and
    the trusted-record rule is applied to whatever it returns. The seeded fetcher used
    by the demo kit and the tests implements the same contract.
    """

    async def fetch(
        self, *, source: RecordSource, workspace_id: str, limit: int = 100
    ) -> list[dict[str, Any]]:  # pragma: no cover - interface
        raise NotImplementedError


class StaticRecordFetcher(RecordFetcher):
    """Records held in memory, keyed by source id -- demo kit, tests, replays."""

    def __init__(self, records: Mapping[str, Sequence[Mapping[str, Any]]] | None = None) -> None:
        self._records: dict[str, list[dict[str, Any]]] = {
            key: [dict(item) for item in value] for key, value in (records or {}).items()
        }

    def put(self, source_id: str, records: Sequence[Mapping[str, Any]]) -> None:
        self._records[source_id] = [dict(item) for item in records]

    async def fetch(
        self, *, source: RecordSource, workspace_id: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        return [dict(item) for item in self._records.get(source.id, [])][:limit]


class SeededRecordFetcher(RecordFetcher):
    """Reads records seeded onto the record source itself.

    This is what makes a freshly deployed stack demonstrable: ``muster seed`` stores a
    handful of returns, and a work order can be built from them through the API. It is
    explicitly not a connector -- a real deployment supplies a fetcher that reads its own
    system of record, and leaves the seeded records empty.
    """

    def __init__(self, database: Database) -> None:
        self.database = database

    async def fetch(
        self, *, source: RecordSource, workspace_id: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        async with self.database.read_session(workspace_id) as session:
            try:
                row = await RecordSourceRepo(session, workspace_id).get(source.id)
            except NotFound:
                return []
            return [dict(item) for item in (row.sample_records or {}).get("records", [])][:limit]


class WorkOrderService:
    def __init__(
        self,
        *,
        database: Database,
        fetcher: RecordFetcher | None = None,
        clock: Clock = SYSTEM_CLOCK,
        signer: PlanSigner | None = None,
    ) -> None:
        self.database = database
        self.signer = signer
        self.fetcher = fetcher or StaticRecordFetcher()
        self.clock = clock

    async def register_source(
        self,
        *,
        workspace_id: str,
        source: RecordSource,
        shadow_mode: bool = False,
        sample_records: Sequence[Mapping[str, Any]] | None = None,
    ) -> None:
        """Store a record source. Policy changes roll out in shadow mode first."""
        async with self.database.session(workspace_id) as session:
            await RecordSourceRepo(session, workspace_id).upsert(
                source_id=source.id,
                system=source.system,
                task_type=source.task_type,
                config=source.model_dump(mode="json"),
                shadow_mode=shadow_mode,
                sample_records=sample_records,
            )

    async def source(self, *, workspace_id: str, source_id: str) -> RecordSource:
        async with self.database.read_session(workspace_id) as session:
            row = await RecordSourceRepo(session, workspace_id).get(source_id)
            if row.flagged_at is not None:
                raise Forbidden(
                    f"record source {source_id} is flagged and cannot produce lines: "
                    f"{row.flag_reason}",
                    source_id=source_id,
                )
            return RecordSource.model_validate(row.config)

    async def is_shadow(self, *, workspace_id: str, source_id: str | None) -> bool:
        """Whether a source is still rolling out in shadow mode."""
        if not source_id:
            return False
        async with self.database.read_session(workspace_id) as session:
            try:
                row = await RecordSourceRepo(session, workspace_id).get(source_id)
            except NotFound:
                return False
            return bool(row.shadow_mode)

    async def sources(self, *, workspace_id: str) -> list[dict[str, Any]]:
        async with self.database.read_session(workspace_id) as session:
            rows = await RecordSourceRepo(session, workspace_id).sources()
            return [
                {
                    "id": row.id,
                    "system": row.system,
                    "task_type": row.task_type,
                    "shadow_mode": row.shadow_mode,
                    "flagged_at": row.flagged_at.isoformat() if row.flagged_at else None,
                    "flag_reason": row.flag_reason,
                }
                for row in rows
            ]

    async def build(
        self,
        *,
        workspace_id: str,
        source_id: str,
        created_by: str,
        limit: int = 100,
        ttl: timedelta | None = None,
        instructions: str = "",
        records: Sequence[Mapping[str, Any]] | None = None,
    ) -> BuildResult:
        """Build a draft from records only -- before the agent reads any message."""
        source = await self.source(workspace_id=workspace_id, source_id=source_id)
        now = self.clock.now()
        rows = (
            [dict(record) for record in records]
            if records is not None
            else await self.fetcher.fetch(source=source, workspace_id=workspace_id, limit=limit)
        )
        result = build_work_order(
            source=source,
            records=rows,
            workspace_id=workspace_id,
            now=now,
            created_by=created_by,
            expires_at=now + (ttl or DEFAULT_WORK_ORDER_TTL),
            instructions=instructions or _default_instructions(source),
        )
        shadow = await self.is_shadow(workspace_id=workspace_id, source_id=source.id)
        try:
            await self._persist(
                workspace_id=workspace_id,
                result=result,
                source=source,
                created_by=created_by,
                shadow=shadow,
            )
        except IntegrityError as exc:
            # Work order ids are derived from their contents, which is what makes a
            # build reproducible. The cost is that two identical builds at the same
            # instant collide, which is almost always a double submit -- so say that,
            # rather than surfacing a database error.
            raise Conflict(
                "a work order was already built from this source with the same records "
                "at this instant; reuse that draft rather than building another",
                source_id=source.id,
                work_order_id=result.work_order.id,
            ) from exc
        logger.info(
            "work order built",
            work_order_id=result.work_order.id,
            lines=len(result.work_order.lines),
            rejected=len(result.rejected),
        )
        return result

    async def _persist(
        self,
        *,
        workspace_id: str,
        result: BuildResult,
        source: RecordSource,
        created_by: str,
        shadow: bool,
    ) -> None:
        async with self.database.session(workspace_id) as session:
            await WorkOrderRepo(session, workspace_id).save(
                result.work_order,
                source_id=source.id,
                rejected=[item.model_dump() for item in result.rejected],
            )
            await TaskRepo(session, workspace_id).ensure(
                _task_id_for(result.work_order), work_order_id=result.work_order.id
            )
            await JournalRepo(session, workspace_id).append(
                task_id=_task_id_for(result.work_order),
                entry_type=EntryType.WORK_ORDER_BUILT,
                payload={
                    "work_order_id": result.work_order.id,
                    "source_id": source.id,
                    "lines": len(result.work_order.lines),
                    "rejected": [item.model_dump() for item in result.rejected],
                    "backstop": {
                        key: str(value) for key, value in result.work_order.backstop.limits.items()
                    },
                    # A shadow build records what the new rule *would* have admitted,
                    # which is the whole point of rolling a policy change out this way.
                    "shadow": shadow,
                },
                work_order_id=result.work_order.id,
                actor_id=created_by,
            )

    async def get(self, *, workspace_id: str, work_order_id: str) -> WorkOrder:
        async with self.database.read_session(workspace_id) as session:
            return await WorkOrderRepo(session, workspace_id).get(work_order_id)

    async def detail(self, *, workspace_id: str, work_order_id: str) -> dict[str, Any]:
        """Everything the sign screen needs, including why records were left out."""
        async with self.database.read_session(workspace_id) as session:
            repo = WorkOrderRepo(session, workspace_id)
            work_order = await repo.get(work_order_id)
            rejected = await repo.rejected_records(work_order_id)
        to_sign = None
        if work_order.status is WorkOrderStatus.DRAFT and work_order.expires_at is not None:
            to_sign = _binding(work_order, expires_at=work_order.expires_at)
        return {
            "work_order": _work_order_json(work_order),
            # Send this back as ``expected_hash`` to sign exactly what was on screen.
            "hash_to_sign": to_sign,
            "rejected_records": rejected,
            "signature_verifies": verify_signature(work_order),
        }

    async def recent(
        self, *, workspace_id: str, status: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        async with self.database.read_session(workspace_id) as session:
            orders = await WorkOrderRepo(session, workspace_id).recent(status=status, limit=limit)
        return [_work_order_json(order) for order in orders]

    async def sign(
        self,
        *,
        workspace_id: str,
        work_order_id: str,
        signer: str,
        signer_roles: Sequence[str],
        expected_hash: str | None = None,
        auto_signed: bool = False,
    ) -> dict[str, Any]:
        """Sign the whole list once.

        The signature covers the lines and both ceilings as they stand; the client may
        pass the hash it displayed, and a mismatch means the draft changed under the
        reviewer -- so the signature is refused rather than silently applied.
        """
        if not auto_signed and not _can_sign(signer_roles):
            raise Forbidden("signing requires the signer or admin role", actor=signer)

        now = self.clock.now()
        async with self.database.session(workspace_id) as session:
            orders = WorkOrderRepo(session, workspace_id)
            work_order = await orders.get(work_order_id)
            if work_order.status is not WorkOrderStatus.DRAFT:
                raise WorkOrderState(f"work order is {work_order.status}, not DRAFT")
            if work_order.created_by == signer and not auto_signed and len(signer_roles) == 1:
                # Separation of duties is about amendments, but a build-and-sign by the
                # same automation is worth recording explicitly.
                logger.info("self-signed work order", work_order_id=work_order_id, signer=signer)
            if not work_order.lines:
                raise WorkOrderState("a work order with no lines authorises nothing")
            if await self.is_shadow(
                workspace_id=workspace_id, source_id=await self._source_id(session, work_order_id)
            ):
                raise WorkOrderState(
                    "this record source is still in shadow mode: its work orders are "
                    "evaluated and journalled but cannot be signed",
                    work_order_id=work_order_id,
                )

            expires_at = work_order.expires_at or now + DEFAULT_WORK_ORDER_TTL
            binding = _binding(work_order, expires_at=expires_at)
            if expected_hash and expected_hash != binding:
                raise Conflict(
                    "the work order changed since it was displayed; review it again",
                    expected=expected_hash,
                    actual=binding,
                )
            signature = self.signer.sign(binding) if self.signer is not None else None
            await orders.sign(
                work_order_id=work_order_id,
                signed_by=signer,
                approval_hash=binding,
                signed_at=now,
                expires_at=expires_at,
                auto_signed=auto_signed,
            )
            await JournalRepo(session, workspace_id).append(
                task_id=_task_id_for(work_order),
                entry_type=EntryType.WORK_ORDER_SIGNED,
                payload={
                    "work_order_id": work_order.id,
                    "signed_by": signer,
                    "approval_hash": binding,
                    "expires_at": expires_at.isoformat(),
                    "lines": len(work_order.lines),
                    "auto_signed": auto_signed,
                    **({"signature": signature} if signature else {}),
                },
                work_order_id=work_order.id,
                actor_id=signer,
            )
            await EventEmitter(session, workspace_id, clock=self.clock).emit(
                WebhookEvent.WORK_ORDER_SIGNED,
                {
                    "work_order_id": work_order.id,
                    "signed_by": signer,
                    "lines": len(work_order.lines),
                    "expires_at": expires_at.isoformat(),
                },
            )
        return {
            "work_order_id": work_order_id,
            "approval_hash": binding,
            "signature": signature,
            "signed_by": signer,
            "signed_at": now.isoformat(),
            "expires_at": expires_at.isoformat(),
        }

    async def trusted_facts(
        self, *, workspace_id: str, work_order_id: str, tool: str, target: str
    ) -> dict[str, Any] | None:
        """What the system of record says about an action that is not on the list.

        Read by Muster itself, never supplied by the agent. Only a record a trusted
        process wrote counts: the same eligibility rule that builds the list decides
        whether a late arrival may vouch for a new action.
        """
        async with self.database.read_session(workspace_id) as session:
            source_id = await self._source_id(session, work_order_id)
        if source_id is None:
            return None
        source = await self.source(workspace_id=workspace_id, source_id=source_id)
        templates = [item for item in source.templates if item.tool == tool]
        if not templates:
            return None
        now = self.clock.now()
        for record in await self.fetcher.fetch(source=source, workspace_id=workspace_id):
            for template in templates:
                try:
                    line = build_line(
                        source=source, template=template, record=record, work_order_id=work_order_id
                    )
                except RecordRuleError:
                    continue
                if line.target != target:
                    continue
                if source.eligibility.ineligibility_reason(record, now=now):
                    return None
                facts = dict(line.limits.equals)
                if line.limits.max_amount is not None:
                    facts["max_amount"] = line.limits.max_amount
                return facts
        return None

    async def source_of(self, *, workspace_id: str, work_order_id: str) -> str | None:
        """Which record source a work order was built from."""
        async with self.database.read_session(workspace_id) as session:
            return await self._source_id(session, work_order_id)

    async def _source_id(self, session: Any, work_order_id: str) -> str | None:
        from sqlalchemy import select

        from muster.journal.models import WorkOrderRow

        found = (
            (
                await session.execute(
                    select(WorkOrderRow.source_id).where(WorkOrderRow.id == work_order_id)
                )
            )
            .scalars()
            .first()
        )
        return str(found) if found else None

    async def close(self, *, workspace_id: str, work_order_id: str, actor: str) -> None:
        async with self.database.session(workspace_id) as session:
            orders = WorkOrderRepo(session, workspace_id)
            work_order = await orders.get(work_order_id)
            await orders.set_status(work_order_id, WorkOrderStatus.CLOSED)
            await JournalRepo(session, workspace_id).append(
                task_id=_task_id_for(work_order),
                entry_type=EntryType.WORK_ORDER_CLOSED,
                payload={
                    "work_order_id": work_order_id,
                    "unused_lines": len(work_order.open_lines),
                },
                work_order_id=work_order_id,
                actor_id=actor,
            )

    async def revoke(
        self, *, workspace_id: str, work_order_id: str, actor: str, reason: str
    ) -> None:
        """Pull a signature. Nothing further runs against this work order."""
        async with self.database.session(workspace_id) as session:
            orders = WorkOrderRepo(session, workspace_id)
            work_order = await orders.get(work_order_id)
            await orders.set_status(work_order_id, WorkOrderStatus.REVOKED)
            await JournalRepo(session, workspace_id).append(
                task_id=_task_id_for(work_order),
                entry_type=EntryType.WORK_ORDER_REVOKED,
                payload={"work_order_id": work_order_id, "reason": reason},
                work_order_id=work_order_id,
                actor_id=actor,
            )

    async def auto_sign_allowed(self, *, workspace_id: str, task_type: str) -> bool:
        """Earned autonomy: routine work orders may self-sign only while drills are clean."""
        async with self.database.read_session(workspace_id) as session:
            if not await SteeringRepo(session, workspace_id).enabled(
                subject=f"task_type:{task_type}", action="auto_sign"
            ):
                return False
            score = await ScoreRepo(session, workspace_id).get(subject="people", scope="check")
            if score is None:
                return False
            return score.last_missed_at is None and score.clean_streak >= 30


def _can_sign(roles: Sequence[str]) -> bool:
    allowed = {Role.SIGNER.value, Role.ADMIN.value}
    return any(role in allowed for role in roles)


def _task_id_for(work_order: WorkOrder) -> str:
    """One task per work order by default; the SDK may supply its own."""
    return f"task_{work_order.id}"


def _default_instructions(source: RecordSource) -> str:
    return (
        f"Work the {source.task_type} batch from {source.system}. Every action must match a "
        "line on the signed work order. If something is not on the list, request an "
        "amendment with the facts from the record; never copy customer text into an "
        "argument."
    )


def _binding(work_order: WorkOrder, *, expires_at: datetime) -> str:
    """The fingerprint a signature covers: every line, both ceilings and the expiry."""
    return approval_hash(
        scope_id=work_order.id,
        tool="work_order",
        target=work_order.task_type,
        arguments=work_order.signing_payload(),
        expires_at=expires_at,
        workspace_id=work_order.workspace_id,
    )


def _work_order_json(work_order: WorkOrder) -> dict[str, Any]:
    return {
        "id": work_order.id,
        "task_type": work_order.task_type,
        "source_query": work_order.source_query,
        "status": work_order.status.value,
        "instructions": work_order.instructions,
        "signed_by": work_order.signed_by,
        "signed_at": _iso(work_order.signed_at),
        "approval_hash": work_order.approval_hash,
        "expires_at": _iso(work_order.expires_at),
        "created_at": _iso(work_order.created_at),
        "created_by": work_order.created_by,
        "backstop": {key: str(value) for key, value in work_order.backstop.limits.items()},
        "lines": [
            {
                "line_id": line.line_id,
                "tool": line.tool,
                "target": line.target,
                "uses": line.uses,
                "uses_left": line.uses_left,
                "consumed_by_intent": line.consumed_by_intent,
                "note": line.note,
                "limits": {
                    "equals": line.limits.equals,
                    "one_of": line.limits.one_of,
                    "max_amount": str(line.limits.max_amount)
                    if line.limits.max_amount is not None
                    else None,
                    "amount_field": line.limits.amount_field,
                    "currency": line.limits.currency,
                },
                "provenance": [item.model_dump() for item in line.provenance],
            }
            for line in work_order.lines
        ],
    }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
