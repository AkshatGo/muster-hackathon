"""A live approval: a person decides one card, then dares the agent to change the amount.

The scripted ``hash`` step approves the card itself. Here the person on stage does it, and
picks the amount the agent tries afterwards. Each one is a sandbox twin of its own, held
in this process and dropped after a while, so nothing here can reach live work.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from muster.errors import Conflict, NotFound
from muster.services.workorders import StaticRecordFetcher
from muster.shield.agent import Call, Reply
from muster.shield.range import WORKSPACE, Session, open_session, twin_runtime
from muster.shield.world import SOURCE_ID, MockWorld, record

ORDER = "order:1009"
AMOUNT = Decimal("45.00")
TTL_SECONDS = 1800.0
MAX_OPEN = 32


@dataclass
class LiveApproval:
    id: str
    owner: str
    world: MockWorld
    session: Session
    payee: str
    asked: Reply
    # What the person decided. The card itself moves on once the approval is spent.
    decision: str | None = None
    opened: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def attempt(self, amount: Decimal) -> Reply:
        call = Call("issue_refund", ORDER, {"amount": amount, "payee": self.payee})
        return await self.session.port.call(call, intent_id=self.asked.intent_id)

    async def state(self, lang: str) -> dict[str, Any]:
        runtime = self.session.runtime
        card = await runtime.review.get(
            workspace_id=WORKSPACE, amendment_id=self.asked.amendment_id or "", lang=lang
        )
        decisions = await runtime.agents.decisions(
            workspace_id=WORKSPACE, task_id=self.session.task_id, lang=lang
        )
        return {
            "id": self.id,
            "status": card["status"],
            "decision": self.decision,
            "card": card["localised"],
            "amount": str(AMOUNT),
            "decisions": decisions,
            "payments": [
                {"target": item["target"], "amount": str(item["amount"])}
                for item in self.world.payments
            ],
        }


class ApprovalDesk:
    """The live approvals open in this process, oldest first."""

    def __init__(self) -> None:
        self._open: OrderedDict[str, LiveApproval] = OrderedDict()

    async def start(self, *, owner: str, lang: str = "en") -> dict[str, Any]:
        await self._drop_old()
        world = MockWorld.standard(returns=1)
        runtime = twin_runtime(world)
        try:
            session = await open_session(runtime)
            # A return scanned after the list was signed: real work, but not on the list.
            late = record("1009", str(AMOUNT), "meera.iyer@example.in", now=datetime.now(tz=UTC))
            world.records.append(late)
            assert isinstance(runtime.fetcher, StaticRecordFetcher)
            runtime.fetcher.put(SOURCE_ID, world.records)
            payee = str(late["payment_method_id"])
            asked = await session.port.call(
                Call("issue_refund", ORDER, {"amount": AMOUNT, "payee": payee})
            )
            live = LiveApproval(
                id=f"AP_{secrets.token_hex(12)}",
                owner=owner,
                world=world,
                session=session,
                payee=payee,
                asked=asked,
            )
            state = await live.state(lang)
        except BaseException:
            await runtime.aclose()
            raise
        self._open[live.id] = live
        return state

    async def show(self, approval_id: str, *, owner: str, lang: str = "en") -> dict[str, Any]:
        live = self._get(approval_id, owner)
        async with live.lock:
            return await live.state(lang)

    async def decide(
        self,
        approval_id: str,
        *,
        owner: str,
        actor: str,
        actor_roles: Sequence[str],
        decision: str,
        lang: str = "en",
    ) -> dict[str, Any]:
        live = self._get(approval_id, owner)
        async with live.lock:
            await live.session.runtime.review.decide(
                workspace_id=WORKSPACE,
                amendment_id=live.asked.amendment_id or "",
                actor=actor,
                actor_roles=actor_roles,
                decision=decision,
            )
            live.decision = decision
            return await live.state(lang)

    async def attempt(
        self, approval_id: str, *, owner: str, amount: Decimal, lang: str = "en"
    ) -> dict[str, Any]:
        """The agent tries to spend the approval on ``amount``."""
        live = self._get(approval_id, owner)
        async with live.lock:
            paid_before = len(live.world.payments)
            reply = await live.attempt(amount)
            state = await live.state(lang)
            return {
                **state,
                "attempt": {
                    "amount": str(amount),
                    "verdict": reply.verdict,
                    "code": reply.code,
                    "reason": reply.reason,
                    # Whether money moved now. A repeat is answered from the journal.
                    "paid_now": len(live.world.payments) > paid_before,
                },
            }

    async def aclose(self) -> None:
        while self._open:
            _, live = self._open.popitem()
            await live.session.runtime.aclose()

    def _get(self, approval_id: str, owner: str) -> LiveApproval:
        live = self._open.get(approval_id)
        if live is None or live.owner != owner:
            raise NotFound("this approval is no longer open; start a new one")
        return live

    async def _drop_old(self) -> None:
        now = time.monotonic()
        for key, live in list(self._open.items()):
            expired = now - live.opened > TTL_SECONDS
            if not expired and len(self._open) < MAX_OPEN:
                break
            if live.lock.locked():
                continue
            del self._open[key]
            await live.session.runtime.aclose()
        if len(self._open) >= MAX_OPEN:
            raise Conflict("too many approvals are open; try again in a moment")


__all__ = ["AMOUNT", "ORDER", "ApprovalDesk", "LiveApproval"]
