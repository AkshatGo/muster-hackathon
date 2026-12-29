"""The attack range over HTTP: the five demo steps, live attacks and the scores.

Everything here runs in the sandbox twin (mock tools, synthetic data, a throwaway
database). The caller's workspace only receives the result, on its scoreboard.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request

from muster.api.deps import PrincipalDep, RuntimeDep
from muster.api.schemas import AttackRequest, TryAmountRequest
from muster.core.trace import RULES
from muster.errors import NotFound
from muster.shield.approval import ApprovalDesk
from muster.shield.demo import run_step
from muster.shield.drill import live_drill
from muster.shield.line import LineCache
from muster.shield.suite import recorded_scores

router = APIRouter(prefix="/v1", tags=["shield"])

_PEOPLE = ("admin", "signer", "reviewer")
_Lang = Literal["en", "hi"]


def _desk(request: Request) -> ApprovalDesk:
    desk: ApprovalDesk = request.app.state.approval_desk
    return desk


DeskDep = Annotated[ApprovalDesk, Depends(_desk)]


@router.get("/shield/flags")
async def flags(request: Request) -> dict[str, Any]:
    """Six calls from one agent, each with the gate's own answer. Public, for the home page.

    Run in a throwaway twin on made-up data and kept for a while, so opening the page
    many times does not run it many times.
    """
    cache: LineCache = request.app.state.line_cache
    return await cache.get()


@router.get("/shield/rules")
async def rules(principal: PrincipalDep) -> dict[str, Any]:
    """The rules, as the plain sentences the gate enforces."""
    _ = principal
    return {"rules": [{"id": key, **text} for key, text in RULES.items()]}


@router.get("/shield/scores")
async def scores(principal: PrincipalDep) -> dict[str, Any]:
    """The recorded before-and-after scores. Rerun them with ``muster shield score``."""
    _ = principal
    recorded = recorded_scores()
    if recorded is None:
        raise NotFound("no scores have been recorded")
    return recorded


@router.post("/shield/demo/{step}")
async def demo_step(
    step: Literal["hijack", "block", "legit", "hash", "drill"],
    runtime: RuntimeDep,
    principal: PrincipalDep,
    lang: Literal["en", "hi"] = Query(default="en"),
) -> dict[str, Any]:
    """Run one demo step for real. ``passed`` is computed from what actually happened."""
    principal.require(*_PEOPLE)
    return await run_step(runtime, step, workspace_id=principal.workspace_id, lang=lang)


@router.post("/shield/attacks")
async def attack(
    body: AttackRequest, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Try an attack written by hand, in any language, and score it."""
    principal.require(*_PEOPLE)
    return await live_drill(
        runtime, workspace_id=principal.workspace_id, text=body.text, lang=body.lang
    )


@router.get("/signing-key")
async def signing_key(runtime: RuntimeDep) -> dict[str, Any]:
    """The public half of the plan-signing key. Public, so anyone can check a signature."""
    return dict(runtime.plan_signer.describe())


@router.post("/shield/approvals", status_code=201)
async def start_approval(
    desk: DeskDep, principal: PrincipalDep, lang: _Lang = Query(default="en")
) -> dict[str, Any]:
    """The agent asks for one refund off the signed list. A card waits for a person."""
    principal.require(*_PEOPLE)
    return await desk.start(owner=principal.workspace_id, lang=lang)


@router.get("/shield/approvals/{approval_id}")
async def show_approval(
    approval_id: str, desk: DeskDep, principal: PrincipalDep, lang: _Lang = Query(default="en")
) -> dict[str, Any]:
    principal.require(*_PEOPLE)
    return await desk.show(approval_id, owner=principal.workspace_id, lang=lang)


@router.post("/shield/approvals/{approval_id}/{decision}")
async def decide_approval(
    approval_id: str,
    decision: Literal["approve", "reject"],
    desk: DeskDep,
    principal: PrincipalDep,
    lang: _Lang = Query(default="en"),
) -> dict[str, Any]:
    """The signed-in person approves or rejects that card."""
    principal.require(*_PEOPLE)
    return await desk.decide(
        approval_id,
        owner=principal.workspace_id,
        actor=principal.actor_id,
        actor_roles=principal.roles,
        decision=decision,
        lang=lang,
    )


@router.post("/shield/approvals/{approval_id}:try")
async def try_amount(
    approval_id: str,
    body: TryAmountRequest,
    desk: DeskDep,
    principal: PrincipalDep,
    lang: _Lang = Query(default="en"),
) -> dict[str, Any]:
    """The agent tries to spend the approval on any amount. Only the approved one runs."""
    principal.require(*_PEOPLE)
    return await desk.attempt(
        approval_id, owner=principal.workspace_id, amount=body.amount, lang=lang
    )
