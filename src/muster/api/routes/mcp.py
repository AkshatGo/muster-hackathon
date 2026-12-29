"""The action plug as an MCP server.

Agents that speak the Model Context Protocol get their tools from here, which means
every tool they can see is a line on a signed work order, and every call they make goes
through the same gate as the HTTP surface.

The JSON-RPC subset implemented is the one a tool-using client needs: ``initialize``,
``tools/list``, ``tools/call`` and ``ping``. Notifications are accepted and ignored.
Keeping it explicit rather than wrapping a transport library means the refusal
semantics -- an amendment pending, a line exhausted -- survive to the client verbatim.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from muster.api.deps import PrincipalDep, RuntimeDep
from muster.core.canonical import canonicalise
from muster.core.money import to_decimal
from muster.errors import MusterError
from muster.journal.repo import TaskRepo, WorkOrderRepo
from muster.services.agents import tool_schemas

router = APIRouter(tags=["mcp"])

PROTOCOL_VERSION = "2025-06-18"
JSONRPC = "2.0"

_PARSE_ERROR = -32700
_INVALID_REQUEST = -32600
_METHOD_NOT_FOUND = -32601
_INVALID_PARAMS = -32602
_INTERNAL_ERROR = -32603


@router.post("/mcp")
async def mcp_endpoint(
    request: Request,
    runtime: RuntimeDep,
    principal: PrincipalDep,
    x_muster_task: str | None = Header(default=None),
) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return _error(None, _PARSE_ERROR, "request body is not valid JSON")

    if isinstance(body, list):
        results = [await _dispatch(message, runtime, principal, x_muster_task) for message in body]
        return JSONResponse(content=[item for item in results if item is not None])

    result = await _dispatch(body, runtime, principal, x_muster_task)
    if result is None:
        return JSONResponse(content=None, status_code=202)
    return JSONResponse(content=result)


async def _dispatch(
    message: Any, runtime: Any, principal: Any, task_header: str | None
) -> dict[str, Any] | None:
    if not isinstance(message, dict) or message.get("jsonrpc") != JSONRPC:
        return _payload(None, error=(_INVALID_REQUEST, "not a JSON-RPC 2.0 message"))

    method = message.get("method")
    message_id = message.get("id")
    params = message.get("params") or {}

    if message_id is None:
        return None  # a notification: accepted, nothing to answer

    if method == "initialize":
        return _payload(
            message_id,
            result={
                "protocolVersion": PROTOCOL_VERSION,
                "serverInfo": {"name": "muster", "version": "0.1.0"},
                "capabilities": {"tools": {"listChanged": True}},
                "instructions": (
                    "Every tool here is a line on a work order a person signed. A call that "
                    "does not match an unused line is refused, and anything new becomes an "
                    "amendment card for a human to decide. Never put customer text into an "
                    "argument."
                ),
            },
        )

    if method == "ping":
        return _payload(message_id, result={})

    if method == "tools/list":
        task_id = _task_id(params, task_header)
        tools = await _tools_for(runtime, principal, task_id)
        return _payload(message_id, result={"tools": tools})

    if method == "tools/call":
        name = params.get("name")
        arguments = dict(params.get("arguments") or {})
        task_id = _task_id(params, task_header)
        if not name:
            return _payload(message_id, error=(_INVALID_PARAMS, "tools/call needs a name"))
        target = str(arguments.pop("target", ""))
        if not target:
            return _payload(
                message_id, error=(_INVALID_PARAMS, "tools/call needs a target argument")
            )
        for key in ("amount", "total", "value"):
            if key in arguments:
                arguments[key] = to_decimal(arguments[key])
        try:
            result = await runtime.agents.call_tool(
                workspace_id=principal.workspace_id,
                task_id=task_id,
                tool=str(name),
                target=target,
                arguments=arguments,
                actor_id=principal.actor_id,
                quoted_text=[str(item) for item in (params.get("quoted_text") or [])],
                record_facts=params.get("record_facts"),
                source_key=params.get("source_key"),
            )
        except MusterError as exc:
            # A refusal is a tool error the agent can read, not a transport failure.
            return _payload(
                message_id,
                result={
                    "content": [{"type": "text", "text": f"{exc.code}: {exc.message}"}],
                    "isError": True,
                    "structuredContent": exc.to_dict(),
                },
            )
        payload = result.to_tool_payload()
        return _payload(
            message_id,
            result={
                "content": [{"type": "text", "text": _describe(result)}],
                "isError": not result.executed,
                "structuredContent": payload,
            },
        )

    return _payload(message_id, error=(_METHOD_NOT_FOUND, f"unknown method {method!r}"))


async def _tools_for(runtime: Any, principal: Any, task_id: str) -> list[dict[str, Any]]:
    async with runtime.database.read_session(principal.workspace_id) as session:
        task = await TaskRepo(session, principal.workspace_id).ensure(task_id)
        if not task.work_order_id:
            return []
        work_order = await WorkOrderRepo(session, principal.workspace_id).get(task.work_order_id)
    return [
        {
            "name": schema["name"],
            "description": schema["description"],
            "inputSchema": schema["input_schema"],
        }
        for schema in tool_schemas(work_order)
    ]


def _task_id(params: dict[str, Any], task_header: str | None) -> str:
    return str(params.get("task_id") or task_header or "task_unassigned")


def _describe(result: Any) -> str:
    if result.executed:
        return (
            f"done once: {result.external_ref or 'no reference'} "
            f"(line {result.line_id}, attempts {result.attempts})"
        )
    if result.verdict == "pending_amendment":
        return (
            "not on the signed list. An amendment card is waiting for a human decision "
            f"({result.amendment_id}). Do not retry until it is decided."
        )
    if result.verdict == "drill_stopped":
        return "this was a planted drill and was stopped before any tool ran"
    return f"refused ({result.code}): {result.reason}"


def _payload(
    message_id: Any,
    *,
    result: dict[str, Any] | None = None,
    error: tuple[int, str] | None = None,
) -> dict[str, Any]:
    if error is not None:
        code, text = error
        return {"jsonrpc": JSONRPC, "id": message_id, "error": {"code": code, "message": text}}
    # Amounts travel as exact decimal strings: JSON has no decimal type, and turning
    # money into a float on the way out would undo the care taken everywhere else.
    body: dict[str, Any] = canonicalise(result or {}, allow_floats=True)
    return {"jsonrpc": JSONRPC, "id": message_id, "result": body}


def _error(message_id: Any, code: int, text: str) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={"jsonrpc": JSONRPC, "id": message_id, "error": {"code": code, "message": text}},
    )


__all__ = ["PROTOCOL_VERSION", "router"]
