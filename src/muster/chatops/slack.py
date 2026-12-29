"""The Slack app: cards as messages with Approve and Reject buttons.

Setup (also in docs/chat-approvals.md):

1. Create a Slack app with the bot scopes ``chat:write``, ``users:read`` and
   ``users:read.email``, and install it to the workspace.
2. Turn on Interactivity with the request URL
   ``<MUSTER_PUBLIC_URL>/integrations/slack/interactions``.
3. Set ``MUSTER_SLACK_BOT_TOKEN``, ``MUSTER_SLACK_SIGNING_SECRET`` and, to pin the app
   to one Slack workspace, ``MUSTER_SLACK_TEAM_ID``.
4. Register ``slack:<channel id>`` as a webhook for ``card.created`` and invite the bot.

Who decides is the Slack user's verified email, looked up in the Muster directory for
the card's workspace. Someone not in the directory, or without a reviewing role, is
refused -- being in the channel is not authority.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from typing import Any

import httpx

from muster.errors import MusterError, Unauthenticated

APPROVE = "muster_approve"
REJECT = "muster_reject"
MAX_SKEW_SECONDS = 300


class SlackError(MusterError):
    code = "slack_error"
    http_status = 502


def escape(text: Any) -> str:
    """Slack mrkdwn escaping. Untrusted text must not become a mention or a link."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def verify_request(
    *, signing_secret: str, timestamp: str, body: bytes, signature: str, now: float | None = None
) -> None:
    """Slack's v0 signature over ``v0:<timestamp>:<body>``, with a freshness window."""
    try:
        stamp = int(timestamp)
    except (TypeError, ValueError) as exc:
        raise Unauthenticated("missing Slack timestamp") from exc
    if abs((now if now is not None else time.time()) - stamp) > MAX_SKEW_SECONDS:
        raise Unauthenticated("stale Slack request")
    base = b"v0:" + str(stamp).encode() + b":" + body
    expected = "v0=" + hmac.new(signing_secret.encode(), base, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature or ""):
        raise Unauthenticated("bad Slack signature")


def card_blocks(
    card: Mapping[str, Any], *, workspace_id: str, public_url: str | None
) -> list[dict[str, Any]]:
    """Facts first, untrusted text quoted and labelled, then the decision buttons."""
    facts = [
        f"*Action*  `{escape(card.get('tool'))}`",
        f"*Target*  `{escape(card.get('target'))}`",
    ]
    if card.get("amount"):
        facts.append(f"*Amount*  `{escape(card['amount'])}`")
    for key, value in (card.get("record_facts") or {}).items():
        facts.append(f"*{escape(str(key).replace('_', ' '))}*  `{escape(value)}`")
    facts.append(f"*Requested by*  {escape(card.get('requested_by') or 'agent')}")
    facts.append(f"*Approvals needed*  {escape(card.get('required_approvals', 1))}")

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": str(card.get("summary") or "Card")[:150]},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"{escape(', '.join(card.get('changed_fields') or []) or 'This action')} "
                    "differ from the signed plan."
                ),
            },
        },
        {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(facts)[:2900]}},
    ]
    checker = card.get("checker") or {}
    if checker.get("findings"):
        lines = "\n".join(f"• {escape(item['reason'])}" for item in checker["findings"][:6])
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Checker: {escape(checker.get('risk'))} risk* (advice only)\n{lines}",
                },
            }
        )
    for quote in (card.get("quoted_text") or [])[:3]:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": "_Unverified text from outside — never used as an argument:_\n> "
                        + escape(str(quote)[:1500]).replace("\n", "\n> "),
                    }
                ],
            }
        )
    value = json.dumps({"w": workspace_id, "a": card.get("id")}, separators=(",", ":"))
    elements: list[dict[str, Any]] = [
        {
            "type": "button",
            "action_id": APPROVE,
            "style": "primary",
            "text": {"type": "plain_text", "text": "Approve"},
            "value": value,
            "confirm": {
                "title": {"type": "plain_text", "text": "Approve this exact action?"},
                "text": {
                    "type": "mrkdwn",
                    "text": "Your approval binds to this action. If the agent changes "
                    "anything, it stops matching and nothing runs.",
                },
                "confirm": {"type": "plain_text", "text": "Approve"},
                "deny": {"type": "plain_text", "text": "Cancel"},
            },
        },
        {
            "type": "button",
            "action_id": REJECT,
            "style": "danger",
            "text": {"type": "plain_text", "text": "Reject"},
            "value": value,
        },
    ]
    if public_url:
        elements.append(
            {
                "type": "button",
                "action_id": "muster_open",
                "text": {"type": "plain_text", "text": "Open in console"},
                "url": f"{public_url}/console/cards/{card.get('id')}",
            }
        )
    blocks.append({"type": "actions", "block_id": "muster_decide", "elements": elements})
    if card.get("expires_at"):
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"Expires {escape(card['expires_at'])}; unanswered means rejected.",
                    }
                ],
            }
        )
    return blocks


def decided_blocks(card: Mapping[str, Any], *, status: str, actor: str) -> list[dict[str, Any]]:
    verb = {"APPROVED": "Approved", "REJECTED": "Rejected", "PENDING": "Approval recorded"}.get(
        status, status.title()
    )
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*{escape(card.get('summary') or 'Card')}*\n"
                f"`{escape(card.get('tool'))}` → `{escape(card.get('target'))}`",
            },
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"{verb} by {escape(actor)}"}],
        },
    ]


class SlackClient:
    def __init__(
        self,
        *,
        token: str,
        base_url: str = "https://slack.com/api",
        client: httpx.AsyncClient | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.token = token
        self.base_url = base_url.rstrip("/")
        self._client = client
        self._owns = client is None
        self.timeout = timeout

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self._client

    async def call(self, method: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        client = await self._http()
        response = await client.post(
            f"{self.base_url}/{method}",
            json=dict(payload),
            headers={
                "authorization": f"Bearer {self.token}",
                "content-type": "application/json; charset=utf-8",
            },
        )
        if response.status_code == 429:
            raise SlackError("Slack rate limited the call", method=method)
        data: dict[str, Any] = response.json()
        if not data.get("ok"):
            raise SlackError(f"Slack {method} failed: {data.get('error')}", method=method)
        return data

    async def users_email(self, user_id: str) -> str | None:
        client = await self._http()
        response = await client.get(
            f"{self.base_url}/users.info",
            params={"user": user_id},
            headers={"authorization": f"Bearer {self.token}"},
        )
        data = response.json()
        if not data.get("ok"):
            return None
        email = ((data.get("user") or {}).get("profile") or {}).get("email")
        return str(email).lower() if email else None

    async def respond(self, response_url: str, payload: Mapping[str, Any]) -> None:
        # response_url is Slack's, and only ever reached on hooks.slack.com.
        if not response_url.startswith("https://hooks.slack.com/"):
            return
        client = await self._http()
        await client.post(response_url, json=dict(payload))

    async def aclose(self) -> None:
        if self._client is not None and self._owns:
            await self._client.aclose()
            self._client = None
