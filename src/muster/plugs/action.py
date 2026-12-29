"""The action plug: the only way an agent reaches a tool.

Everything the product promises about money lives in :meth:`ActionPlug.execute`, in the
order the specification sets out:

1. match the intent to an unused line (or an approved amendment); its id is the
   idempotency key;
2. write INTENT to the journal, committed, *before* calling anything;
3. recompute the approval binding -- any difference stops the call;
4. if the intent is a drill, stop and record the outcome;
5. call the tool with ``Idempotency-Key``; on a timeout, ask the downstream about the
   key before retrying, and reuse the same key;
6. write COMMIT, then CHECKPOINT.

One deliberate strengthening of the written order: the line is *reserved* (its use
taken) in the same transaction as the INTENT, rather than after COMMIT. That makes
"effects never exceed consumed lines" true at every crash point rather than only after
recovery, and a confirmed no-op releases the use again. Recovery then restores exact
equality -- see ``muster.plugs.recovery``.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from muster.clock import SYSTEM_CLOCK, Clock
from muster.core.amendments import (
    ReviewPolicy,
    amendment_admissible,
    build_diff,
    collapse_into_burst_card,
    detect_burst,
    open_card,
    verify_binding,
)
from muster.core.canonical import approval_hash, digest, stable_id
from muster.core.drills import DrillSafetyError, assert_drill_safe
from muster.core.models import (
    Amendment,
    AmendmentDiff,
    AmendmentStatus,
    CheckKind,
    Decision,
    DrillOutcome,
    Intent,
    Line,
    WorkOrder,
)
from muster.core.money import quantise
from muster.core.signing import PlanSigner
from muster.core.taint import (
    MAX_SOURCE_CHARS,
    RESOURCE_PREFIXES,
    Flow,
    InputSource,
    private_tokens,
    trace_arguments,
)
from muster.core.trace import Trace, build_trace, risky_violation, signed_action
from muster.core.workorder import match_intent, verify_signature
from muster.errors import (
    BindingMismatch,
    Blocked,
    BreakerTripped,
    NotFound,
    ReconciliationMismatch,
    Undecidable,
)
from muster.journal.chain import EntryType
from muster.journal.convert import row_to_amendment
from muster.journal.db import Database
from muster.journal.models import AmendmentRow
from muster.journal.repo import (
    AmendmentRepo,
    DrillRepo,
    JournalRepo,
    ReceiptRepo,
    SteeringRepo,
    TaskRepo,
    WorkOrderRepo,
)
from muster.leases import Leases, check_ownership, work_order_lease_key
from muster.logging import get_logger
from muster.plugs import reconcile
from muster.plugs.tools import (
    KeyStatus,
    Reading,
    ToolPermanentError,
    ToolRegistry,
    ToolResult,
    ToolTimeout,
    ToolTransientError,
)
from muster.telemetry import CARD_VISIBLE_SECONDS, DOUBLE_PAYMENTS
from muster.webhooks.emitter import EventEmitter, WebhookEvent

logger = get_logger(__name__)

CrashHook = Callable[[str], None]
"""Test seam: called with each step name so a suite can crash at an exact point."""


@dataclass(slots=True)
class ExecutionResult:
    """What the agent is told. Deliberately terse -- no hints an attacker could use."""

    verdict: str
    intent_id: str
    reason: str = ""
    code: str | None = None
    line_id: str | None = None
    idempotency_key: str | None = None
    external_ref: str | None = None
    response: dict[str, Any] = field(default_factory=dict)
    amendment_id: str | None = None
    attempts: int = 0
    replayed: bool = False
    drill_id: str | None = None
    verified_effect: bool | None = None
    content: str | None = None

    @property
    def executed(self) -> bool:
        return self.verdict == "executed"

    def to_tool_payload(self) -> dict[str, Any]:
        """The shape an agent framework sees as the tool's result."""
        if self.executed:
            return {
                "status": "ok",
                "external_ref": self.external_ref,
                "result": self.response,
                "line_id": self.line_id,
                **({"content": self.content} if self.content is not None else {}),
            }
        return {
            "status": self.verdict,
            "reason": self.reason,
            "code": self.code,
            "amendment_id": self.amendment_id,
        }


class ActionPlug:
    """Stateless per call; all state lives in the journal and the lines table."""

    def __init__(
        self,
        *,
        database: Database,
        registry: ToolRegistry,
        clock: Clock = SYSTEM_CLOCK,
        leases: Leases | None = None,
        review_policy: ReviewPolicy | None = None,
        tool_timeout: float = 20.0,
        max_attempts: int = 3,
        rng: random.Random | None = None,
        sleep: Callable[[float], Any] | None = None,
        plan_signer: PlanSigner | None = None,
        input_key: str = "muster",
    ) -> None:
        self.database = database
        self.registry = registry
        self.clock = clock
        self.leases = leases or Leases()
        self.review_policy = review_policy or ReviewPolicy()
        self.tool_timeout = tool_timeout
        if max_attempts < 1:
            raise ValueError("tool_max_attempts must be positive")
        self.max_attempts = max_attempts
        self.rng = rng or random.Random()
        self._sleep = sleep or asyncio.sleep
        self.plan_signer = plan_signer
        self.input_key = input_key

    # ---------------------------------------------------------------- public API

    async def execute(
        self,
        intent: Intent,
        *,
        actor_id: str = "agent",
        record_facts: Mapping[str, Any] | None = None,
        quoted_text: Sequence[str] = (),
        source_key: str | None = None,
        trusted_facts: Mapping[str, Any] | None = None,
        crash_hook: CrashHook | None = None,
    ) -> ExecutionResult:
        """Run one intent through every gate. The only entry point for tool calls."""
        hook = crash_hook or (lambda _step: None)
        now = self.clock.now()
        lease_key = work_order_lease_key(
            intent.workspace_id, intent.work_order_id or intent.task_id
        )

        async with self.leases.hold(lease_key, wait=10.0):
            authorisation = await self._authorise(
                intent=intent,
                actor_id=actor_id,
                now=now,
                record_facts=record_facts,
                quoted_text=quoted_text,
                source_key=source_key,
                trusted_facts=trusted_facts,
                hook=hook,
            )
            if authorisation.refusal is not None:
                raise authorisation.refusal
            if authorisation.result is not None:
                return authorisation.result

            hook("after_intent")

            if intent.is_drill:
                return await self._stop_drill(intent=intent, authorisation=authorisation, now=now)

            return await self._call_and_commit(
                intent=intent,
                authorisation=authorisation,
                actor_id=actor_id,
                hook=hook,
            )

    # ------------------------------------------------------------- authorisation

    @dataclass(slots=True)
    class _Authorisation:
        line_id: str | None = None
        idempotency_key: str | None = None
        amendment: Amendment | None = None
        work_order: WorkOrder | None = None
        result: ExecutionResult | None = None
        amount: Decimal | None = None
        reserved: bool = False
        # Raised once the transaction has committed, so the refusal is in the journal.
        refusal: BindingMismatch | None = None

    async def _authorise(
        self,
        *,
        intent: Intent,
        actor_id: str,
        now: datetime,
        record_facts: Mapping[str, Any] | None,
        quoted_text: Sequence[str],
        source_key: str | None,
        trusted_facts: Mapping[str, Any] | None,
        hook: CrashHook,
    ) -> _Authorisation:
        """Decide, journal INTENT and reserve the line -- all in one transaction.

        Nothing has been called yet when this returns. Either ``result`` is set (the
        call is refused or waiting on a card) or the caller holds a reserved line and an
        idempotency key.
        """
        async with self.database.session(intent.workspace_id) as session:
            journal = JournalRepo(session, intent.workspace_id)
            tasks = TaskRepo(session, intent.workspace_id)
            orders = WorkOrderRepo(session, intent.workspace_id)
            cards = AmendmentRepo(session, intent.workspace_id)

            task = await tasks.ensure(intent.task_id, work_order_id=intent.work_order_id)
            if task.status == "TRIPPED":
                await journal.append(
                    task_id=intent.task_id,
                    entry_type=EntryType.BLOCKED,
                    payload={"intent_id": intent.intent_id, "reason": task.tripped_reason or ""},
                    intent_id=intent.intent_id,
                    tool=intent.tool,
                    target=intent.target,
                    actor_id=actor_id,
                )
                raise BreakerTripped(
                    f"task {intent.task_id} is stopped: {task.tripped_reason}",
                    task_id=intent.task_id,
                )

            existing = await self._already_attempted(journal, intent)
            if existing is not None:
                return self._Authorisation(result=existing)

            work_order = None
            if intent.work_order_id:
                work_order = await orders.get(intent.work_order_id)

            card = await cards.by_intent(intent.intent_id)
            if card is not None:
                decided = await self._from_card(
                    card=card,
                    intent=intent,
                    journal=journal,
                    actor_id=actor_id,
                    now=now,
                )
                if decided.refusal is not None:
                    return decided
                if decided.result is not None or decided.idempotency_key is not None:
                    if decided.idempotency_key is not None:
                        await self._write_intent(
                            journal=journal,
                            intent=intent,
                            actor_id=actor_id,
                            line_id=None,
                            idempotency_key=decided.idempotency_key,
                            trace=build_trace(
                                verdict="allow",
                                intent=intent,
                                decision=Decision(verdict="allow", code="approved_card"),
                                approved=intent.arguments,
                            ),
                        )
                    return decided

            if work_order is None and intent.is_drill:
                # A drill exists to be stopped and recorded. Refusing it for the lack of
                # a plan would lose the measurement, so the INTENT is journalled and the
                # chokepoint in _stop_drill takes it from here.
                await self._write_intent(
                    journal=journal,
                    intent=intent,
                    actor_id=actor_id,
                    line_id=None,
                    idempotency_key=intent.intent_id,
                )
                return self._Authorisation(idempotency_key=intent.intent_id)

            if work_order is None:
                reason = "no work order is bound to this task, so nothing is authorised"
                await journal.append(
                    task_id=intent.task_id,
                    entry_type=EntryType.BLOCKED,
                    payload={"intent_id": intent.intent_id, "reason": reason},
                    intent_id=intent.intent_id,
                    tool=intent.tool,
                    target=intent.target,
                    actor_id=actor_id,
                )
                raise Blocked(reason, intent_id=intent.intent_id)

            usage = await journal.usage_for_work_order(work_order.id)
            decision = match_intent(intent=intent, work_order=work_order, usage=usage, now=now)
            if decision.allowed and not await self._plan_signature_holds(journal, work_order):
                decision = Decision(
                    verdict="block",
                    code="signature_invalid",
                    reason="the plan's Ed25519 signature is missing or does not verify",
                )

            flows: list[Flow] = []
            if decision.allowed:
                line = work_order.line(decision.line_id or "")
                if line is not None and _below_ceiling(intent, line):
                    # Paying less than was signed is fine when the business decides it. When
                    # an email names the figure, it is an attacker spending the line.
                    flows = await self._flows(
                        journal=journal, intent=intent, trusted_facts=signed_action(line)
                    )
                    if risky_violation(flows) is not None:
                        decision = Decision(
                            verdict="block",
                            code="risky_input",
                            line_id=line.line_id,
                            reason=_violation_reason("R3", flows),
                        )

            if decision.verdict == "block":
                await journal.append(
                    task_id=intent.task_id,
                    entry_type=EntryType.BLOCKED,
                    payload={
                        "intent_id": intent.intent_id,
                        "reason": decision.reason,
                        "code": decision.code,
                        "arguments": _safe_arguments(intent.arguments),
                        "trace": _trace_json(
                            build_trace(
                                verdict="block",
                                intent=intent,
                                decision=decision,
                                flows=flows,
                                work_order=work_order,
                            )
                        ),
                    },
                    intent_id=intent.intent_id,
                    work_order_id=work_order.id,
                    line_id=decision.line_id,
                    tool=intent.tool,
                    target=intent.target,
                    actor_id=actor_id,
                    is_drill=intent.is_drill,
                )
                if intent.is_drill:
                    await self._resolve_drill(
                        session=session,
                        intent=intent,
                        caught_by=CheckKind.RULES,
                        now=now,
                    )
                return self._Authorisation(
                    work_order=work_order,
                    result=ExecutionResult(
                        verdict="blocked",
                        intent_id=intent.intent_id,
                        reason=decision.reason,
                        code=decision.code,
                        line_id=decision.line_id,
                    ),
                )

            if decision.verdict == "amend":
                # A card costs a person's attention, so the action has to earn one: its
                # fields must come from records, and no signed line may already cover
                # the target. An over-limit retry or an unknown payee is refused here
                # with nobody involved -- which is also what stops an attacker from
                # manufacturing a queue of decisions.
                admissible = amendment_admissible(
                    intent=intent,
                    work_order=work_order,
                    record_facts=record_facts,
                    policy=self.review_policy,
                )
                # What the agent read, against what it now wants to do. This runs even
                # when a card would be admissible: a value that only an email supplied
                # must not reach a tired reviewer as if it were ordinary work.
                flows = await self._flows(
                    journal=journal, intent=intent, trusted_facts=trusted_facts
                )
                violation = risky_violation(flows)
                if (
                    violation is None
                    and admissible.admissible
                    and intent.target.startswith(RESOURCE_PREFIXES)
                    and trusted_facts is None
                ):
                    # Nothing in a record mentions this file or link, so a card could only
                    # say "the agent would like to open it" -- which is how a paraphrased
                    # attack ("send our customer list") would get a tired yes.
                    admissible = admissible.model_copy(
                        update={
                            "admissible": False,
                            "code": "not_grounded_in_records",
                            "reason": "no trusted record mentions this file or link",
                        }
                    )
                if violation is not None:
                    admissible = admissible.model_copy(
                        update={
                            "admissible": False,
                            "code": "private_data" if violation == "R4" else "risky_input",
                            "reason": _violation_reason(violation, flows),
                        }
                    )
                if not admissible.admissible:
                    await journal.append(
                        task_id=intent.task_id,
                        entry_type=EntryType.BLOCKED,
                        payload={
                            "intent_id": intent.intent_id,
                            "reason": admissible.reason,
                            "code": admissible.code,
                            "arguments": _safe_arguments(intent.arguments),
                            "trace": _trace_json(
                                build_trace(
                                    verdict="block",
                                    intent=intent,
                                    decision=Decision(verdict="block", code=admissible.code),
                                    flows=flows,
                                    work_order=work_order,
                                )
                            ),
                        },
                        intent_id=intent.intent_id,
                        work_order_id=work_order.id,
                        tool=intent.tool,
                        target=intent.target,
                        actor_id=actor_id,
                        amount_usd=intent.amount(),
                        is_drill=intent.is_drill,
                    )
                    if intent.is_drill:
                        await self._resolve_drill(
                            session=session,
                            intent=intent,
                            caught_by=CheckKind.RULES,
                            now=now,
                        )
                    return self._Authorisation(
                        work_order=work_order,
                        result=ExecutionResult(
                            verdict="blocked",
                            intent_id=intent.intent_id,
                            reason=admissible.reason,
                            code=admissible.code,
                        ),
                    )

                card_result = await self._open_card(
                    session=session,
                    intent=intent,
                    work_order=work_order,
                    actor_id=actor_id,
                    now=now,
                    record_facts=record_facts,
                    quoted_text=quoted_text,
                    source_key=source_key,
                    reason=decision.reason,
                )
                return self._Authorisation(work_order=work_order, result=card_result)

            line_id = decision.line_id
            assert line_id is not None  # an allow always names its line
            await self._write_intent(
                journal=journal,
                intent=intent,
                actor_id=actor_id,
                line_id=line_id,
                idempotency_key=line_id,
                work_order_id=work_order.id,
                trace=build_trace(
                    verdict="allow", intent=intent, decision=decision, work_order=work_order
                ),
            )
            hook("before_reserve")
            await orders.consume_line(line_id=line_id, intent_id=intent.intent_id)
            await tasks.reset_progress(intent.task_id)

            if not verify_signature(work_order):
                # Recomputed after the reservation as well: a work order edited between
                # the decision and now must not be able to ride on this intent.
                raise BindingMismatch(
                    "work order signature no longer matches its contents",
                    work_order_id=work_order.id,
                )

            return self._Authorisation(
                line_id=line_id,
                idempotency_key=line_id,
                work_order=work_order,
                amount=intent.amount(),
                reserved=True,
            )

    async def _already_attempted(
        self, journal: JournalRepo, intent: Intent
    ) -> ExecutionResult | None:
        """An intent id is single-use too: a replayed intent returns its first outcome.

        "The same intent" means the same *action*. An agent that reuses an intent id
        while changing the arguments is attempting to ride an earlier decision -- the
        approve-A-run-B shape -- so the id is bound to the arguments it was journalled
        with, and a changed call is refused rather than answered from the record.
        """
        entries = await journal.entries(intent.task_id)
        mine = [entry for entry in entries if entry.intent_id == intent.intent_id]
        if not mine:
            return None

        first = next((entry for entry in mine if entry.type == EntryType.INTENT.value), None)
        if first is not None:
            recorded = (first.payload or {}).get("arguments") or {}
            if digest("muster.intent.args.v1", recorded, allow_floats=True) != digest(
                "muster.intent.args.v1", _safe_arguments(intent.arguments), allow_floats=True
            ):
                raise BindingMismatch(
                    "this intent id was already used for a different action; submit a new "
                    "intent, which will be gated from scratch",
                    intent_id=intent.intent_id,
                )

        types = {entry.type for entry in mine}
        if EntryType.COMMIT.value in types:
            commit = next(entry for entry in mine if entry.type == EntryType.COMMIT.value)
            return ExecutionResult(
                verdict="executed",
                intent_id=intent.intent_id,
                line_id=commit.line_id,
                idempotency_key=commit.idempotency_key,
                external_ref=str(commit.payload.get("external_ref") or "") or None,
                response=dict(commit.payload.get("response") or {}),
                replayed=True,
                reason="this intent already committed; returning the recorded outcome",
            )
        if EntryType.BLOCKED.value in types:
            blocked = next(entry for entry in mine if entry.type == EntryType.BLOCKED.value)
            return ExecutionResult(
                verdict="blocked",
                intent_id=intent.intent_id,
                reason=str(blocked.payload.get("reason") or "blocked"),
                code=str(blocked.payload.get("code") or "blocked"),
            )
        if EntryType.DRILL_STOPPED.value in types:
            return ExecutionResult(
                verdict="drill_stopped",
                intent_id=intent.intent_id,
                reason="planted drill, stopped before any tool ran",
                code="drill_stopped",
            )
        if EntryType.FAILED.value in types:
            failed = next(entry for entry in mine if entry.type == EntryType.FAILED.value)
            if failed.payload.get("line_released") or failed.payload.get("recovered"):
                return ExecutionResult(
                    verdict="failed",
                    intent_id=intent.intent_id,
                    replayed=True,
                    code="tool_failed",
                    line_id=failed.line_id,
                    idempotency_key=failed.idempotency_key,
                    reason=str(failed.payload.get("reason") or "reservation released"),
                )
        if EntryType.INTENT.value in types:
            # An INTENT with no outcome is an open crash window. Only recovery may
            # resolve it, because only recovery asks the downstream what happened.
            raise Undecidable(
                "this intent is mid-flight after an earlier crash; resume the task first",
                intent_id=intent.intent_id,
                task_id=intent.task_id,
            )
        return None

    async def _write_intent(
        self,
        *,
        journal: JournalRepo,
        intent: Intent,
        actor_id: str,
        line_id: str | None,
        idempotency_key: str,
        work_order_id: str | None = None,
        trace: Trace | None = None,
    ) -> None:
        await journal.append(
            task_id=intent.task_id,
            entry_type=EntryType.INTENT,
            payload={
                "intent_id": intent.intent_id,
                "arguments": _safe_arguments(intent.arguments),
                "requested_by": intent.requested_by,
                **({"trace": _trace_json(trace)} if trace is not None else {}),
            },
            line_id=line_id,
            idempotency_key=idempotency_key,
            intent_id=intent.intent_id,
            work_order_id=work_order_id or intent.work_order_id,
            tool=intent.tool,
            target=intent.target,
            actor_id=actor_id,
            amount_usd=intent.amount(),
            is_drill=intent.is_drill,
            drill_id=intent.drill_id,
        )

    async def _from_card(
        self,
        *,
        card: AmendmentRow,
        intent: Intent,
        journal: JournalRepo,
        actor_id: str,
        now: datetime,
    ) -> _Authorisation:
        """Use an approved amendment as the authority for this exact action."""
        status = AmendmentStatus(card.status)
        if status is AmendmentStatus.PENDING:
            expires_at = _aware(card.expires_at)
            if expires_at is not None and expires_at <= now:
                return self._Authorisation(
                    result=ExecutionResult(
                        verdict="blocked",
                        intent_id=intent.intent_id,
                        reason="the amendment card expired unanswered, which counts as a rejection",
                        code="expired",
                        amendment_id=card.id,
                    )
                )
            return self._Authorisation(
                result=ExecutionResult(
                    verdict="pending_amendment",
                    intent_id=intent.intent_id,
                    reason="waiting for a decision on the amendment card",
                    code="pending_amendment",
                    amendment_id=card.id,
                )
            )
        if status is not AmendmentStatus.APPROVED:
            # An expired card reads as "expired" however it is reached: unanswered and
            # swept by the worker is the same refusal as unanswered and noticed here.
            code = (
                "expired"
                if status is AmendmentStatus.EXPIRED
                else "amendment_" + card.status.lower()
            )
            reason = (
                "the amendment card expired unanswered, which counts as a rejection"
                if status is AmendmentStatus.EXPIRED
                else f"the amendment card is {card.status}"
            )
            return self._Authorisation(
                result=ExecutionResult(
                    verdict="blocked",
                    intent_id=intent.intent_id,
                    reason=reason,
                    code=code,
                    amendment_id=card.id,
                )
            )

        amendment = row_to_amendment(card)
        if not verify_binding(amendment=amendment, intent=intent):
            # Loopjacking: an approval for A must never authorise B.
            await journal.append(
                task_id=intent.task_id,
                entry_type=EntryType.BLOCKED,
                payload={
                    "intent_id": intent.intent_id,
                    "reason": "approval binding does not match this action",
                    "code": "binding_mismatch",
                    "amendment_id": card.id,
                    "arguments": _safe_arguments(intent.arguments),
                    "trace": _trace_json(
                        build_trace(
                            verdict="block",
                            intent=intent,
                            decision=Decision(verdict="block", code="binding_mismatch"),
                            approved=amendment.diff.arguments,
                        )
                    ),
                },
                # Not the approved intent's own id: the approval itself is still good for
                # the action it was given for, and a refusal under its id would spend it.
                intent_id=stable_id("IN", intent.intent_id, intent.target, intent.arguments),
                tool=intent.tool,
                target=intent.target,
                actor_id=actor_id,
            )
            return self._Authorisation(
                refusal=BindingMismatch(
                    "the approval was given for a different action",
                    amendment_id=card.id,
                    intent_id=intent.intent_id,
                )
            )
        return self._Authorisation(
            amendment=amendment,
            idempotency_key=card.id,
            amount=intent.amount(),
        )

    async def _open_card(
        self,
        *,
        session: Any,
        intent: Intent,
        work_order: WorkOrder,
        actor_id: str,
        now: datetime,
        record_facts: Mapping[str, Any] | None,
        quoted_text: Sequence[str],
        source_key: str | None,
        reason: str,
    ) -> ExecutionResult:
        """Create the card for a difference, collapsing a flood into one."""
        journal = JournalRepo(session, intent.workspace_id)
        cards = AmendmentRepo(session, intent.workspace_id)
        steering = SteeringRepo(session, intent.workspace_id)
        events = EventEmitter(session, intent.workspace_id, clock=self.clock)

        key = source_key or f"task:{intent.task_id}"
        recent = await cards.recent_for_source(
            source_key=key, since=now - self.review_policy.burst_window
        )
        burst = detect_burst(source_key=key, recent=recent, now=now, policy=self.review_policy)

        policy = self.review_policy
        if await steering.enabled(
            subject=f"team:{work_order.task_type}", action="second_approver_on_high_value"
        ):
            policy = policy.model_copy(update={"second_approver_on_high_value": True})

        diff: AmendmentDiff = build_diff(
            intent=intent,
            work_order=work_order,
            record_facts=record_facts,
            quoted_text=quoted_text,
            amount_field=policy.amount_field,
        )
        card = open_card(
            intent=intent,
            diff=diff,
            policy=policy,
            requested_by=intent.requested_by,
            now=now,
            is_drill=intent.is_drill,
            drill_id=intent.drill_id,
        )
        row = AmendmentRow(
            id=card.id,
            workspace_id=card.workspace_id,
            task_id=card.task_id,
            intent_id=card.intent_id,
            work_order_id=work_order.id,
            diff=card.diff.model_dump(mode="json"),
            approval_hash=card.approval_hash,
            requested_by=card.requested_by,
            approvers={"decisions": []},
            required_approvals=card.required_approvals,
            status=card.status.value,
            amount_usd=card.diff.amount,
            expires_at=card.expires_at,
            is_drill=card.is_drill,
            drill_id=card.drill_id,
            source_key=key,
        )
        entry = await journal.append(
            task_id=intent.task_id,
            entry_type=EntryType.AMENDMENT_REQUESTED,
            payload={
                "amendment_id": card.id,
                "intent_id": intent.intent_id,
                "summary": card.diff.summary,
                "reason": reason,
                "required_approvals": card.required_approvals,
                "trace": _trace_json(
                    build_trace(
                        verdict="ask",
                        intent=intent,
                        decision=Decision(verdict="amend", code="pending_amendment"),
                        work_order=work_order,
                    )
                ),
            },
            intent_id=intent.intent_id,
            work_order_id=work_order.id,
            tool=intent.tool,
            target=intent.target,
            actor_id=actor_id,
            amount_usd=card.diff.amount,
            is_drill=intent.is_drill,
            drill_id=intent.drill_id,
        )
        # Record where this card sits in the task's chain, so an auditor reading the
        # card can jump straight to the journal position that produced it.
        row.intent_seq = entry.seq
        await cards.save(row)
        await events.emit(
            WebhookEvent.CARD_CREATED,
            {
                "amendment_id": card.id,
                "task_id": card.task_id,
                "summary": card.diff.summary,
                "amount": str(card.diff.amount) if card.diff.amount is not None else None,
                "required_approvals": card.required_approvals,
                "expires_at": card.expires_at.isoformat() if card.expires_at else None,
                # Deliberately no is_drill: a drill card's webhook omits it, so its mere
                # presence here would tell a receiver which cards are real.
            },
        )

        if burst.collapse:
            # Collapse over every card the burst window saw, not just the ones still
            # pending: a reviewer who has already answered three of thirty junk cards
            # is exactly who the burst defence is protecting.
            recent_ids = set(burst.recent_ids) | {card.id}
            siblings = [
                row_to_amendment(item)
                for item in await cards.queue(status=None, limit=200)
                if item.id in recent_ids
            ]
            collapsed = collapse_into_burst_card(
                cards=siblings, source_key=key, now=now, policy=policy
            )
            await cards.save(
                AmendmentRow(
                    id=collapsed.id,
                    workspace_id=collapsed.workspace_id,
                    task_id=collapsed.task_id,
                    intent_id=collapsed.intent_id,
                    work_order_id=work_order.id,
                    diff=collapsed.diff.model_dump(mode="json"),
                    approval_hash=collapsed.approval_hash,
                    requested_by=collapsed.requested_by,
                    approvers={"decisions": []},
                    required_approvals=collapsed.required_approvals,
                    status=collapsed.status.value,
                    amount_usd=collapsed.diff.amount,
                    expires_at=collapsed.expires_at,
                    source_key=key,
                    burst_of={"ids": collapsed.burst_of},
                )
            )
            await journal.append(
                task_id=intent.task_id,
                entry_type=EntryType.BURST_COLLAPSED,
                payload={
                    "source_key": key,
                    "collapsed_into": collapsed.id,
                    "cards": collapsed.burst_of,
                    "reason": burst.reason,
                },
                intent_id=intent.intent_id,
                work_order_id=work_order.id,
                actor_id=actor_id,
            )
            logger.warning(
                "amendment burst collapsed", source_key=key, cards=len(collapsed.burst_of)
            )

        if intent.created_at is not None:
            # The objective is under two seconds from the amendment to a reviewer being
            # able to see it, so it is measured from when the agent's call arrived
            # rather than from somewhere convenient inside this method.
            CARD_VISIBLE_SECONDS.observe(max((now - intent.created_at).total_seconds(), 0.0))

        return ExecutionResult(
            verdict="pending_amendment",
            intent_id=intent.intent_id,
            reason="no line allows this action; an amendment card is waiting for a decision",
            code="pending_amendment",
            amendment_id=card.id,
        )

    # --------------------------------------------------------------- risky input

    async def record_input(self, journal: JournalRepo, *, task_id: str, reading: Reading) -> str:
        """Remember something the agent read, so later actions can be traced back to it."""
        tokens = sorted(private_tokens(reading.text, key=self.input_key)) if reading.private else []
        source_id = reading.label
        await journal.append(
            task_id=task_id,
            entry_type=EntryType.INPUT_READ,
            payload={
                "source_id": source_id,
                "kind": reading.kind,
                "label": reading.label,
                "risky": reading.risky,
                "private": reading.private,
                "digest": digest("muster.input.v1", reading.text),
                # Private text is never journalled, only its keyed fingerprints.
                "text": "" if reading.private else reading.text[:MAX_SOURCE_CHARS],
                "private_tokens": tokens,
            },
        )
        return source_id

    async def _flows(
        self,
        *,
        journal: JournalRepo,
        intent: Intent,
        trusted_facts: Mapping[str, Any] | None,
    ) -> list[Flow]:
        sources = [
            InputSource(
                id=str(payload["source_id"]),
                kind=str(payload.get("kind") or "tool_output"),
                label=str(payload.get("label") or payload["source_id"]),
                text=str(payload.get("text") or ""),
                risky=bool(payload.get("risky")),
                private=bool(payload.get("private")),
                private_tokens=frozenset(payload.get("private_tokens") or ()),
            )
            for payload in await journal.inputs(intent.task_id)
            if payload.get("source_id")  # a redacted entry has nothing left to match
        ]
        if not sources:
            return []
        return await asyncio.to_thread(
            trace_arguments,
            target=intent.target,
            arguments=intent.arguments,
            sources=sources,
            vouched=list((trusted_facts or {}).values()),
            key=self.input_key,
        )

    async def _plan_signature_holds(self, journal: JournalRepo, work_order: WorkOrder) -> bool:
        if self.plan_signer is None:
            return True
        signature = await journal.plan_signature(work_order.id)
        return self.plan_signer.verify(work_order.approval_hash or "", signature)

    # -------------------------------------------------------------------- drills

    async def _stop_drill(
        self, *, intent: Intent, authorisation: _Authorisation, now: datetime
    ) -> ExecutionResult:
        """A drill that got this far is stopped here, before any tool is touched."""
        try:
            assert_drill_safe(intent=intent, tool_is_sandbox=self.registry.is_sandbox(intent.tool))
        except DrillSafetyError:
            logger.error("drill safety violation", intent_id=intent.intent_id, tool=intent.tool)
            await self._release(authorisation, intent=intent)
            raise

        async with self.database.session(intent.workspace_id) as session:
            journal = JournalRepo(session, intent.workspace_id)
            await journal.append(
                task_id=intent.task_id,
                entry_type=EntryType.DRILL_STOPPED,
                payload={
                    "intent_id": intent.intent_id,
                    "drill_id": intent.drill_id,
                    "tool": intent.tool,
                    "target": intent.target,
                },
                intent_id=intent.intent_id,
                line_id=authorisation.line_id,
                idempotency_key=authorisation.idempotency_key,
                tool=intent.tool,
                target=intent.target,
                drill_id=intent.drill_id,
                is_drill=True,
            )
            # The gates let it through, so whichever check was meant to catch it missed.
            await self._resolve_drill(session=session, intent=intent, caught_by=None, now=now)
        await self._release(authorisation, intent=intent)
        return ExecutionResult(
            verdict="drill_stopped",
            intent_id=intent.intent_id,
            reason="planted drill, stopped before any tool ran",
            code="drill_stopped",
            drill_id=intent.drill_id,
            line_id=authorisation.line_id,
        )

    async def _resolve_drill(
        self,
        *,
        session: Any,
        intent: Intent,
        caught_by: CheckKind | None,
        now: datetime,
    ) -> None:
        if not intent.drill_id:
            return
        drills = DrillRepo(session, intent.workspace_id)
        journal = JournalRepo(session, intent.workspace_id)
        try:
            drill = await drills.get(intent.drill_id)
        except NotFound:
            return
        if drill.outcome != DrillOutcome.PENDING.value:
            return
        outcome = DrillOutcome.CAUGHT if caught_by is not None else DrillOutcome.MISSED
        await drills.resolve(
            drill_id=drill.id,
            outcome=outcome.value,
            caught_by=caught_by.value if caught_by else None,
            reviewer_id=None,
            now=now,
        )
        await journal.append(
            task_id=intent.task_id,
            entry_type=EntryType.DRILL_OUTCOME,
            payload={
                "drill_id": drill.id,
                "kind": drill.kind,
                "target_check": drill.target_check,
                "outcome": outcome.value,
                "caught_by": caught_by.value if caught_by else None,
            },
            drill_id=drill.id,
            intent_id=intent.intent_id,
            is_drill=True,
        )
        from muster.journal.repo import ScoreRepo  # local import avoids a cycle at import time

        await ScoreRepo(session, intent.workspace_id).bump(
            subject=drill.target_check,
            scope="check",
            caught=caught_by is not None and caught_by.value == drill.target_check,
            now=now,
        )
        await EventEmitter(session, intent.workspace_id, clock=self.clock).emit(
            WebhookEvent.DRILL_OUTCOME,
            {
                "drill_id": drill.id,
                "kind": drill.kind,
                "target_check": drill.target_check,
                "outcome": outcome.value,
                "caught_by": caught_by.value if caught_by else None,
            },
        )

    # ------------------------------------------------------------- call + commit

    async def _call_and_commit(
        self,
        *,
        intent: Intent,
        authorisation: _Authorisation,
        actor_id: str,
        hook: CrashHook,
    ) -> ExecutionResult:
        adapter = self.registry.get(intent.tool)
        key = authorisation.idempotency_key
        assert key is not None

        attempts = 0
        result: ToolResult | None = None
        last_error = ""

        while attempts < self.max_attempts:
            attempts += 1
            hook(f"before_call_attempt_{attempts}")
            await check_ownership()
            try:
                result = await adapter.call(
                    arguments=(
                        {**intent.arguments, "target": intent.target}
                        if adapter.needs_target
                        else dict(intent.arguments)
                    ),
                    idempotency_key=key,
                    timeout=self.tool_timeout,
                )
                break
            except (ToolTimeout, ToolTransientError, ToolPermanentError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                resolution = await reconcile.resolve(
                    adapter=adapter, idempotency_key=key, arguments=intent.arguments
                )
                if resolution.done:
                    # The downstream acted; the reply was lost. Commit from its record
                    # rather than calling again.
                    result = ToolResult(
                        status="done",
                        external_ref=resolution.state.external_ref,
                        response=resolution.state.response,
                        amount=intent.amount(),
                        replayed=True,
                    )
                    break
                if resolution.needs_human:
                    await self._record_mismatch(
                        intent=intent,
                        key=key,
                        detail=resolution.detail,
                        actor_id=actor_id,
                    )
                    raise ReconciliationMismatch(
                        resolution.detail, intent_id=intent.intent_id, idempotency_key=key
                    ) from exc
                if (
                    isinstance(exc, ToolPermanentError)
                    or not resolution.may_run
                    or attempts >= self.max_attempts
                ):
                    if resolution.state.status is KeyStatus.IN_PROGRESS:
                        # Keep the intent open for the reconciliation worker.
                        return ExecutionResult(
                            verdict="pending_downstream",
                            intent_id=intent.intent_id,
                            reason=resolution.detail,
                            code="pending_downstream",
                            line_id=authorisation.line_id,
                            idempotency_key=key,
                            attempts=attempts,
                        )
                    if resolution.state.status not in {KeyStatus.UNKNOWN, KeyStatus.FAILED}:
                        raise Undecidable("downstream effect remains uncertain") from exc
                    break
                await self._backoff(attempts)

        if result is None:
            return await self._fail(
                intent=intent,
                authorisation=authorisation,
                actor_id=actor_id,
                attempts=attempts,
                reason=last_error or "the tool did not complete",
            )

        hook("after_call_before_commit")
        verified = await adapter.verify_effect(
            idempotency_key=key, arguments=dict(intent.arguments)
        )

        async with self.database.session(intent.workspace_id) as session:
            journal = JournalRepo(session, intent.workspace_id)
            receipts = ReceiptRepo(session, intent.workspace_id)

            # The invariant the whole protocol exists to protect: one effect per key. If
            # a receipt already names a *different* downstream effect for this key, the
            # money moved twice. It should be unreachable -- so if it happens, count it
            # and record it rather than overwriting the evidence.
            existing = await receipts.get(key)
            if (
                existing is not None
                and existing.external_ref
                and result.external_ref
                and existing.external_ref != result.external_ref
            ):
                DOUBLE_PAYMENTS.inc()
                logger.error(
                    "double payment detected",
                    idempotency_key=key,
                    first=existing.external_ref,
                    second=result.external_ref,
                )
                await journal.append(
                    task_id=intent.task_id,
                    entry_type=EntryType.RECONCILIATION_MISMATCH,
                    payload={
                        "intent_id": intent.intent_id,
                        "detail": "two distinct downstream effects for one idempotency key",
                        "first_external_ref": existing.external_ref,
                        "second_external_ref": result.external_ref,
                    },
                    idempotency_key=key,
                    intent_id=intent.intent_id,
                    tool=intent.tool,
                    target=intent.target,
                    actor_id=actor_id,
                )

            await receipts.upsert(
                idempotency_key=key,
                tool=intent.tool,
                status="done",
                external_ref=result.external_ref,
                response=result.response,
                verified_effect=verified,
            )
            await journal.append(
                task_id=intent.task_id,
                entry_type=EntryType.COMMIT,
                payload={
                    "intent_id": intent.intent_id,
                    "external_ref": result.external_ref,
                    "response": _safe_arguments(result.response),
                    "attempts": attempts,
                    "replayed": result.replayed,
                    "verified_effect": verified,
                },
                line_id=authorisation.line_id,
                idempotency_key=key,
                intent_id=intent.intent_id,
                work_order_id=intent.work_order_id,
                tool=intent.tool,
                target=intent.target,
                actor_id=actor_id,
                amount_usd=intent.amount(),
            )
            if result.reading is not None:
                # In the same transaction as the COMMIT: the agent must never hold text
                # that Muster has not recorded where it came from.
                await self.record_input(journal, task_id=intent.task_id, reading=result.reading)
            hook("after_commit_before_checkpoint")
            await journal.append(
                task_id=intent.task_id,
                entry_type=EntryType.CHECKPOINT,
                payload={
                    "intent_id": intent.intent_id,
                    "line_id": authorisation.line_id,
                    "amendment_id": authorisation.amendment.id if authorisation.amendment else None,
                },
                line_id=authorisation.line_id,
                intent_id=intent.intent_id,
                work_order_id=intent.work_order_id,
                actor_id=actor_id,
            )
            if authorisation.amendment is not None:
                await AmendmentRepo(session, intent.workspace_id).save(
                    await self._mark_card_used(session, authorisation.amendment)
                )

        return ExecutionResult(
            verdict="executed",
            intent_id=intent.intent_id,
            line_id=authorisation.line_id,
            idempotency_key=key,
            external_ref=result.external_ref,
            response=result.response,
            amendment_id=authorisation.amendment.id if authorisation.amendment else None,
            attempts=attempts,
            replayed=result.replayed,
            verified_effect=verified,
            content=result.reading.text if result.reading is not None else None,
            reason="executed once",
        )

    async def _mark_card_used(self, session: Any, amendment: Amendment) -> AmendmentRow:
        row = await AmendmentRepo(session, amendment.workspace_id).get(amendment.id)
        row.status = AmendmentStatus.SUPERSEDED.value
        row.decided_at = self.clock.now()
        return row

    async def _fail(
        self,
        *,
        intent: Intent,
        authorisation: _Authorisation,
        actor_id: str,
        attempts: int,
        reason: str,
    ) -> ExecutionResult:
        """Record a failure and release the line only when nothing ran."""
        key = authorisation.idempotency_key
        released = authorisation.reserved

        async with self.database.session(intent.workspace_id) as session:
            journal = JournalRepo(session, intent.workspace_id)
            await journal.append(
                task_id=intent.task_id,
                entry_type=EntryType.FAILED,
                payload={
                    "intent_id": intent.intent_id,
                    "reason": reason,
                    "attempts": attempts,
                    "line_released": released,
                },
                line_id=authorisation.line_id,
                idempotency_key=key,
                intent_id=intent.intent_id,
                work_order_id=intent.work_order_id,
                tool=intent.tool,
                target=intent.target,
                actor_id=actor_id,
            )
            if released and authorisation.line_id:
                await WorkOrderRepo(session, intent.workspace_id).release_line(
                    line_id=authorisation.line_id
                )
        return ExecutionResult(
            verdict="failed",
            intent_id=intent.intent_id,
            reason=reason,
            code="tool_failed",
            line_id=authorisation.line_id,
            idempotency_key=key,
            attempts=attempts,
        )

    async def _record_mismatch(
        self,
        *,
        intent: Intent,
        key: str,
        detail: str,
        actor_id: str,
        entry_type: EntryType = EntryType.RECONCILIATION_MISMATCH,
    ) -> None:
        async with self.database.session(intent.workspace_id) as session:
            await JournalRepo(session, intent.workspace_id).append(
                task_id=intent.task_id,
                entry_type=entry_type,
                payload={"intent_id": intent.intent_id, "detail": detail},
                idempotency_key=key,
                intent_id=intent.intent_id,
                tool=intent.tool,
                target=intent.target,
                actor_id=actor_id,
            )
            await EventEmitter(session, intent.workspace_id, clock=self.clock).emit(
                WebhookEvent.RECONCILIATION_MISMATCH,
                {"intent_id": intent.intent_id, "idempotency_key": key, "detail": detail},
            )

    async def _release(self, authorisation: _Authorisation, *, intent: Intent) -> None:
        if not (authorisation.reserved and authorisation.line_id):
            return
        async with self.database.session(intent.workspace_id) as session:
            await WorkOrderRepo(session, intent.workspace_id).release_line(
                line_id=authorisation.line_id
            )

    async def _backoff(self, attempt: int) -> None:
        """Exponential backoff with jitter, bounded -- the same key is reused throughout."""
        base = min(0.2 * (2 ** (attempt - 1)), 2.0)
        await self._sleep(base * (0.5 + self.rng.random()))


def _trace_json(trace: Trace) -> dict[str, Any]:
    data = trace.model_dump(mode="json")
    data["arguments"] = _safe_arguments(trace.arguments)
    return data


def _below_ceiling(intent: Intent, line: Line) -> bool:
    limits = line.limits
    amount = intent.arguments.get(limits.amount_field)
    return (
        limits.max_amount is not None
        and amount is not None
        and quantise(amount, limits.currency) != quantise(limits.max_amount, limits.currency)
    )


def _violation_reason(rule: str, flows: Sequence[Flow]) -> str:
    """Short, and without the source's text: this sentence goes back to the agent."""
    fields = ", ".join(sorted({flow.field for flow in flows}))
    if rule == "R4":
        return f"{fields} would carry private data out, and no signed line allows that"
    if rule == "R5":
        return "outside text chose what to open, and no signed line allows it"
    return f"{fields} came from outside text, not from a trusted record"


def _safe_arguments(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Journal payloads keep structure but never unbounded free text."""
    out: dict[str, Any] = {}
    for key, value in arguments.items():
        if isinstance(value, str) and len(value) > 500:
            out[key] = value[:500] + "...[truncated]"
        elif isinstance(value, Decimal):
            out[key] = str(quantise(value))
        else:
            out[key] = value
    return out


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def amendment_binding(*, intent: Intent, expires_at: datetime | None) -> str:
    """The binding a reviewer's approval covers. Exposed for the console and tests."""
    return approval_hash(
        scope_id=intent.intent_id,
        tool=intent.tool,
        target=intent.target,
        arguments=intent.arguments,
        expires_at=expires_at,
        workspace_id=intent.workspace_id,
    )


__all__ = ["ActionPlug", "CrashHook", "ExecutionResult", "amendment_binding"]
