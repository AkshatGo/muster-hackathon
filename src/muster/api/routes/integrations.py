"""Inbound chat integrations. Slack posts here when a reviewer presses a button."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Request, Response

from muster.api.deps import get_runtime
from muster.chatops.slack import (
    APPROVE,
    REJECT,
    SlackClient,
    decided_blocks,
    verify_request,
)
from muster.errors import Forbidden, MusterError, NotFound
from muster.journal.repo import WorkspaceRepo
from muster.logging import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/integrations", tags=["integrations"], include_in_schema=False)


@router.post("/slack/interactions")
async def slack_interactions(request: Request) -> Response:
    runtime = get_runtime(request)
    settings = runtime.settings
    if not (settings.slack_signing_secret and settings.slack_bot_token):
        raise NotFound("the Slack app is not configured on this deployment")
    body = await request.body()
    verify_request(
        signing_secret=settings.slack_signing_secret.get_secret_value(),
        timestamp=request.headers.get("x-slack-request-timestamp", ""),
        body=body,
        signature=request.headers.get("x-slack-signature", ""),
    )
    raw = parse_qs(body.decode()).get("payload", ["{}"])[0]
    payload: dict[str, Any] = json.loads(raw)
    team = (payload.get("team") or {}).get("id")
    if settings.slack_team_id and team != settings.slack_team_id:
        raise Forbidden("this Slack workspace is not connected to Muster")
    if payload.get("type") != "block_actions":
        return Response(status_code=200)
    action = next(
        (
            item
            for item in payload.get("actions") or []
            if item.get("action_id") in {APPROVE, REJECT}
        ),
        None,
    )
    if action is None:
        return Response(status_code=200)

    response_url = str(payload.get("response_url") or "")
    slack = SlackClient(
        token=settings.slack_bot_token.get_secret_value(), base_url=settings.slack_api_base
    )
    try:
        await _decide(runtime, slack, payload, action, response_url)
    finally:
        await slack.aclose()
    # Slack wants an answer within three seconds; the visible result goes through
    # response_url, so the acknowledgement itself is empty.
    return Response(status_code=200)


async def _decide(
    runtime: Any,
    slack: SlackClient,
    payload: dict[str, Any],
    action: dict[str, Any],
    response_url: str,
) -> None:
    async def tell(text: str) -> None:
        await slack.respond(
            response_url,
            {"response_type": "ephemeral", "replace_original": False, "text": text},
        )

    try:
        target = json.loads(action.get("value") or "{}")
        workspace_id, amendment_id = str(target["w"]), str(target["a"])
    except (ValueError, KeyError):
        await tell("This button is malformed; open the card in the console instead.")
        return

    user_id = str((payload.get("user") or {}).get("id") or "")
    email = await slack.users_email(user_id) if user_id else None
    if not email:
        await tell(
            "Muster could not read your Slack email, so it cannot tell who you are. "
            "Ask an admin to grant the app users:read.email, or decide in the console."
        )
        return
    async with runtime.database.session(workspace_id) as session:
        actor = await WorkspaceRepo(session).actor_by_email(workspace_id=workspace_id, email=email)
    if actor is None:
        await tell(f"{email} is not a reviewer in this Muster workspace.")
        return
    roles = list((actor.roles or {}).get("roles", []))
    decision = "approve" if action.get("action_id") == APPROVE else "reject"
    try:
        result = await runtime.review.decide(
            workspace_id=workspace_id,
            amendment_id=amendment_id,
            actor=actor.email,
            actor_roles=roles,
            decision=decision,
            note="decided in Slack",
        )
    except MusterError as exc:
        await tell(f"Not recorded: {exc.message}")
        return

    card = await runtime.review.get(workspace_id=workspace_id, amendment_id=amendment_id)
    logger.info(
        "card decided in slack",
        amendment_id=amendment_id,
        actor=actor.email,
        decision=decision,
        status=card.get("status"),
    )
    if card.get("status") == "PENDING":
        await tell("Your approval is recorded. This card needs another approver.")
    else:
        await slack.respond(
            response_url,
            {
                "replace_original": True,
                "text": f"{card.get('summary')}: {card.get('status')}",
                "blocks": decided_blocks(card, status=str(card.get("status")), actor=actor.email),
            },
        )
    debrief = result.get("drill_debrief")
    if debrief:
        # Told to the person who decided, and only after they decided.
        await tell(str(debrief))
