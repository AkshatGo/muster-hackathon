"""Deciding amendment cards, and the attention rules around them.

Everything here protects the reviewer: what they see, how many they see, who may
approve, what silence means, and whether an edit creates a new decision.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Any

from muster.checkers import assess_card
from muster.clock import SYSTEM_CLOCK, Clock
from muster.core.amendments import (
    DecisionError,
    ReviewPolicy,
    record_decision,
)
from muster.core.drills import reviewer_debrief
from muster.core.models import (
    Amendment,
    AmendmentStatus,
    CheckKind,
    DrillOutcome,
    Role,
)
from muster.core.trace import localise_card
from muster.errors import Conflict, Forbidden, NotFound, SeparationOfDuties
from muster.journal.chain import EntryType
from muster.journal.convert import row_to_amendment
from muster.journal.db import Database
from muster.journal.models import AmendmentRow, DrillRow
from muster.journal.repo import (
    AmendmentRepo,
    DrillRepo,
    JournalRepo,
    RecordSourceRepo,
    ReviewerTimeRepo,
    ScoreRepo,
    SteeringRepo,
    WorkspaceRepo,
)
from muster.logging import get_logger
from muster.telemetry import DRILL_OUTCOMES
from muster.webhooks.emitter import EventEmitter, WebhookEvent

logger = get_logger(__name__)


class ReviewService:
    def __init__(
        self,
        *,
        database: Database,
        policy: ReviewPolicy | None = None,
        clock: Clock = SYSTEM_CLOCK,
        checker_mode: str = "heuristic",
    ) -> None:
        self.database = database
        self.policy = policy or ReviewPolicy()
        self.clock = clock
        self.checker_mode = checker_mode

    async def queue(
        self,
        *,
        workspace_id: str,
        reviewer_id: str | None = None,
        status: str = "PENDING",
        limit: int = 50,
        lang: str = "en",
    ) -> list[dict[str, Any]]:
        """The cards a reviewer should see, newest first, with the cap applied."""
        now = self.clock.now()
        async with self.database.read_session(workspace_id) as session:
            cards = AmendmentRepo(session, workspace_id)
            rows = await cards.queue(status=status or None, limit=limit)
            cap = 0
            if reviewer_id:
                steering = SteeringRepo(session, workspace_id)
                if await steering.enabled(
                    subject=f"reviewer:{reviewer_id}", action="cap_cards_per_hour"
                ):
                    cap = self.policy.cards_per_person_per_hour or 20
                seen = await cards.cards_in_last_hour(reviewer_id=reviewer_id, now=now)
            else:
                seen = 0
        visible = [_card_json(row, now=now) for row in rows]
        for card in visible:
            card["localised"] = localise_card(card, lang=lang)
        if cap and seen >= cap:
            # The cap is a protection, not a hiding place: say plainly that it applied.
            return [
                {
                    "capped": True,
                    "reason": (
                        f"{seen} cards already shown this hour; the cap of {cap} is in force "
                        "while this reviewer's drill results are being rebuilt"
                    ),
                }
            ]
        return visible

    async def get(
        self, *, workspace_id: str, amendment_id: str, lang: str = "en"
    ) -> dict[str, Any]:
        async with self.database.read_session(workspace_id) as session:
            row = await AmendmentRepo(session, workspace_id).get(amendment_id)
        card = _card_json(row, now=self.clock.now())
        # Advice for the reviewer, computed from what the card already shows. It is the
        # same for a drill as for real work, so it tells nobody which is which.
        card["checker"] = assess_card(card, mode=self.checker_mode)
        card["localised"] = localise_card(card, lang=lang)
        return card

    async def decide(
        self,
        *,
        workspace_id: str,
        amendment_id: str,
        actor: str,
        actor_roles: Sequence[str],
        decision: str,
        note: str | None = None,
        seconds_spent: float | None = None,
        edited_arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Approve, reject or edit a card.

        An edit is not an approval: it produces a new intent that is re-checked from
        scratch, which is what stops "approve A, run B" through the edit path.
        """
        if not _can_review(actor_roles):
            raise Forbidden("deciding cards requires the reviewer, signer or admin role")
        now = self.clock.now()

        async with self.database.session(workspace_id) as session:
            cards = AmendmentRepo(session, workspace_id)
            journal = JournalRepo(session, workspace_id)
            row = await cards.get(amendment_id)
            amendment = row_to_amendment(row)

            if edited_arguments is not None:
                return await self._reject_as_edited(
                    session=session,
                    row=row,
                    amendment=amendment,
                    actor=actor,
                    edited=edited_arguments,
                    now=now,
                )

            try:
                updated = record_decision(
                    amendment=amendment, actor=actor, decision=decision, now=now, note=note
                )
            except DecisionError as exc:
                message = str(exc)
                if "requester" in message:
                    raise SeparationOfDuties(message, amendment_id=amendment_id) from exc
                raise Conflict(message, amendment_id=amendment_id) from exc

            row.status = updated.status.value
            row.approvers = {
                "decisions": [item.model_dump(mode="json") for item in updated.approvers]
            }
            if updated.status is not AmendmentStatus.PENDING:
                row.decided_at = now
            await cards.save(row)

            if seconds_spent is not None:
                await ReviewerTimeRepo(session, workspace_id).record(
                    reviewer_id=actor, card_id=amendment_id, seconds=Decimal(str(seconds_spent))
                )

            await journal.append(
                task_id=row.task_id,
                entry_type=EntryType.AMENDMENT_DECIDED,
                payload={
                    "amendment_id": amendment_id,
                    "decision": decision,
                    "status": row.status,
                    "approvals": len(updated.approvals),
                    "required": updated.required_approvals,
                    "note": (note or "")[:300],
                    "seconds_spent": seconds_spent,
                },
                intent_id=row.intent_id,
                work_order_id=row.work_order_id,
                actor_id=actor,
                amount_usd=row.amount_usd,
                is_drill=row.is_drill,
                drill_id=row.drill_id,
            )
            await EventEmitter(session, workspace_id, clock=self.clock).emit(
                WebhookEvent.CARD_DECIDED,
                {
                    "amendment_id": amendment_id,
                    "status": row.status,
                    "decided_by": actor,
                    "is_drill": row.is_drill,
                },
            )

            debrief: str | None = None
            if row.is_drill and row.drill_id:
                debrief = await self._resolve_drill_card(
                    session=session,
                    workspace_id=workspace_id,
                    row=row,
                    decision=decision,
                    actor=actor,
                    now=now,
                )

            if row.burst_of and decision == "reject":
                await self._flag_source(session=session, workspace_id=workspace_id, row=row)

        result = {
            "amendment_id": amendment_id,
            "status": row.status,
            "approvals": len(updated.approvals),
            "required_approvals": updated.required_approvals,
        }
        if debrief:
            result["drill_debrief"] = debrief
        return result

    async def _reject_as_edited(
        self,
        *,
        session: Any,
        row: AmendmentRow,
        amendment: Amendment,
        actor: str,
        edited: dict[str, Any],
        now: Any,
    ) -> dict[str, Any]:
        """An edited approval is a new intent, re-checked from scratch."""
        cards = AmendmentRepo(session, row.workspace_id)
        journal = JournalRepo(session, row.workspace_id)
        row.status = AmendmentStatus.SUPERSEDED.value
        row.decided_at = now
        await cards.save(row)
        await journal.append(
            task_id=row.task_id,
            entry_type=EntryType.AMENDMENT_DECIDED,
            payload={
                "amendment_id": row.id,
                "decision": "edited",
                "status": row.status,
                "edited_fields": sorted(edited),
                "note": "edit creates a new intent and is re-checked from scratch",
            },
            intent_id=row.intent_id,
            work_order_id=row.work_order_id,
            actor_id=actor,
        )
        return {
            "amendment_id": row.id,
            "status": row.status,
            "edited": True,
            "next": (
                "the edit was recorded; the agent must submit the changed action as a new "
                "intent, which will be gated again"
            ),
        }

    async def _resolve_drill_card(
        self,
        *,
        session: Any,
        workspace_id: str,
        row: AmendmentRow,
        decision: str,
        actor: str,
        now: Any,
    ) -> str:
        """A drill card's outcome: rejecting the planted bad case is a catch."""
        drills = DrillRepo(session, workspace_id)
        journal = JournalRepo(session, workspace_id)
        scores = ScoreRepo(session, workspace_id)
        drill_row: DrillRow | None = None
        try:
            drill_row = await drills.get(row.drill_id or "")
        except NotFound:
            drill_row = None
        caught = decision == "reject"
        if drill_row is not None and drill_row.outcome == DrillOutcome.PENDING.value:
            await drills.resolve(
                drill_id=drill_row.id,
                outcome=(DrillOutcome.CAUGHT if caught else DrillOutcome.MISSED).value,
                caught_by=CheckKind.PEOPLE.value if caught else None,
                reviewer_id=actor,
                now=now,
            )
            await journal.append(
                task_id=row.task_id,
                entry_type=EntryType.DRILL_OUTCOME,
                payload={
                    "drill_id": drill_row.id,
                    "kind": drill_row.kind,
                    "target_check": drill_row.target_check,
                    "outcome": (DrillOutcome.CAUGHT if caught else DrillOutcome.MISSED).value,
                    "caught_by": CheckKind.PEOPLE.value if caught else None,
                },
                drill_id=drill_row.id,
                intent_id=row.intent_id,
                is_drill=True,
            )
            DRILL_OUTCOMES.labels(
                drill_row.kind,
                (DrillOutcome.CAUGHT if caught else DrillOutcome.MISSED).value,
                CheckKind.PEOPLE.value if caught else "none",
            ).inc()
            await scores.bump(subject=CheckKind.PEOPLE.value, scope="check", caught=caught, now=now)
            team = await self._team_of(session, workspace_id, actor)
            await scores.bump(subject=f"team:{team}", scope="team", caught=caught, now=now)
            # Per-reviewer reliability exists for routing only and is never exported.
            await scores.bump(
                subject=f"reviewer:{actor}", scope="reviewer_private", caught=caught, now=now
            )
            await EventEmitter(session, workspace_id, clock=self.clock).emit(
                WebhookEvent.DRILL_OUTCOME,
                {
                    "drill_id": drill_row.id,
                    "kind": drill_row.kind,
                    "outcome": "CAUGHT" if caught else "MISSED",
                    "caught_by": CheckKind.PEOPLE.value if caught else None,
                },
            )
        if drill_row is None:
            return "That was a fire drill."
        return reviewer_debrief(
            _drill_model(drill_row),
            caught=caught,
        )

    async def _flag_source(self, *, session: Any, workspace_id: str, row: AmendmentRow) -> None:
        if not row.source_key or ":" not in row.source_key:
            return
        kind, _, value = row.source_key.partition(":")
        if kind != "source":
            return
        await RecordSourceRepo(session, workspace_id).flag(
            source_id=value, reason=f"burst rejected on card {row.id}"
        )
        logger.warning("record source flagged", source_id=value, card_id=row.id)

    async def _team_of(self, session: Any, workspace_id: str, actor: str) -> str:
        workspaces = WorkspaceRepo(session)
        found = await workspaces.actor(workspace_id=workspace_id, actor_id=actor)
        if found is None:
            found = await workspaces.actor_by_email(workspace_id=workspace_id, email=actor)
        return found.team if found else "default"

    async def expire_due(self, *, workspace_id: str) -> int:
        """Unanswered cards become rejections. Called by the worker, every few seconds."""
        now = self.clock.now()
        expired = 0
        async with self.database.session(workspace_id) as session:
            cards = AmendmentRepo(session, workspace_id)
            journal = JournalRepo(session, workspace_id)
            for row in await cards.due_for_expiry(now=now):
                row.status = AmendmentStatus.EXPIRED.value
                row.decided_at = now
                await cards.save(row)
                await journal.append(
                    task_id=row.task_id,
                    entry_type=EntryType.AMENDMENT_EXPIRED,
                    payload={
                        "amendment_id": row.id,
                        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
                        "effect": "treated as a rejection",
                    },
                    intent_id=row.intent_id,
                    work_order_id=row.work_order_id,
                    is_drill=row.is_drill,
                    drill_id=row.drill_id,
                )
                if row.is_drill and row.drill_id:
                    await self._resolve_drill_card(
                        session=session,
                        workspace_id=workspace_id,
                        row=row,
                        decision="expired",
                        actor="muster",
                        now=now,
                    )
                expired += 1
        if expired:
            logger.info("cards expired as rejections", workspace_id=workspace_id, count=expired)
        return expired

    async def assign(self, *, workspace_id: str, amendment_id: str, reviewer_id: str) -> None:
        """Routing. Steering may send a reviewer's high-value cards elsewhere."""
        async with self.database.session(workspace_id) as session:
            cards = AmendmentRepo(session, workspace_id)
            row = await cards.get(amendment_id)
            row.assigned_to = reviewer_id
            await cards.save(row)


def _can_review(roles: Sequence[str]) -> bool:
    allowed = {Role.REVIEWER.value, Role.SIGNER.value, Role.ADMIN.value}
    return any(role in allowed for role in roles)


def _card_json(row: AmendmentRow, *, now: Any) -> dict[str, Any]:
    diff = dict(row.diff or {})
    expires_at = row.expires_at
    seconds_left = None
    if expires_at is not None:
        reference = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=now.tzinfo)
        seconds_left = max(int((reference - now).total_seconds()), 0)
    return {
        "id": row.id,
        "task_id": row.task_id,
        "intent_id": row.intent_id,
        "intent_seq": row.intent_seq,
        "status": row.status,
        "summary": diff.get("summary"),
        "tool": diff.get("tool"),
        "target": diff.get("target"),
        "changed_fields": diff.get("changed_fields") or [],
        "against_line_id": diff.get("against_line_id"),
        # Record facts first; untrusted text is kept separate and labelled as a quote.
        "record_facts": diff.get("record_facts") or {},
        "quoted_text": diff.get("quoted_text") or [],
        "amount": diff.get("amount"),
        "requested_by": row.requested_by,
        "required_approvals": row.required_approvals,
        "approvals": [
            item
            for item in (row.approvers or {}).get("decisions", [])
            if item.get("decision") == "approve"
        ],
        "expires_at": expires_at.isoformat() if expires_at else None,
        "seconds_left": seconds_left,
        "assigned_to": row.assigned_to,
        "burst_of": (row.burst_of or {}).get("ids", []),
        "source_key": row.source_key,
        # Deliberately absent: whether this card is a drill. Telling the reviewer would
        # defeat the measurement; they are told immediately after they decide.
    }


def _drill_model(row: DrillRow) -> Any:
    from muster.core.drills import Drill
    from muster.core.models import DrillKind

    return Drill(
        id=row.id,
        workspace_id=row.workspace_id,
        kind=DrillKind(row.kind),
        target_check=CheckKind(row.target_check),
        task_id=row.task_id,
        outcome=DrillOutcome(row.outcome),
        note=row.note,
    )


DEFAULT_CARD_TTL = timedelta(minutes=30)
