"""Webhook endpoints: register a URL, see what is outstanding."""

from __future__ import annotations

import secrets
from typing import Any

from fastapi import APIRouter

from muster.api.deps import PrincipalDep, RuntimeDep
from muster.api.schemas import WebhookRequest
from muster.journal.repo import WebhookRepo

router = APIRouter(prefix="/v1/webhooks", tags=["webhooks"])


@router.post("", status_code=201)
async def register(
    body: WebhookRequest, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Register a signed callback. The secret is returned only at registration."""
    principal.require("admin")
    secret = body.secret or secrets.token_urlsafe(32)
    async with runtime.database.session(principal.workspace_id) as session:
        endpoint = await WebhookRepo(session, principal.workspace_id).add_endpoint(
            url=body.url, events=body.events, secret=secret
        )
    return {
        "endpoint_id": endpoint.id,
        "url": endpoint.url,
        "events": body.events,
        "secret": secret,
        "signature": {
            "header": "X-Muster-Signature",
            "algorithm": "HMAC-SHA256 over '<timestamp>.<body>'",
        },
    }


@router.get("")
async def list_endpoints(runtime: RuntimeDep, principal: PrincipalDep) -> dict[str, Any]:
    principal.require("admin")
    async with runtime.database.read_session(principal.workspace_id) as session:
        repo = WebhookRepo(session, principal.workspace_id)
        endpoints = await repo.endpoints()
        pending = await repo.pending_count()
    return {
        "endpoints": [
            {"id": item.id, "url": item.url, "events": (item.events or {}).get("events", [])}
            for item in endpoints
        ],
        "queued_deliveries": pending,
    }
