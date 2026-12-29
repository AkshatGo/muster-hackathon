"""The action plug's HTTP surface.

An agent framework that cannot speak MCP posts here instead. The response is the tool
result when the action was allowed, and a refusal with its reason when it was not --
the agent never receives a credential or a direct route to the downstream.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter

from muster.api.deps import PrincipalDep, RuntimeDep
from muster.api.schemas import ExecuteActionRequest
from muster.telemetry import DECISIONS, EXECUTIONS, GATE_LATENCY

router = APIRouter(prefix="/v1", tags=["actions"])


@router.post("/actions:execute")
async def execute_action(
    body: ExecuteActionRequest, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Run one intent through every gate, exactly once."""
    started = time.perf_counter()
    result = await runtime.agents.call_tool(
        workspace_id=principal.workspace_id,
        task_id=body.task_id,
        tool=body.tool,
        target=body.target,
        arguments=body.arguments,
        work_order_id=body.work_order_id,
        intent_id=body.intent_id,
        actor_id=principal.actor_id,
        record_facts=body.record_facts,
        quoted_text=body.quoted_text,
        source_key=body.source_key,
    )
    GATE_LATENCY.labels(result.verdict).observe(time.perf_counter() - started)
    DECISIONS.labels(result.verdict, result.code or "none").inc()
    EXECUTIONS.labels(body.tool, result.verdict).inc()
    return {
        "verdict": result.verdict,
        "intent_id": result.intent_id,
        "reason": result.reason,
        "code": result.code,
        "line_id": result.line_id,
        "idempotency_key": result.idempotency_key,
        "external_ref": result.external_ref,
        "result": result.response,
        "amendment_id": result.amendment_id,
        "attempts": result.attempts,
        "replayed": result.replayed,
        "verified_effect": result.verified_effect,
    }


@router.get("/tools")
async def list_tools(runtime: RuntimeDep, principal: PrincipalDep) -> dict[str, Any]:
    """Registered tools and which of them are sandboxes (where drills may land)."""
    _ = principal
    return {"tools": runtime.registry.describe()}
