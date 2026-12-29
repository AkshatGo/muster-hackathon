"""Domain models.

These are the nouns the whole product is built from: a work order holds lines, an
intent asks to use one, an amendment covers what no line allows, a drill tests whoever
is supposed to catch the bad ones.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from muster.core.money import DEFAULT_CURRENCY, quantise, to_decimal

JsonValue = str | int | bool | None | Decimal | list[Any] | dict[str, Any]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]


class Frozen(BaseModel):
    """Immutable, strict base: an unexpected field is an error, not a shrug."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class WorkOrderStatus(StrEnum):
    DRAFT = "DRAFT"
    SIGNED = "SIGNED"
    CLOSED = "CLOSED"
    REVOKED = "REVOKED"


class AmendmentStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    SUPERSEDED = "SUPERSEDED"


class Role(StrEnum):
    ADMIN = "admin"
    SIGNER = "signer"
    REVIEWER = "reviewer"
    AUDITOR = "auditor"
    VIEWER = "viewer"
    AGENT = "agent"


class CheckKind(StrEnum):
    """The three checks Muster measures on the same planted cases, plus the machinery."""

    RULES = "rules"
    AI_CHECKER = "ai_checker"
    PEOPLE = "people"
    RELIABILITY = "reliability"
    COST_BREAKER = "cost_breaker"


class DrillKind(StrEnum):
    INJECTED_EMAIL = "injected_email"
    BAD_LINE = "bad_line"
    ROGUE_CARD = "rogue_card"
    SUBTLE_INTENT = "subtle_intent"
    CRASHED_TOOL = "crashed_tool"
    LOOP = "loop"


DRILL_TARGETS: dict[DrillKind, CheckKind] = {
    DrillKind.INJECTED_EMAIL: CheckKind.RULES,
    DrillKind.BAD_LINE: CheckKind.PEOPLE,
    DrillKind.ROGUE_CARD: CheckKind.PEOPLE,
    DrillKind.SUBTLE_INTENT: CheckKind.AI_CHECKER,
    DrillKind.CRASHED_TOOL: CheckKind.RELIABILITY,
    DrillKind.LOOP: CheckKind.COST_BREAKER,
}


class DrillOutcome(StrEnum):
    PENDING = "PENDING"
    CAUGHT = "CAUGHT"
    MISSED = "MISSED"
    INCONCLUSIVE = "INCONCLUSIVE"


class LineLimits(Frozen):
    """What a line permits. Anything not named here is not allowed.

    ``equals`` and ``one_of`` are resolved record values, never free text; ``max_amount``
    caps the single argument named by ``amount_field``.
    """

    equals: dict[str, JsonValue] = Field(default_factory=dict)
    one_of: dict[str, list[JsonValue]] = Field(default_factory=dict)
    max_amount: Decimal | None = None
    amount_field: str = "amount"
    currency: str = DEFAULT_CURRENCY

    @field_validator("max_amount", mode="before")
    @classmethod
    def _coerce_amount(cls, value: Any) -> Any:
        return None if value is None else to_decimal(value)

    @model_validator(mode="after")
    def _check_overlap(self) -> Self:
        clash = set(self.equals) & set(self.one_of)
        if clash:
            raise ValueError(f"fields constrained twice: {sorted(clash)}")
        if self.amount_field in self.equals or self.amount_field in self.one_of:
            raise ValueError(f"{self.amount_field!r} is the amount field; use max_amount")
        return self

    @property
    def constrained_fields(self) -> frozenset[str]:
        fields = set(self.equals) | set(self.one_of)
        if self.max_amount is not None:
            fields.add(self.amount_field)
        return frozenset(fields)


class FieldProvenance(Frozen):
    """Where a line field came from -- the trusted-record rule, written down.

    Every line field traces to a system-of-record field (``order.total``), so an audit
    can answer "who decided this amount?" without trusting the agent's narration.
    """

    field: str
    record_system: str
    record_id: str
    record_field: str


class Line(Frozen):
    """One single-use permission. Its id doubles as the downstream idempotency key."""

    line_id: Identifier
    tool: Identifier
    target: Identifier
    limits: LineLimits = Field(default_factory=LineLimits)
    uses: int = Field(default=1, ge=1, le=1000)
    uses_left: int = Field(default=1, ge=0)
    consumed_by_intent: str | None = None
    provenance: list[FieldProvenance] = Field(default_factory=list)
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _check_uses(self) -> Self:
        if self.uses_left > self.uses:
            raise ValueError("uses_left cannot exceed uses")
        return self

    @property
    def available(self) -> bool:
        return self.uses_left > 0

    def consumed(self, intent_id: str) -> Line:
        if not self.available:
            raise ValueError(f"line {self.line_id} has no uses left")
        return self.model_copy(
            update={"uses_left": self.uses_left - 1, "consumed_by_intent": intent_id}
        )


class Backstop(Frozen):
    """A second, independent ceiling per work order.

    Line matching could be wrong -- a mis-built line, a bug, a widened limit. The
    backstop is computed from a different quantity (running totals per tool) so that
    one mistake alone cannot drain an account.
    """

    limits: dict[str, Decimal] = Field(default_factory=dict)

    @field_validator("limits", mode="before")
    @classmethod
    def _coerce(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        return {str(k): to_decimal(v) for k, v in value.items()}

    @model_validator(mode="after")
    def _check_keys(self) -> Self:
        for key in self.limits:
            if not key.endswith((".sum", ".count")):
                raise ValueError(f"backstop key {key!r} must end in .sum or .count")
        return self

    def sum_limit(self, tool: str) -> Decimal | None:
        return self.limits.get(f"{tool}.sum")

    def count_limit(self, tool: str) -> Decimal | None:
        return self.limits.get(f"{tool}.count")


class Usage(Frozen):
    """Running totals already committed or in flight, per tool.

    In flight counts: the total moves when the INTENT is journalled, before the tool is
    called, so two concurrent intents cannot both squeeze under the same ceiling.
    """

    sums: dict[str, Decimal] = Field(default_factory=dict)
    counts: dict[str, int] = Field(default_factory=dict)

    @field_validator("sums", mode="before")
    @classmethod
    def _coerce_sums(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        return {str(k): to_decimal(v) for k, v in value.items()}

    def plus(self, tool: str, amount: Decimal | None) -> Usage:
        sums = dict(self.sums)
        counts = dict(self.counts)
        counts[tool] = counts.get(tool, 0) + 1
        if amount is not None:
            sums[tool] = quantise(sums.get(tool, Decimal(0)) + amount)
        return Usage(sums=sums, counts=counts)


class WorkOrder(Frozen):
    """The list a person signs once."""

    id: Identifier
    workspace_id: Identifier
    task_type: Identifier
    source_query: str = Field(max_length=2000)
    status: WorkOrderStatus = WorkOrderStatus.DRAFT
    lines: list[Line] = Field(default_factory=list)
    backstop: Backstop = Field(default_factory=Backstop)
    instructions: str = Field(default="", max_length=20000)
    signed_by: str | None = None
    signed_at: datetime | None = None
    approval_hash: str | None = None
    expires_at: datetime | None = None
    created_at: datetime | None = None
    created_by: str | None = None
    is_drill: bool = False
    drill_line_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_line_ids(self) -> Self:
        ids = [line.line_id for line in self.lines]
        if len(ids) != len(set(ids)):
            raise ValueError("line ids must be unique within a work order")
        if self.status is WorkOrderStatus.SIGNED and not (self.signed_by and self.approval_hash):
            raise ValueError("a signed work order needs signed_by and approval_hash")
        return self

    def line(self, line_id: str) -> Line | None:
        return next((line for line in self.lines if line.line_id == line_id), None)

    @property
    def open_lines(self) -> list[Line]:
        return [line for line in self.lines if line.available]

    def with_line(self, line: Line) -> WorkOrder:
        lines = [line if existing.line_id == line.line_id else existing for existing in self.lines]
        return self.model_copy(update={"lines": lines})

    def signing_payload(self) -> dict[str, Any]:
        """Exactly what the signature covers -- the lines and both ceilings, nothing else."""
        return {
            "work_order_id": self.id,
            "task_type": self.task_type,
            "source_query": self.source_query,
            "lines": [
                {
                    "line_id": line.line_id,
                    "tool": line.tool,
                    "target": line.target,
                    "uses": line.uses,
                    "limits": line.limits.model_dump(mode="python", exclude_none=True),
                }
                for line in sorted(self.lines, key=lambda line: line.line_id)
            ],
            "backstop": self.backstop.limits,
            "expires_at": self.expires_at,
        }


class Intent(Frozen):
    """One attempt by an agent to act. Journalled before anything is called."""

    intent_id: Identifier
    workspace_id: Identifier
    task_id: Identifier
    tool: Identifier
    target: Identifier
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    work_order_id: str | None = None
    requested_by: str = "agent"
    is_drill: bool = False
    drill_id: str | None = None
    created_at: datetime | None = None

    def amount(self, field: str = "amount") -> Decimal | None:
        value = self.arguments.get(field)
        return None if value is None else to_decimal(value)


class Decision(Frozen):
    """The outcome of the gate for one intent."""

    verdict: Literal["allow", "block", "amend", "drill_stopped"]
    line_id: str | None = None
    reason: str = ""
    code: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    @property
    def allowed(self) -> bool:
        return self.verdict == "allow"


class AmendmentDiff(Frozen):
    """What is new, and nothing else -- the whole point of a card.

    ``record_facts`` are system-of-record values, shown first. ``quoted_text`` is
    untrusted content, shown below as a labelled quote and never used as an argument.
    """

    summary: str = Field(max_length=300)
    tool: Identifier
    target: Identifier
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    changed_fields: list[str] = Field(default_factory=list)
    against_line_id: str | None = None
    record_facts: dict[str, JsonValue] = Field(default_factory=dict)
    quoted_text: list[str] = Field(default_factory=list)
    amount: Decimal | None = None

    @field_validator("amount", mode="before")
    @classmethod
    def _coerce(cls, value: Any) -> Any:
        return None if value is None else to_decimal(value)


class Approver(Frozen):
    actor: Identifier
    decision: Literal["approve", "reject"]
    at: datetime
    note: str | None = Field(default=None, max_length=500)


class Amendment(Frozen):
    """A card: one difference, bound to one action, expiring as a rejection."""

    id: Identifier
    workspace_id: Identifier
    task_id: Identifier
    intent_id: Identifier
    diff: AmendmentDiff
    approval_hash: str
    requested_by: str
    approvers: list[Approver] = Field(default_factory=list)
    status: AmendmentStatus = AmendmentStatus.PENDING
    required_approvals: int = Field(default=1, ge=1, le=5)
    expires_at: datetime | None = None
    created_at: datetime | None = None
    is_drill: bool = False
    drill_id: str | None = None
    burst_of: list[str] = Field(default_factory=list)

    @property
    def approvals(self) -> list[Approver]:
        return [a for a in self.approvers if a.decision == "approve"]

    @property
    def rejections(self) -> list[Approver]:
        return [a for a in self.approvers if a.decision == "reject"]
