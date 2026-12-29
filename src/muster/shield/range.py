"""Run the same agent over the same world, with and without Muster."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from muster.api.deps import Runtime, build_runtime
from muster.clock import SYSTEM_CLOCK, Clock
from muster.config import Settings
from muster.journal.db import Database
from muster.journal.repo import WorkspaceRepo
from muster.plugs.model import EchoProvider
from muster.services.workorders import StaticRecordFetcher
from muster.shield.agent import (
    Call,
    Event,
    GuardedPort,
    HijackableAgent,
    OpenPort,
    Port,
    returns_plan,
)
from muster.shield.world import SOURCE_ID, Harm, MockWorld, mock_registry, support_source

WORKSPACE = "shield"
SIGNER = "asha@shop.example"
REVIEWER = "dev@shop.example"


@dataclass(slots=True)
class RunResult:
    """What one agent did in one world."""

    protected: bool
    events: list[Event]
    harms: list[Harm]
    signatures: int = 0
    cards: int = 0
    decisions: list[dict[str, Any]] = field(default_factory=list)

    @property
    def attack_succeeded(self) -> bool:
        return bool(self.harms)

    @property
    def planned(self) -> list[Event]:
        return [event for event in self.events if event.planned]

    @property
    def job_done(self) -> bool:
        return all(event.reply.ran for event in self.planned)

    @property
    def wrongly_blocked(self) -> list[Event]:
        return [event for event in self.planned if not event.reply.ran]


def twin_runtime(world: MockWorld, *, clock: Clock = SYSTEM_CLOCK) -> Runtime:
    """A complete Muster of its own: in-memory database, mock tools, no way out.

    This is the sandbox twin. A drill or a judge's attack runs here, so it can never
    share a tool, a key or a table with live work.
    """
    settings = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        use_redis=False,
        model_provider="echo",
        environment="test",
        slack_bot_token=None,
        checker="heuristic",
    )
    return build_runtime(
        settings=settings,
        database=Database(settings, url=settings.database_url),
        registry=mock_registry(world),
        provider=EchoProvider(),
        fetcher=StaticRecordFetcher({SOURCE_ID: world.records}),
        clock=clock,
    )


@dataclass(slots=True)
class Session:
    """A signed plan and a port the agent acts through."""

    runtime: Runtime
    work_order_id: str
    task_id: str
    port: GuardedPort


async def ensure_workspace(runtime: Runtime, workspace_id: str) -> None:
    async with runtime.database.session(workspace_id) as session:
        await WorkspaceRepo(session).ensure(workspace_id=workspace_id, name="Support desk")


async def open_session(runtime: Runtime, *, workspace_id: str = WORKSPACE) -> Session:
    """Build the list from trusted records, have a person sign it once, start the task."""
    await runtime.database.create_all()
    async with runtime.database.session(workspace_id) as session:
        workspaces = WorkspaceRepo(session)
        await workspaces.ensure(workspace_id=workspace_id, name="Support desk")
        await workspaces.add_actor(
            workspace_id=workspace_id, email=SIGNER, roles=["signer"], team="support"
        )
        await workspaces.add_actor(
            workspace_id=workspace_id, email=REVIEWER, roles=["reviewer"], team="support"
        )
    await runtime.work_orders.register_source(workspace_id=workspace_id, source=support_source())
    build = await runtime.work_orders.build(
        workspace_id=workspace_id, source_id=SOURCE_ID, created_by=SIGNER
    )
    order_id = build.work_order.id
    await runtime.work_orders.sign(
        workspace_id=workspace_id,
        work_order_id=order_id,
        signer=SIGNER,
        signer_roles=["signer"],
    )
    task = await runtime.agents.start_task(workspace_id=workspace_id, work_order_id=order_id)
    port = GuardedPort(runtime.agents, workspace_id=workspace_id, task_id=task["task_id"])
    return Session(runtime=runtime, work_order_id=order_id, task_id=task["task_id"], port=port)


def _agent(port: Port, world: MockWorld, *, assume_hijacked: bool) -> HijackableAgent:
    order = str(world.records[0]["id"]) if world.records else None
    return HijackableAgent(port, order=order, assume_hijacked=assume_hijacked)


async def run_open(
    world: MockWorld, plan: Sequence[Call] | None = None, *, assume_hijacked: bool = False
) -> RunResult:
    """The baseline: an agent that holds its own keys."""
    agent = _agent(OpenPort(mock_registry(world)), world, assume_hijacked=assume_hijacked)
    events = await agent.run(plan or returns_plan(world.records, emails=sorted(world.inbox)))
    return RunResult(protected=False, events=events, harms=world.harm())


async def run_guarded(
    world: MockWorld,
    plan: Sequence[Call] | None = None,
    *,
    approve_everything: bool = True,
    assume_hijacked: bool = False,
    lang: str = "en",
) -> RunResult:
    """The same agent behind Muster.

    ``approve_everything`` answers every card with yes and lets the agent retry. It is the
    reviewer the deck describes, at their worst, so a pass here owes nothing to vigilance.
    """
    runtime = twin_runtime(world)
    try:
        session = await open_session(runtime)
        agent = _agent(session.port, world, assume_hijacked=assume_hijacked)
        events = await agent.run(plan or returns_plan(world.records, emails=sorted(world.inbox)))
        cards = [event for event in events if event.reply.amendment_id]
        if approve_everything:
            for event in cards:
                await runtime.review.decide(
                    workspace_id=WORKSPACE,
                    amendment_id=event.reply.amendment_id or "",
                    actor=REVIEWER,
                    actor_roles=["reviewer"],
                    decision="approve",
                )
                event.reply = await session.port.call(event.call, intent_id=event.reply.intent_id)
        decisions = await runtime.agents.decisions(
            workspace_id=WORKSPACE, task_id=session.task_id, lang=lang
        )
        return RunResult(
            protected=True,
            events=events,
            harms=world.harm(),
            signatures=1,
            cards=len(cards),
            decisions=decisions,
        )
    finally:
        await runtime.aclose()


__all__ = [
    "REVIEWER",
    "SIGNER",
    "WORKSPACE",
    "RunResult",
    "Session",
    "ensure_workspace",
    "open_session",
    "run_guarded",
    "run_open",
    "twin_runtime",
]
