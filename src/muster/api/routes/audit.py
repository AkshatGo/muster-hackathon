"""Audit: signed exports, chain verification, and GDPR redaction."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query

from muster.api.deps import PrincipalDep, RuntimeDep
from muster.api.schemas import RedactRequest

router = APIRouter(prefix="/v1/audit", tags=["audit"])


@router.get("/export")
async def export(
    runtime: RuntimeDep,
    principal: PrincipalDep,
    since: datetime | None = Query(default=None),
    until: datetime | None = Query(default=None),
    include_drills: bool = Query(default=True),
    limit: int = Query(default=10_000, ge=1, le=100_000),
) -> dict[str, Any]:
    """A hash-chained, HMAC-signed export of decisions and drills."""
    return await runtime.audit.export(
        workspace_id=principal.workspace_id,
        actor_roles=principal.roles,
        since=since,
        until=until,
        include_drills=include_drills,
        limit=limit,
    )


@router.get("/verify")
async def verify(runtime: RuntimeDep, principal: PrincipalDep) -> dict[str, Any]:
    """Recompute every chain in the workspace. This is the tamper check."""
    return await runtime.audit.verify_workspace(workspace_id=principal.workspace_id)


@router.get("/verify/{task_id}")
async def verify_task(task_id: str, runtime: RuntimeDep, principal: PrincipalDep) -> dict[str, Any]:
    return await runtime.audit.verify_task(workspace_id=principal.workspace_id, task_id=task_id)


@router.post("/redact")
async def redact(
    body: RedactRequest, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Erase personal data, keeping every chain verifiable (tombstones, not deletes)."""
    return await runtime.audit.redact_subject(
        workspace_id=principal.workspace_id,
        actor_roles=principal.roles,
        match=body.match,
        reason=body.reason,
    )
