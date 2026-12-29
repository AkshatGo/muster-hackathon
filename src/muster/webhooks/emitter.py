"""Event emission and signing."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from muster.clock import SYSTEM_CLOCK, Clock
from muster.core.canonical import canonical_json
from muster.journal.repo import WebhookRepo

SIGNATURE_HEADER = "X-Muster-Signature"
TIMESTAMP_HEADER = "X-Muster-Timestamp"
EVENT_HEADER = "X-Muster-Event"


class WebhookEvent(StrEnum):
    CARD_CREATED = "card.created"
    CARD_DECIDED = "card.decided"
    DRILL_OUTCOME = "drill.outcome"
    TASK_TRIPPED = "task.tripped"
    SCORES_UPDATED = "scores.updated"
    WORK_ORDER_SIGNED = "work_order.signed"
    RECONCILIATION_MISMATCH = "reconciliation.mismatch"


def sign_payload(*, secret: str, timestamp: str, body: str) -> str:
    """HMAC-SHA256 over ``timestamp.body``, hex encoded.

    The timestamp is inside the signed material so a captured delivery cannot be
    replayed later against a receiver that checks freshness.
    """
    message = f"{timestamp}.{body}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify_signature(*, secret: str, timestamp: str, body: str, signature: str) -> bool:
    expected = sign_payload(secret=secret, timestamp=timestamp, body=body)
    return hmac.compare_digest(expected, signature)


class EventEmitter:
    """Writes deliveries into the outbox inside the caller's transaction.

    Emission is part of the same transaction as the decision it reports, so a card can
    never exist without its webhook being queued, and a rolled-back decision never
    emits one.
    """

    def __init__(
        self, session: AsyncSession, workspace_id: str, *, clock: Clock = SYSTEM_CLOCK
    ) -> None:
        self.repo = WebhookRepo(session, workspace_id)
        self.workspace_id = workspace_id
        self.clock = clock

    async def emit(self, event: WebhookEvent, payload: Mapping[str, Any]) -> int:
        endpoints = await self.repo.endpoints(event.value)
        body = {
            "event": event.value,
            "workspace_id": self.workspace_id,
            "data": dict(payload),
        }
        for endpoint in endpoints:
            await self.repo.enqueue(
                endpoint_id=endpoint.id,
                event=event.value,
                payload=body,
                now=self.clock.now(),
            )
        return len(endpoints)

    @staticmethod
    def body_text(payload: Mapping[str, Any]) -> str:
        return canonical_json(payload, allow_floats=True)
