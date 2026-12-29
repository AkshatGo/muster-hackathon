"""The trusted-record rule.

"Build the list from trusted records" is only as strong as the records. If customer
emails feed the returns queue, an attacker controls the trusted source one step
earlier. So a record produces lines only when a *trusted process* set its key fields,
and every line field is copied from a named system-of-record field -- never from free
text, and never from the agent.

A :class:`RecordSource` is the configuration of that rule for one system: which records
are eligible, and which record field fills which line field.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from muster.core.canonical import stable_id
from muster.core.models import (
    Backstop,
    FieldProvenance,
    Frozen,
    Line,
    LineLimits,
    WorkOrder,
    WorkOrderStatus,
)
from muster.core.money import DEFAULT_CURRENCY, quantise

FREE_TEXT_MARKER = "free_text"


def _as_datetime(value: Any) -> datetime | None:
    """A record's timestamp, whether it arrived as a datetime or as ISO 8601 text.

    Records reach Muster as JSON far more often than as Python objects -- from a webhook,
    a queue, a seeded demo row -- and JSON has no datetime. Requiring every connector to
    revive its own timestamps would mean each one gets the timezone handling slightly
    wrong, so the rule accepts either and still refuses anything it cannot place on a
    timeline. A naive value is reported separately, because "I do not know the timezone"
    is a different problem from "this is not a timestamp".
    """
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


class EligibilityRule(Frozen):
    """When a record may produce lines at all.

    ``requires`` are exact field values a trusted process must have set (a warehouse
    scan writing ``status=RECEIVED_AT_WAREHOUSE``). ``set_by`` names the process that is
    allowed to have set them, and is checked against the record's own provenance field,
    so a record whose status was written by the inbox handler is ineligible even when
    the value looks right.
    """

    requires: dict[str, Any] = Field(default_factory=dict)
    set_by: list[str] = Field(default_factory=list)
    provenance_field: str = "status_set_by"
    max_age: timedelta | None = None
    age_field: str = "updated_at"

    def ineligibility_reason(self, record: Mapping[str, Any], *, now: datetime) -> str | None:
        for field, expected in self.requires.items():
            actual = record.get(field)
            if actual != expected:
                return f"{field}={actual!r} is not {expected!r}"
        if self.set_by:
            setter = record.get(self.provenance_field)
            if setter not in self.set_by:
                return f"{self.provenance_field}={setter!r} is not a trusted process"
        if self.max_age is not None:
            raw = record.get(self.age_field)
            stamp = _as_datetime(raw)
            if stamp is None:
                return f"{self.age_field} is missing or not a timestamp"
            if stamp.tzinfo is None:
                return f"{self.age_field} must be timezone-aware"
            if now - stamp > self.max_age:
                return f"{self.age_field} is older than {self.max_age}"
        return None


class FieldMapping(Frozen):
    """One line field, filled from one record field.

    ``kind`` says how it constrains the action: an exact value, a ceiling, or a choice
    among record values. There is deliberately no mapping kind that accepts free text.
    """

    line_field: str
    record_field: str
    kind: Literal["equals", "max_amount", "one_of"] = "equals"
    quantise_currency: str | None = None

    @model_validator(mode="after")
    def _never_free_text(self) -> FieldMapping:
        # Connectors file anything a person or customer typed (descriptions, notes,
        # metadata) under ``free_text``. A line field filled from there would let that
        # text become an argument, which is exactly what the record rule forbids.
        if self.record_field.split(".", 1)[0] == FREE_TEXT_MARKER:
            raise ValueError(
                f"{self.record_field!r} is free text and cannot fill line field {self.line_field!r}"
            )
        return self


class LineTemplate(Frozen):
    """How one eligible record becomes one line."""

    tool: str
    target_field: str
    target_prefix: str = ""
    fields: list[FieldMapping] = Field(default_factory=list)
    uses: int = Field(default=1, ge=1, le=100)
    amount_field: str = "amount"
    currency: str = DEFAULT_CURRENCY
    note_template: str | None = None


class RecordSource(BaseModel):
    """A trusted source of truth and the rule that makes its records usable."""

    model_config = ConfigDict(extra="forbid")

    id: str
    system: str
    task_type: str
    query: str = ""
    eligibility: EligibilityRule = Field(default_factory=EligibilityRule)
    templates: list[LineTemplate] = Field(default_factory=list)
    id_field: str = "id"
    backstop: dict[str, Decimal] = Field(default_factory=dict)
    backstop_multiple: Decimal | None = None

    @model_validator(mode="after")
    def _needs_templates(self) -> RecordSource:
        if not self.templates:
            raise ValueError("a record source must define at least one line template")
        return self


class RejectedRecord(Frozen):
    """An ineligible record, kept with its reason so it can be shown, not silently lost."""

    record_id: str
    reason: str


class BuildResult(Frozen):
    work_order: WorkOrder
    rejected: list[RejectedRecord] = Field(default_factory=list)


class RecordRuleError(ValueError):
    """The record source is misconfigured, or a record is missing a mapped field."""


def _resolve(record: Mapping[str, Any], field: str) -> Any:
    """Read ``a.b.c`` out of a nested record, returning ``None`` when absent."""
    cursor: Any = record
    for part in field.split("."):
        if isinstance(cursor, Mapping) and part in cursor:
            cursor = cursor[part]
        else:
            return None
    return cursor


def build_line(
    *,
    source: RecordSource,
    template: LineTemplate,
    record: Mapping[str, Any],
    work_order_id: str,
) -> Line:
    """Turn one eligible record into one line, recording where every field came from."""
    record_id = str(_resolve(record, source.id_field) or "")
    if not record_id:
        raise RecordRuleError(f"record is missing its id field {source.id_field!r}")

    target_value = _resolve(record, template.target_field)
    if target_value in (None, ""):
        raise RecordRuleError(f"record {record_id} has no {template.target_field!r} for the target")
    target = f"{template.target_prefix}{target_value}"

    equals: dict[str, Any] = {}
    one_of: dict[str, list[Any]] = {}
    max_amount: Decimal | None = None
    provenance: list[FieldProvenance] = []

    for mapping in template.fields:
        value = _resolve(record, mapping.record_field)
        if value is None:
            raise RecordRuleError(
                f"record {record_id} has no {mapping.record_field!r} for line field "
                f"{mapping.line_field!r}"
            )
        if mapping.kind == "equals":
            equals[mapping.line_field] = value
        elif mapping.kind == "one_of":
            options = (
                list(value)
                if isinstance(value, Sequence) and not isinstance(value, str)
                else [value]
            )
            one_of[mapping.line_field] = options
        else:
            max_amount = quantise(value, mapping.quantise_currency or template.currency)
        provenance.append(
            FieldProvenance(
                field=mapping.line_field,
                record_system=source.system,
                record_id=record_id,
                record_field=mapping.record_field,
            )
        )

    limits = LineLimits(
        equals=equals,
        one_of=one_of,
        max_amount=max_amount,
        amount_field=template.amount_field,
        currency=template.currency,
    )
    note = None
    if template.note_template:
        note = template.note_template.format(record_id=record_id, target=target)
    return Line(
        line_id=stable_id("L", work_order_id, template.tool, record_id, target),
        tool=template.tool,
        target=target,
        limits=limits,
        uses=template.uses,
        uses_left=template.uses,
        provenance=provenance,
        note=note,
    )


def build_work_order(
    *,
    source: RecordSource,
    records: Sequence[Mapping[str, Any]],
    workspace_id: str,
    now: datetime,
    created_by: str,
    expires_at: datetime | None = None,
    instructions: str = "",
    work_order_id: str | None = None,
) -> BuildResult:
    """Build a draft work order from records only. Ineligible records go to amendments.

    Called *before* the agent reads any customer message, which is what makes the list
    trustworthy: nothing the agent sees can add a line.
    """
    wo_id = work_order_id or stable_id("WO", workspace_id, source.id, now, len(records))
    lines: list[Line] = []
    rejected: list[RejectedRecord] = []

    for record in records:
        record_id = str(_resolve(record, source.id_field) or "<unknown>")
        reason = source.eligibility.ineligibility_reason(record, now=now)
        if reason:
            rejected.append(RejectedRecord(record_id=record_id, reason=reason))
            continue
        try:
            for template in source.templates:
                lines.append(
                    build_line(source=source, template=template, record=record, work_order_id=wo_id)
                )
        except RecordRuleError as exc:
            lines = [line for line in lines if record_id not in line.line_id]
            rejected.append(RejectedRecord(record_id=record_id, reason=str(exc)))

    backstop = Backstop(limits=_backstop_for(source, lines))
    work_order = WorkOrder(
        id=wo_id,
        workspace_id=workspace_id,
        task_type=source.task_type,
        source_query=source.query or f"{source.system}:{source.id}",
        status=WorkOrderStatus.DRAFT,
        lines=lines,
        backstop=backstop,
        instructions=instructions,
        expires_at=expires_at,
        created_at=now,
        created_by=created_by,
    )
    return BuildResult(work_order=work_order, rejected=rejected)


def _backstop_for(source: RecordSource, lines: Sequence[Line]) -> dict[str, Decimal]:
    """Derive the running-total ceilings from the lines themselves when not configured.

    The default is the exact sum of the line ceilings and the exact line count: a
    correct run never touches it, and a line-matching bug cannot exceed the plan.
    """
    if source.backstop:
        return dict(source.backstop)
    per_tool_sum: dict[str, Decimal] = {}
    per_tool_count: dict[str, int] = {}
    for line in lines:
        per_tool_count[line.tool] = per_tool_count.get(line.tool, 0) + line.uses
        if line.limits.max_amount is not None:
            per_tool_sum[line.tool] = quantise(
                per_tool_sum.get(line.tool, Decimal(0)) + line.limits.max_amount * line.uses,
                line.limits.currency,
            )
    multiple = source.backstop_multiple or Decimal(1)
    limits: dict[str, Decimal] = {}
    for tool, total in per_tool_sum.items():
        limits[f"{tool}.sum"] = quantise(total * multiple)
    for tool, count in per_tool_count.items():
        limits[f"{tool}.count"] = Decimal(count)
    return limits
