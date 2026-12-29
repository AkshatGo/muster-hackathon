"""Work orders: build from records, review, sign."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Query

from muster.api.deps import PrincipalDep, RuntimeDep
from muster.api.schemas import (
    BuildWorkOrderRequest,
    PracticeCallRequest,
    RegisterSourceRequest,
    RevokeRequest,
    SignWorkOrderRequest,
)
from muster.core.records import RecordSource
from muster.plugs.action import ExecutionResult

router = APIRouter(prefix="/v1", tags=["work orders"])


@router.post("/record-sources", status_code=201)
async def register_source(
    body: RegisterSourceRequest, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Register a trusted record source and its eligibility rule."""
    principal.require("admin")
    source = RecordSource.model_validate(body.source)
    await runtime.work_orders.register_source(
        workspace_id=principal.workspace_id, source=source, shadow_mode=body.shadow_mode
    )
    return {"source_id": source.id, "shadow_mode": body.shadow_mode}


@router.get("/record-sources")
async def list_sources(runtime: RuntimeDep, principal: PrincipalDep) -> dict[str, Any]:
    return {"sources": await runtime.work_orders.sources(workspace_id=principal.workspace_id)}


@router.post("/work-orders:build", status_code=201)
async def build(
    body: BuildWorkOrderRequest, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Build a draft from trusted records -- before the agent reads any message."""
    principal.require("signer", "admin", "agent")
    result = await runtime.work_orders.build(
        workspace_id=principal.workspace_id,
        source_id=body.source_id,
        created_by=principal.actor_id,
        limit=body.limit,
        ttl=timedelta(hours=body.ttl_hours) if body.ttl_hours else None,
        instructions=body.instructions,
        records=body.records,
    )
    detail = await runtime.work_orders.detail(
        workspace_id=principal.workspace_id, work_order_id=result.work_order.id
    )
    return {
        **detail,
        "rejected": [item.model_dump() for item in result.rejected],
    }


@router.get("/work-orders")
async def list_work_orders(
    runtime: RuntimeDep,
    principal: PrincipalDep,
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    return {
        "work_orders": await runtime.work_orders.recent(
            workspace_id=principal.workspace_id, status=status, limit=limit
        )
    }


@router.get("/work-orders/{work_order_id}")
async def get_work_order(
    work_order_id: str, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Everything the sign screen shows, including the records left out and why."""
    return await runtime.work_orders.detail(
        workspace_id=principal.workspace_id, work_order_id=work_order_id
    )


@router.post("/work-orders/{work_order_id}:sign")
async def sign_work_order(
    work_order_id: str,
    body: SignWorkOrderRequest,
    runtime: RuntimeDep,
    principal: PrincipalDep,
) -> dict[str, Any]:
    """Sign the whole list once. One signature, bound to these lines and ceilings."""
    auto = body.auto_sign and await runtime.work_orders.auto_sign_allowed(
        workspace_id=principal.workspace_id,
        task_type=(
            await runtime.work_orders.get(
                workspace_id=principal.workspace_id, work_order_id=work_order_id
            )
        ).task_type,
    )
    return await runtime.work_orders.sign(
        workspace_id=principal.workspace_id,
        work_order_id=work_order_id,
        signer=principal.actor_id if not auto else "muster:auto_sign",
        signer_roles=principal.roles,
        expected_hash=body.expected_hash,
        auto_signed=auto,
    )


@router.post("/work-orders/{work_order_id}:practice")
async def practice_call(
    work_order_id: str, body: PracticeCallRequest, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Have the practice agent make one call against this signed plan. Sample data only."""
    principal.require("admin", "signer", "reviewer")
    result = await runtime.practice.call(
        workspace_id=principal.workspace_id,
        work_order_id=work_order_id,
        tool=body.tool,
        target=body.target,
        arguments=body.arguments,
        email=body.email,
        intent_id=body.intent_id,
    )
    return _practice_json(result)


@router.post("/work-orders/{work_order_id}:practice-late-return")
async def practice_late_return(
    work_order_id: str, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Scan one more sample return after signing, and have the practice agent refund it."""
    principal.require("admin", "signer", "reviewer")
    result, record = await runtime.practice.late_return(
        workspace_id=principal.workspace_id, work_order_id=work_order_id
    )
    return {**_practice_json(result), "record": record}


def _practice_json(result: ExecutionResult) -> dict[str, Any]:
    return {
        "verdict": result.verdict,
        "code": result.code,
        "intent_id": result.intent_id,
        "amendment_id": result.amendment_id,
        "external_ref": result.external_ref,
    }


@router.post("/work-orders/{work_order_id}:close")
async def close_work_order(
    work_order_id: str, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    principal.require("signer", "admin")
    await runtime.work_orders.close(
        workspace_id=principal.workspace_id,
        work_order_id=work_order_id,
        actor=principal.actor_id,
    )
    return {"work_order_id": work_order_id, "status": "CLOSED"}


@router.post("/work-orders/{work_order_id}:revoke")
async def revoke_work_order(
    work_order_id: str,
    body: RevokeRequest,
    runtime: RuntimeDep,
    principal: PrincipalDep,
) -> dict[str, Any]:
    """Pull a signature immediately. Nothing further runs against this work order."""
    principal.require("signer", "admin")
    await runtime.work_orders.revoke(
        workspace_id=principal.workspace_id,
        work_order_id=work_order_id,
        actor=principal.actor_id,
        reason=body.reason,
    )
    return {"work_order_id": work_order_id, "status": "REVOKED", "reason": body.reason}
