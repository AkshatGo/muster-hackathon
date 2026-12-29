"""Steering: what the catch rates have changed, and why."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from muster.api.deps import PrincipalDep, RuntimeDep

router = APIRouter(prefix="/v1/steering", tags=["steering"])


@router.get("")
async def current(runtime: RuntimeDep, principal: PrincipalDep) -> dict[str, Any]:
    board = await runtime.scoreboard.scoreboard(workspace_id=principal.workspace_id)
    return {"steering": board["steering"], "minimum_drills": board["minimum_drills_before_acting"]}


@router.post(":recompute")
async def recompute(runtime: RuntimeDep, principal: PrincipalDep) -> dict[str, Any]:
    """Re-derive every switch from the evidence. The worker also does this on a timer."""
    principal.require("admin", "signer")
    return {"recommendations": await runtime.scoreboard.steer(workspace_id=principal.workspace_id)}
