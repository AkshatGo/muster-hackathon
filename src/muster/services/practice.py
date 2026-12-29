"""The practice agent: a stand-in that makes calls so a person can watch the gate work.

It holds no rights of its own. Each call goes through the same action plug, plan and
journal as a real agent's, under a name no person has, so the person who asked for the
call can still decide the card it raises. It only works on sample data and only with the
in-process ledger, so it can never move real money or write to a real customer.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from muster.clock import Clock
from muster.connectors.base import parse_query
from muster.errors import BindingMismatch, Conflict
from muster.journal.db import Database
from muster.journal.repo import RecordSourceRepo
from muster.plugs.action import ExecutionResult
from muster.plugs.tools import LedgerToolAdapter, Reading, ToolRegistry
from muster.services.agents import AgentService
from muster.services.workorders import WorkOrderService

PRACTICE_AGENT = "practice-agent"
MAX_RECORDS = 40
LATE_RETURNS = (
    ("2199.00", "l.tran@example.com"),
    ("749.00", "m.osei@example.com"),
    ("3499.00", "d.novak@example.com"),
)


class PracticeService:
    def __init__(
        self,
        *,
        database: Database,
        registry: ToolRegistry,
        agents: AgentService,
        work_orders: WorkOrderService,
        clock: Clock,
    ) -> None:
        self.database = database
        self.registry = registry
        self.agents = agents
        self.work_orders = work_orders
        self.clock = clock

    async def _sample_source(self, workspace_id: str, work_order_id: str) -> str:
        source_id = await self.work_orders.source_of(
            workspace_id=workspace_id, work_order_id=work_order_id
        )
        if source_id is not None:
            async with self.database.read_session(workspace_id) as session:
                row = await RecordSourceRepo(session, workspace_id).get(source_id)
            query = str((row.config or {}).get("query", ""))
            if (row.sample_records or {}).get("records") and parse_query(query) is None:
                return source_id
        raise Conflict("the practice agent only works on a plan built from sample data")

    async def call(
        self,
        *,
        workspace_id: str,
        work_order_id: str,
        tool: str,
        target: str,
        arguments: Mapping[str, Any],
        email: str | None = None,
        intent_id: str | None = None,
    ) -> ExecutionResult:
        """Make one call. ``email`` is text the agent has just read, remembered as risky.

        ``intent_id`` retries an earlier attempt: an approval belongs to the attempt that
        asked for it, so a new attempt would have to ask again.
        """
        await self._sample_source(workspace_id, work_order_id)
        if not isinstance(self.registry.get(tool), LedgerToolAdapter):
            raise Conflict(f"{tool} reaches a real system, so the practice agent may not use it")
        task = await self.agents.start_task(workspace_id=workspace_id, work_order_id=work_order_id)
        task_id = str(task["task_id"])
        if email:
            await self.agents.register_input(
                workspace_id=workspace_id,
                task_id=task_id,
                reading=Reading(kind="email", label="email from the customer", text=email),
            )
        # Otherwise each press is a new attempt, so the same call twice is judged twice.
        intent = intent_id or f"IN_{uuid4().hex[:24]}"
        try:
            return await self.agents.call_tool(
                workspace_id=workspace_id,
                task_id=task_id,
                tool=tool,
                target=target,
                arguments=arguments,
                intent_id=intent,
                actor_id=PRACTICE_AGENT,
                quoted_text=[email] if email else [],
            )
        except BindingMismatch as exc:
            # The approval was for something else. For a person watching, that is an answer.
            return ExecutionResult(
                verdict="blocked", intent_id=intent, code=exc.code, reason=exc.message
            )

    async def late_return(
        self, *, workspace_id: str, work_order_id: str
    ) -> tuple[ExecutionResult, dict[str, Any]]:
        """The warehouse scans one more return after the plan was signed. The agent tries it."""
        source_id = await self._sample_source(workspace_id, work_order_id)
        async with self.database.session(workspace_id) as session:
            row = await RecordSourceRepo(session, workspace_id).get(source_id)
            records = [dict(item) for item in (row.sample_records or {}).get("records", [])]
            if len(records) >= MAX_RECORDS:
                raise Conflict("this sample queue is full; build a new plan to clear it")
            number = max(int(item["id"]) for item in records) + 1
            total, email = LATE_RETURNS[len(records) % len(LATE_RETURNS)]
            record = {
                "id": str(number),
                "total": total,
                "payment_method_id": f"pm_{number}_card",
                "customer_email": email,
                "email_template": "refund_confirmation",
                "status": "RECEIVED_AT_WAREHOUSE",
                "status_set_by": "warehouse_scanner",
                "updated_at": (self.clock.now() - timedelta(minutes=1)).isoformat(),
            }
            row.sample_records = {"records": [*records, record]}
        result = await self.call(
            workspace_id=workspace_id,
            work_order_id=work_order_id,
            tool="issue_refund",
            target=f"order:{number}",
            arguments={"amount": Decimal(total), "payee": f"pm_{number}_card"},
        )
        return result, record


__all__ = ["PRACTICE_AGENT", "PracticeService"]
