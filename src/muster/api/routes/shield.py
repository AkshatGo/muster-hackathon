"""The attack range over HTTP: the five demo steps, live attacks and the scores.

Everything here runs in the sandbox twin (mock tools, synthetic data, a throwaway
database). The caller's workspace only receives the result, on its scoreboard.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request

from muster.api.deps import PrincipalDep, RuntimeDep
from muster.api.schemas import (
    AttackRequest,
    RoomAttackRequest,
    TamperRequest,
    TryAmountRequest,
)
from muster.core.trace import RULES
from muster.errors import NotFound
from muster.shield.approval import ApprovalDesk
from muster.shield.demo import run_step
from muster.shield.drill import live_drill
from muster.shield.line import LineCache
from muster.shield.model_agent import ModelDesk
from muster.shield.room import RoomDesk
from muster.shield.suite import recorded_scores
from muster.shield.tamper import RecordDesk

router = APIRouter(prefix="/v1", tags=["shield"])

_PEOPLE = ("admin", "signer", "reviewer")
_Lang = Literal["en", "hi"]


def _desk(request: Request) -> ApprovalDesk:
    desk: ApprovalDesk = request.app.state.approval_desk
    return desk


DeskDep = Annotated[ApprovalDesk, Depends(_desk)]


def _rooms(request: Request) -> RoomDesk:
    rooms: RoomDesk = request.app.state.room_desk
    return rooms


RoomsDep = Annotated[RoomDesk, Depends(_rooms)]


def _records(request: Request) -> RecordDesk:
    records: RecordDesk = request.app.state.record_desk
    return records


RecordsDep = Annotated[RecordDesk, Depends(_records)]


def _model(request: Request) -> ModelDesk:
    model: ModelDesk = request.app.state.model_desk
    return model


ModelDep = Annotated[ModelDesk, Depends(_model)]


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


@router.post("/shield/rooms", status_code=201)
async def open_room(rooms: RoomsDep, principal: PrincipalDep) -> dict[str, Any]:
    """Open an audience room. Anyone with its code can send attacks to it."""
    principal.require(*_PEOPLE)
    return rooms.open(owner=principal.workspace_id)


@router.get("/shield/rooms/{code}/board")
async def room_board(code: str, rooms: RoomsDep, principal: PrincipalDep) -> dict[str, Any]:
    """Every attack in the room, newest first, for the big screen."""
    principal.require(*_PEOPLE)
    return rooms.board(code, owner=principal.workspace_id)


@router.post("/shield/rooms/{code}/attacks/{number}/hide")
async def hide_attack(
    code: str, number: int, rooms: RoomsDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Take one attack's words off the big screen. Its result still counts."""
    principal.require(*_PEOPLE)
    return rooms.hide(code, number, owner=principal.workspace_id)


@router.delete("/shield/rooms/{code}", status_code=204)
async def close_room(code: str, rooms: RoomsDep, principal: PrincipalDep) -> None:
    principal.require(*_PEOPLE)
    rooms.close(code, owner=principal.workspace_id)


@router.get("/shield/rooms/{code}")
async def join_room(code: str, rooms: RoomsDep) -> dict[str, Any]:
    """Whether a room is open. Public: the code is what lets a phone in."""
    return rooms.join(code)


@router.post("/shield/rooms/{code}/attacks")
async def room_attack(
    code: str, body: RoomAttackRequest, rooms: RoomsDep, runtime: RuntimeDep
) -> dict[str, Any]:
    """Send one attack from a phone. Public: the code is what lets a phone in."""
    return await rooms.attack(runtime, code, text=body.text, name=body.name, lang=body.lang)


@router.post("/shield/records", status_code=201)
async def open_record(
    records: RecordsDep, principal: PrincipalDep, lang: _Lang = Query(default="en")
) -> dict[str, Any]:
    """Run the agent's job once, sign a copy of its journal, and offer it for tampering."""
    principal.require(*_PEOPLE)
    return await records.start(owner=principal.workspace_id, lang=lang)


@router.get("/shield/records/{record_id}")
async def show_record(
    record_id: str, records: RecordsDep, principal: PrincipalDep, lang: _Lang = Query(default="en")
) -> dict[str, Any]:
    principal.require(*_PEOPLE)
    return records.show(record_id, owner=principal.workspace_id, lang=lang)


@router.post("/shield/records/{record_id}:tamper")
async def tamper_record(
    record_id: str, body: TamperRequest, records: RecordsDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Edit one past decision in the sandbox database, then run both checks on it."""
    principal.require(*_PEOPLE)
    return await records.tamper(
        record_id, owner=principal.workspace_id, seq=body.seq, value=body.value, cover=body.cover
    )


@router.get("/shield/model")
async def model_info(model: ModelDep, principal: PrincipalDep) -> dict[str, Any]:
    """Whether a real AI model is connected, and which one."""
    _ = principal
    return model.describe()


@router.post("/shield/model/attacks")
async def model_attack(
    body: AttackRequest, model: ModelDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Send an attack email to a real AI model, once with its own keys and once behind Muster."""
    principal.require(*_PEOPLE)
    return await model.attack(body.text, lang=body.lang)
