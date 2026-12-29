"""Microsoft Teams: cards as Adaptive Cards through a Teams Workflows webhook.

Register ``teams+<workflow webhook URL>`` for ``card.created``. Teams' incoming
workflows cannot call back into Muster, so the card carries the facts, the checker's
advice and an "Open to decide" button to the console, where the decision is made under
the reviewer's own sign-in. That keeps the identity that decides the same one SSO
verified, instead of trusting a name typed in a chat client.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def adaptive_card(card: Mapping[str, Any], *, public_url: str | None) -> dict[str, Any]:
    facts = [
        {"title": "Action", "value": str(card.get("tool"))},
        {"title": "Target", "value": str(card.get("target"))},
    ]
    if card.get("amount"):
        facts.append({"title": "Amount", "value": str(card["amount"])})
    for key, value in (card.get("record_facts") or {}).items():
        facts.append({"title": str(key).replace("_", " "), "value": str(value)})
    facts.append({"title": "Approvals needed", "value": str(card.get("required_approvals", 1))})
    if card.get("expires_at"):
        facts.append({"title": "Expires", "value": f"{card['expires_at']} (then rejected)"})

    body: list[dict[str, Any]] = [
        {
            "type": "TextBlock",
            "text": str(card.get("summary") or "Card awaiting review"),
            "weight": "Bolder",
            "size": "Medium",
            "wrap": True,
        },
        {
            "type": "TextBlock",
            "text": f"{', '.join(card.get('changed_fields') or []) or 'This action'} differ "
            "from the signed plan.",
            "wrap": True,
        },
        {"type": "FactSet", "facts": facts},
    ]
    checker = card.get("checker") or {}
    if checker.get("findings"):
        body.append(
            {
                "type": "TextBlock",
                "text": f"Checker: {checker.get('risk')} risk (advice only)",
                "weight": "Bolder",
                "color": "Attention" if checker.get("risk") == "high" else "Warning",
            }
        )
        for item in checker["findings"][:6]:
            body.append({"type": "TextBlock", "text": f"- {item['reason']}", "wrap": True})
    for quote in (card.get("quoted_text") or [])[:3]:
        body.append(
            {
                "type": "Container",
                "style": "emphasis",
                "items": [
                    {
                        "type": "TextBlock",
                        "text": "Unverified text from outside — never used as an argument",
                        "isSubtle": True,
                        "size": "Small",
                    },
                    # Plain text: Adaptive Cards would otherwise render markdown links.
                    {
                        "type": "TextBlock",
                        "text": str(quote)[:1500],
                        "wrap": True,
                        "fontType": "Monospace",
                    },
                ],
            }
        )
    content: dict[str, Any] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": body,
    }
    if public_url:
        content["actions"] = [
            {
                "type": "Action.OpenUrl",
                "title": "Open to decide",
                "url": f"{public_url}/console/cards/{card.get('id')}",
            }
        ]
    return {
        "type": "message",
        "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "content": content}
        ],
    }


def event_card(event: str, data: Mapping[str, Any]) -> dict[str, Any]:
    """Anything other than a new card: a one-line notice."""
    text = f"Muster: {event}"
    if data.get("amendment_id"):
        text += f" — card {data['amendment_id']}"
    if data.get("status"):
        text += f" is {data['status']}"
    if data.get("decided_by"):
        text += f" by {data['decided_by']}"
    return {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {
                    "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "type": "AdaptiveCard",
                    "version": "1.4",
                    "body": [{"type": "TextBlock", "text": text, "wrap": True}],
                },
            }
        ],
    }
