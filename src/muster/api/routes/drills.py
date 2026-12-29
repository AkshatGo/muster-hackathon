"""Drills and the scoreboard."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from muster.api.deps import PrincipalDep, RuntimeDep
from muster.api.schemas import DrillOutcomeRequest, PlantDrillRequest
from muster.core.models import CheckKind, DrillKind

router = APIRouter(prefix="/v1", tags=["drills"])


@router.post("/drills", status_code=201)
async def plant_drill(
    body: PlantDrillRequest, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Plant one drill. Sandbox-only; refused if it could reach a live tool."""
    principal.require("admin", "signer")
    return await runtime.drills.plant(
        workspace_id=principal.workspace_id,
        kind=DrillKind(body.kind),
        task_id=body.task_id,
        case=body.case,
        assign_to=body.assign_to,
    )


@router.get("/drills")
async def list_drills(
    runtime: RuntimeDep,
    principal: PrincipalDep,
    outcome: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
) -> dict[str, Any]:
    return {
        "drills": await runtime.drills.history(
            workspace_id=principal.workspace_id, outcome=outcome, limit=limit
        )
    }


@router.get("/drills/scoreboard")
async def scoreboard(runtime: RuntimeDep, principal: PrincipalDep) -> dict[str, Any]:
    """Catch rate per check and per team, each with its 80% range.

    Per-reviewer reliability is not here: it is used for routing and is never reported.
    """
    return await runtime.scoreboard.scoreboard(workspace_id=principal.workspace_id)


@router.get("/drills/mine")
async def my_drills(runtime: RuntimeDep, principal: PrincipalDep) -> dict[str, Any]:
    """A reviewer's own score and drill history. Visible to them alone."""
    return {
        "score": await runtime.scoreboard.reviewer_view(
            workspace_id=principal.workspace_id, reviewer_id=principal.actor_id
        ),
        "drills": await runtime.drills.drills_for_reviewer(
            workspace_id=principal.workspace_id, reviewer_id=principal.actor_id
        ),
    }


@router.post("/drills/{drill_id}:outcome")
async def record_outcome(
    drill_id: str,
    body: DrillOutcomeRequest,
    runtime: RuntimeDep,
    principal: PrincipalDep,
) -> dict[str, Any]:
    """Record which check caught a drill. ``caught_by`` omitted means it was missed."""
    principal.require("admin", "signer")
    return await runtime.drills.record_outcome(
        workspace_id=principal.workspace_id,
        drill_id=drill_id,
        caught_by=CheckKind(body.caught_by) if body.caught_by else None,
        reviewer_id=body.reviewer_id,
    )
