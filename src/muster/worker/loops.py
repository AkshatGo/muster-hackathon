"""The worker loops."""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from dataclasses import dataclass
from datetime import UTC, timedelta
from typing import Any

import httpx

from muster.api.deps import Runtime, build_runtime
from muster.core.canonical import canonical_json
from muster.errors import MusterError, NotFound
from muster.journal.repo import JournalRepo, TaskRepo, WebhookRepo, WorkspaceRepo
from muster.leases import LeaseBusy
from muster.logging import configure, get_logger
from muster.plugs.recovery import ATTEMPT_ENDS
from muster.telemetry import CARDS_OPEN, WEBHOOK_DELIVERIES
from muster.webhooks.emitter import (
    EVENT_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    sign_payload,
)

logger = get_logger(__name__)


@dataclass(slots=True)
class WorkerConfig:
    expire_interval: float = 5.0
    webhook_interval: float = 2.0
    steering_interval: float = 300.0
    reconcile_interval: float = 60.0
    reconcile_after: timedelta = timedelta(minutes=2)
    webhook_max_attempts: int = 8
    webhook_timeout: float = 10.0
    once: bool = False


STEPS = ("expire_cards", "deliver_webhooks", "recompute_steering", "reconcile_open")


def heartbeat_keys() -> list[str]:
    return [f"muster:worker:{name}" for name in STEPS]


class Worker:
    """Runs the loops until cancelled."""

    def __init__(
        self,
        *,
        runtime: Runtime | None = None,
        config: WorkerConfig | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.runtime = runtime or build_runtime()
        self.config = config or WorkerConfig()
        self._client = client
        self._stopping = asyncio.Event()
        self._deadlines: dict[str, float] = {}

    def healthy(self) -> bool:
        now = time.monotonic()
        return not self._stopping.is_set() and all(
            self._deadlines.get(name, 0) > now for name in STEPS
        )

    async def workspaces(self) -> list[str]:
        async with self.runtime.database.read_session() as session:
            rows = await WorkspaceRepo(session).workspaces()
        return [row.id for row in rows]

    async def run(self) -> None:
        configure(level=self.runtime.settings.log_level, json_output=self.runtime.settings.log_json)
        logger.info("worker started", once=self.config.once)
        if self.runtime.database.is_sqlite:
            await self.runtime.database.create_all()
        if self.config.once:
            await self.tick()
            return
        tasks = [
            asyncio.create_task(self._loop(self.expire_cards, self.config.expire_interval)),
            asyncio.create_task(self._loop(self.deliver_webhooks, self.config.webhook_interval)),
            asyncio.create_task(self._loop(self.recompute_steering, self.config.steering_interval)),
            asyncio.create_task(self._loop(self.reconcile_open, self.config.reconcile_interval)),
        ]
        try:
            await self._stopping.wait()
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            logger.info("worker stopped")

    def stop(self) -> None:
        self._stopping.set()

    async def tick(self) -> dict[str, Any]:
        """One pass of every loop. Used by tests and by ``muster worker --once``."""
        return {
            "expired": await self.expire_cards(),
            "delivered": await self.deliver_webhooks(),
            "steering": await self.recompute_steering(),
            "reconciled": await self.reconcile_open(),
        }

    async def _loop(self, step: Any, interval: float) -> None:
        while not self._stopping.is_set():
            try:
                await step()
                ttl = max(30, int(3 * interval))
                self._deadlines[step.__name__] = time.monotonic() + ttl
                if self.runtime.settings.require_worker_heartbeat and self.runtime.redis:
                    await self.runtime.redis.set(f"muster:worker:{step.__name__}", "ok", ex=ttl)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("worker loop failed", step=step.__name__, error=str(exc)[:300])
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=interval)
            except TimeoutError:
                continue

    async def expire_cards(self) -> int:
        """Unanswered cards expire as rejections, and drill cards score as misses."""
        total = 0
        for workspace_id in await self.workspaces():
            total += await self.runtime.review.expire_due(workspace_id=workspace_id)
            pending = await self.runtime.review.queue(workspace_id=workspace_id, limit=500)
            CARDS_OPEN.set(len([card for card in pending if not card.get("capped")]))
        return total

    async def recompute_steering(self) -> int:
        changes = 0
        for workspace_id in await self.workspaces():
            applied = await self.runtime.scoreboard.steer(workspace_id=workspace_id)
            changes += len([item for item in applied if item.get("changed")])
        return changes

    async def reconcile_open(self) -> int:
        """Resolve intents whose outcome has been unknown for longer than the grace period.

        This is what closes the "crashed after paying, before replying" window without a
        person noticing: the downstream is asked about the key, and the journal is
        completed from its answer.
        """
        resolved = 0
        cutoff = self.runtime.clock.now() - self.config.reconcile_after
        for workspace_id in await self.workspaces():
            async with self.runtime.database.read_session(workspace_id) as session:
                task_ids = await JournalRepo(session, workspace_id).overdue_tasks(
                    cutoff=cutoff, terminal_types=ATTEMPT_ENDS
                )
            for task_id in task_ids:
                report = await self.runtime.recovery.resume(
                    workspace_id=workspace_id, task_id=task_id, cutoff=cutoff
                )
                resolved += report.committed_from_downstream + report.released
                if report.needs_human:
                    logger.warning(
                        "reconciliation needs a person",
                        task_id=task_id,
                        count=report.needs_human,
                    )
        return resolved

    async def deliver_webhooks(self) -> int:
        """Deliver from the outbox with signatures, retries and recorded failures."""
        delivered = 0
        client = await self._http()
        for workspace_id in await self.workspaces():
            async with self.runtime.database.read_session(workspace_id) as session:
                due = await WebhookRepo(session, workspace_id).due(now=self.runtime.clock.now())
            for item in due:
                try:
                    async with self.runtime.leases.hold(f"muster:delivery:{item.id}", wait=0):
                        delivered += await self._deliver_one(client, workspace_id, item.id)
                except LeaseBusy:
                    continue
        return delivered

    async def _deliver_one(
        self, client: httpx.AsyncClient, workspace_id: str, delivery_id: str
    ) -> int:
        # Recheck after acquiring ownership. Another worker may have sent this
        # item since the batch was read. No database transaction spans the HTTP call.
        async with self.runtime.database.read_session(workspace_id) as session:
            repo = WebhookRepo(session, workspace_id)
            delivery = await repo.pending(delivery_id, now=self.runtime.clock.now())
            if delivery is None:
                return 0
            try:
                endpoint = await repo.endpoint(delivery.endpoint_id)
            except NotFound:
                endpoint = None

        attempts = delivery.attempts
        next_try = None
        error: str | None
        if endpoint is None or endpoint.disabled_at is not None:
            status, error = "FAILED", "endpoint disabled or removed"
        else:
            body = canonical_json(delivery.payload, allow_floats=True)
            timestamp = str(int(self.runtime.clock.now().timestamp()))
            signature = sign_payload(secret=endpoint.secret, timestamp=timestamp, body=body)
            attempts += 1
            ok, error = await self._send(
                client,
                workspace_id=workspace_id,
                delivery_id=delivery.id,
                url=endpoint.url,
                event=delivery.event,
                payload=delivery.payload,
                body=body,
                signature=signature,
                timestamp=timestamp,
            )
            if ok:
                status = "DELIVERED"
            elif attempts >= self.config.webhook_max_attempts:
                status = "FAILED"
            else:
                status = "RETRY"
                backoff = min(2**attempts, 600) * (0.5 + random.random())
                next_try = self.runtime.clock.now() + timedelta(seconds=backoff)

        async with self.runtime.database.session(workspace_id) as session:
            await WebhookRepo(session, workspace_id).mark(
                delivery_id=delivery.id,
                status=status,
                attempts=attempts,
                error=error,
                next_try=next_try,
            )
        WEBHOOK_DELIVERIES.labels(status.lower()).inc()
        if status == "FAILED":
            logger.error("webhook gave up", delivery_id=delivery.id, attempts=attempts)
        return int(status == "DELIVERED")

    async def _send(
        self,
        client: httpx.AsyncClient,
        *,
        workspace_id: str,
        delivery_id: str,
        url: str,
        event: str,
        payload: dict[str, Any],
        body: str,
        signature: str,
        timestamp: str,
    ) -> tuple[bool, str | None]:
        """One delivery attempt to an HTTPS endpoint, a Slack channel or a Teams flow."""
        try:
            if url.startswith("slack:"):
                await self._send_slack(workspace_id, url.removeprefix("slack:"), event, payload)
                return True, None
            if url.startswith("teams+"):
                content = await self._teams_content(workspace_id, event, payload)
                response = await client.post(
                    url.removeprefix("teams+"), json=content, timeout=self.config.webhook_timeout
                )
            else:
                response = await client.post(
                    url,
                    content=body,
                    headers={
                        "content-type": "application/json",
                        "X-Muster-Delivery": delivery_id,
                        SIGNATURE_HEADER: signature,
                        TIMESTAMP_HEADER: timestamp,
                        EVENT_HEADER: event,
                    },
                    timeout=self.config.webhook_timeout,
                )
        except (httpx.HTTPError, httpx.InvalidURL, MusterError, ValueError) as exc:
            # Some destination URLs include credentials. Never persist them in errors.
            return False, type(exc).__name__
        if response.is_success:
            return True, None
        return False, f"HTTP {response.status_code}"

    async def _card_for(self, workspace_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        amendment_id = (payload.get("data") or {}).get("amendment_id")
        if not amendment_id:
            return None
        try:
            return await self.runtime.review.get(
                workspace_id=workspace_id, amendment_id=str(amendment_id)
            )
        except NotFound:
            return None

    async def _send_slack(
        self, workspace_id: str, channel: str, event: str, payload: dict[str, Any]
    ) -> None:
        from muster.chatops.slack import SlackClient, SlackError, card_blocks, escape

        settings = self.runtime.settings
        if not settings.slack_bot_token:
            raise SlackError(
                "a slack: endpoint is registered but MUSTER_SLACK_BOT_TOKEN is not set"
            )
        slack = SlackClient(
            token=settings.slack_bot_token.get_secret_value(), base_url=settings.slack_api_base
        )
        try:
            card = await self._card_for(workspace_id, payload) if event == "card.created" else None
            if card is not None and card.get("status") == "PENDING":
                message: dict[str, Any] = {
                    "channel": channel,
                    "text": f"Card awaiting review: {card.get('summary')}",
                    "blocks": card_blocks(
                        card, workspace_id=workspace_id, public_url=settings.public_url
                    ),
                    "unfurl_links": False,
                }
            else:
                data = payload.get("data") or {}
                parts = [f"*{escape(event)}*"]
                for key in ("amendment_id", "status", "decided_by", "work_order_id", "summary"):
                    if data.get(key):
                        parts.append(f"{key.replace('_', ' ')}: `{escape(data[key])}`")
                message = {"channel": channel, "text": " · ".join(parts), "unfurl_links": False}
            await slack.call("chat.postMessage", message)
        finally:
            await slack.aclose()

    async def _teams_content(
        self, workspace_id: str, event: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        from muster.chatops.teams import adaptive_card, event_card

        card = await self._card_for(workspace_id, payload) if event == "card.created" else None
        if card is not None:
            return adaptive_card(card, public_url=self.runtime.settings.public_url)
        return event_card(event, payload.get("data") or {})

    async def plant_scheduled_drills(self, *, per_workspace: int = 1) -> int:
        """Keep drills flowing even on a quiet day, so a check is never unmeasured."""
        planted = 0
        for workspace_id in await self.workspaces():
            for _ in range(per_workspace):
                result = await self.runtime.drills.maybe_plant(
                    workspace_id=workspace_id, cards_seen=0
                )
                if result:
                    planted += 1
        return planted

    async def close_expired_work_orders(self) -> int:
        """Close work orders past their expiry so unused lines cannot be revived."""
        closed = 0
        now = self.runtime.clock.now()
        for workspace_id in await self.workspaces():
            for order in await self.runtime.work_orders.recent(
                workspace_id=workspace_id, status="SIGNED", limit=200
            ):
                expires = order.get("expires_at")
                if expires and _parse(expires) <= now:
                    await self.runtime.work_orders.close(
                        workspace_id=workspace_id,
                        work_order_id=order["id"],
                        actor="muster:worker",
                    )
                    closed += 1
        return closed

    async def mark_stalled_tasks(self, *, after: timedelta = timedelta(hours=1)) -> int:
        """Flag tasks that stopped making progress, for the stuck-work-order runbook."""
        stalled = 0
        cutoff = self.runtime.clock.now() - after
        for workspace_id in await self.workspaces():
            async with self.runtime.database.session(workspace_id) as session:
                journal = JournalRepo(session, workspace_id)
                tasks = TaskRepo(session, workspace_id)
                for task_id in await journal.overdue_tasks(
                    cutoff=cutoff, terminal_types=ATTEMPT_ENDS
                ):
                    if await tasks.set_status(task_id, "NEEDS_ATTENTION"):
                        stalled += 1
        return stalled

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient()
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def _aware(value: Any) -> Any:

    return value if getattr(value, "tzinfo", None) else value.replace(tzinfo=UTC)


def _parse(value: str) -> Any:
    from datetime import datetime

    return _aware(datetime.fromisoformat(value))


async def main() -> None:  # pragma: no cover - process entry point
    worker = Worker()
    try:
        await worker.run()
    finally:
        await worker.aclose()
        await worker.runtime.aclose()
