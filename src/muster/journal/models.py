"""Tables.

Every tenant-scoped table carries ``workspace_id`` and is protected twice: Postgres
row-level security (see ``migrations/sql``) and an explicit filter in every repository
query. Belt and braces, because a cross-tenant leak is the one bug customers never
forgive -- and the tenancy suite tests both layers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import JSON, TypeDecorator

JsonColumn = JSON().with_variant(JSONB(), "postgresql")
Money = Numeric(18, 6)
# SQLite only auto-increments a plain INTEGER primary key, and the test suite runs on
# SQLite, so surrogate keys are BIGINT in Postgres and INTEGER there.
BigId = BigInteger().with_variant(Integer, "sqlite")


class UTCDateTime(TypeDecorator[datetime]):
    """Timestamps that are always timezone-aware, whichever database stored them.

    SQLite has no timezone type and hands back naive datetimes, which would silently
    break every expiry comparison. Normalising here means the domain never has to ask
    where a timestamp came from.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: object) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: object) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


NAMING_CONVENTION = {
    "ix": "ix_%(column_0_N_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    return datetime.now(tz=UTC)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {
        dict[str, Any]: JsonColumn,
        Decimal: Money,
        datetime: UTCDateTime(),
    }


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now(), index=True
    )


class Workspace(Base, TimestampMixin):
    """A tenant. Settings hold the per-workspace policy knobs."""

    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    settings: Mapped[dict[str, Any]] = mapped_column(default=dict)
    data_region: Mapped[str] = mapped_column(String(32), default="eu-west-1")
    deployment: Mapped[str] = mapped_column(String(16), default="saas")


class Actor(Base, TimestampMixin):
    """A person or service that can sign, review or act."""

    __tablename__ = "actors"
    __table_args__ = (UniqueConstraint("workspace_id", "email"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    email: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str] = mapped_column(String(200), default="")
    roles: Mapped[dict[str, Any]] = mapped_column(default=dict)
    team: Mapped[str] = mapped_column(String(100), default="default")
    external_id: Mapped[str | None] = mapped_column(String(200), default=None)
    disabled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)


class ApiKey(Base, TimestampMixin):
    """Workspace-scoped credential. Only the hash is stored."""

    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    key_hash: Mapped[str] = mapped_column(String(128), unique=True)
    role: Mapped[str] = mapped_column(String(32), default="agent")
    actor_id: Mapped[str | None] = mapped_column(String(64), default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)


class RecordSourceRow(Base, TimestampMixin):
    """The trusted-record rule for one system, per workspace.

    Keyed on (workspace_id, id) rather than id alone: source ids are chosen by the
    customer ("returns_queue"), so two tenants naming their queue the same thing must
    not collide. Every other tenant-scoped id is a content hash that already includes
    the workspace.
    """

    __tablename__ = "record_sources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id"), primary_key=True, index=True
    )
    system: Mapped[str] = mapped_column(String(100))
    task_type: Mapped[str] = mapped_column(String(100), index=True)
    config: Mapped[dict[str, Any]] = mapped_column(default=dict)
    # Records seeded for a demo or a pilot, so a freshly deployed stack has something to
    # build a plan from. This is NOT a connector: a real deployment reads its records
    # from the system of record through a RecordFetcher, and leaves this empty.
    sample_records: Mapped[dict[str, Any]] = mapped_column(default=dict)
    shadow_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    flagged_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    flag_reason: Mapped[str | None] = mapped_column(Text, default=None)


class WorkOrderRow(Base, TimestampMixin):
    __tablename__ = "work_orders"
    __table_args__ = (
        CheckConstraint("status in ('DRAFT','SIGNED','CLOSED','REVOKED')", name="status_known"),
        Index("ix_work_orders_workspace_status", "workspace_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    task_type: Mapped[str] = mapped_column(String(100), index=True)
    source_query: Mapped[str] = mapped_column(Text, default="")
    source_id: Mapped[str | None] = mapped_column(String(64), default=None)
    status: Mapped[str] = mapped_column(String(16), default="DRAFT")
    instructions: Mapped[str] = mapped_column(Text, default="")
    backstop: Mapped[dict[str, Any]] = mapped_column(default=dict)
    rejected_records: Mapped[dict[str, Any]] = mapped_column(default=dict)
    signed_by: Mapped[str | None] = mapped_column(String(64), default=None)
    signed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    approval_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    created_by: Mapped[str | None] = mapped_column(String(64), default=None)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    is_drill: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_signed: Mapped[bool] = mapped_column(Boolean, default=False)


class LineRow(Base):
    """A single-use permission. ``uses_left`` is decremented by a conditional UPDATE,
    which is the database-level guarantee behind "every line is used at most once"."""

    __tablename__ = "lines"
    __table_args__ = (
        CheckConstraint("uses_left >= 0", name="uses_left_non_negative"),
        CheckConstraint("uses_left <= uses", name="uses_left_within_uses"),
        Index("ix_lines_work_order", "workspace_id", "work_order_id"),
        Index("ix_lines_tool_target", "workspace_id", "tool", "target"),
    )

    line_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True)
    work_order_id: Mapped[str] = mapped_column(ForeignKey("work_orders.id"), index=True)
    tool: Mapped[str] = mapped_column(String(100))
    target: Mapped[str] = mapped_column(String(300))
    limits: Mapped[dict[str, Any]] = mapped_column(default=dict)
    provenance: Mapped[dict[str, Any]] = mapped_column(default=dict)
    uses: Mapped[int] = mapped_column(Integer, default=1)
    uses_left: Mapped[int] = mapped_column(Integer, default=1)
    consumed_by_intent: Mapped[str | None] = mapped_column(String(64), default=None)
    consumed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    note: Mapped[str | None] = mapped_column(Text, default=None)
    is_drill: Mapped[bool] = mapped_column(Boolean, default=False)


class TaskRow(Base, TimestampMixin):
    """One run of an agent against a work order, with its breaker state.

    Keyed on (workspace_id, id): a task id may come from the caller's own system, so two
    tenants can legitimately use the same one. Without the composite key, a tenant
    naming a task after another tenant's would collide instead of simply missing.
    """

    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    work_order_id: Mapped[str | None] = mapped_column(String(64), index=True, default=None)
    status: Mapped[str] = mapped_column(String(24), default="RUNNING", index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    head_hash: Mapped[str] = mapped_column(String(64), default="0" * 64)
    budget_usd: Mapped[Decimal | None] = mapped_column(Money, default=None)
    spend_usd: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    spend_since_line_usd: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    cycles_since_line: Mapped[int] = mapped_column(Integer, default=0)
    tripped_reason: Mapped[str | None] = mapped_column(Text, default=None)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class JournalEntry(Base):
    """Append-only, hash-chained. In Postgres this table is partitioned by month and
    the application role has INSERT and SELECT only -- no UPDATE, no DELETE."""

    __tablename__ = "journal"
    __table_args__ = (
        UniqueConstraint("workspace_id", "task_id", "seq"),
        Index("ix_journal_task", "workspace_id", "task_id", "seq"),
        Index("ix_journal_idempotency", "workspace_id", "idempotency_key"),
        Index("ix_journal_type_created", "workspace_id", "type", "created_at"),
        Index("ix_journal_drill", "workspace_id", "is_drill"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(64))
    task_id: Mapped[str] = mapped_column(String(64))
    seq: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(40))
    line_id: Mapped[str | None] = mapped_column(String(64), default=None)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), default=None)
    intent_id: Mapped[str | None] = mapped_column(String(64), default=None)
    work_order_id: Mapped[str | None] = mapped_column(String(64), default=None)
    drill_id: Mapped[str | None] = mapped_column(String(64), default=None)
    actor_id: Mapped[str | None] = mapped_column(String(64), default=None)
    tool: Mapped[str | None] = mapped_column(String(100), default=None)
    target: Mapped[str | None] = mapped_column(String(300), default=None)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    payload_hash: Mapped[str] = mapped_column(String(64))
    prev_hash: Mapped[str] = mapped_column(String(64))
    entry_hash: Mapped[str] = mapped_column(String(64))
    cost_usd: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    amount_usd: Mapped[Decimal | None] = mapped_column(Money, default=None)
    is_drill: Mapped[bool] = mapped_column(Boolean, default=False)
    redacted_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class AmendmentRow(Base, TimestampMixin):
    __tablename__ = "amendments"
    __table_args__ = (
        Index("ix_amendments_pending", "workspace_id", "status", "expires_at"),
        Index("ix_amendments_task", "workspace_id", "task_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True)
    task_id: Mapped[str] = mapped_column(String(64))
    intent_id: Mapped[str] = mapped_column(String(64), index=True)
    intent_seq: Mapped[int | None] = mapped_column(Integer, default=None)
    work_order_id: Mapped[str | None] = mapped_column(String(64), default=None)
    diff: Mapped[dict[str, Any]] = mapped_column(default=dict)
    approval_hash: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[str] = mapped_column(String(64))
    approvers: Mapped[dict[str, Any]] = mapped_column(default=dict)
    required_approvals: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="PENDING", index=True)
    amount_usd: Mapped[Decimal | None] = mapped_column(Money, default=None)
    assigned_to: Mapped[str | None] = mapped_column(String(64), default=None)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    is_drill: Mapped[bool] = mapped_column(Boolean, default=False)
    drill_id: Mapped[str | None] = mapped_column(String(64), default=None)
    source_key: Mapped[str | None] = mapped_column(String(200), index=True, default=None)
    burst_of: Mapped[dict[str, Any]] = mapped_column(default=dict)


class DrillRow(Base, TimestampMixin):
    """A planted case. ``reviewer_id`` is for routing only and is never exported."""

    __tablename__ = "drills"
    __table_args__ = (Index("ix_drills_scoreboard", "workspace_id", "target_check", "outcome"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    target_check: Mapped[str] = mapped_column(String(32), index=True)
    task_id: Mapped[str | None] = mapped_column(String(64), default=None)
    amendment_id: Mapped[str | None] = mapped_column(String(64), default=None)
    intent_id: Mapped[str | None] = mapped_column(String(64), default=None)
    planted_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    outcome: Mapped[str] = mapped_column(String(16), default="PENDING", index=True)
    caught_by: Mapped[str | None] = mapped_column(String(32), default=None)
    reviewer_id: Mapped[str | None] = mapped_column(String(64), default=None)
    team: Mapped[str | None] = mapped_column(String(100), default=None)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    note: Mapped[str] = mapped_column(Text, default="")


class CheckScore(Base):
    """Catch counts per check or team. The Beta estimate is computed on read."""

    __tablename__ = "check_scores"
    __table_args__ = (UniqueConstraint("workspace_id", "subject", "scope"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True)
    subject: Mapped[str] = mapped_column(String(120))
    scope: Mapped[str] = mapped_column(String(32), default="check")
    catches: Mapped[int] = mapped_column(Integer, default=0)
    drills: Mapped[int] = mapped_column(Integer, default=0)
    clean_streak: Mapped[int] = mapped_column(Integer, default=0)
    last_missed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class SteeringState(Base):
    """Which steering switches are on, why, and since when."""

    __tablename__ = "steering_state"
    __table_args__ = (UniqueConstraint("workspace_id", "subject", "action"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True)
    subject: Mapped[str] = mapped_column(String(120))
    action: Mapped[str] = mapped_column(String(48))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[dict[str, Any]] = mapped_column(default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ReviewerTime(Base):
    """Seconds a reviewer spent on a card -- the human half of cost per correct result."""

    __tablename__ = "reviewer_time"
    __table_args__ = (Index("ix_reviewer_time_card", "workspace_id", "card_id"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True)
    reviewer_id: Mapped[str] = mapped_column(String(64))
    card_id: Mapped[str] = mapped_column(String(64))
    seconds: Mapped[Decimal] = mapped_column(Numeric(10, 3), default=Decimal(0))
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class DownstreamReceipt(Base):
    """What a downstream said about an idempotency key.

    This is the table that makes the crash window after the tool acted but before COMMIT
    recoverable: reconciliation writes the receipt, and the executor turns it into a
    COMMIT instead of running the call again.
    """

    __tablename__ = "downstream_receipts"
    __table_args__ = (UniqueConstraint("workspace_id", "idempotency_key"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(64))
    tool: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(24))
    external_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    response: Mapped[dict[str, Any]] = mapped_column(default=dict)
    verified_effect: Mapped[bool | None] = mapped_column(Boolean, default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ReplayCacheRow(Base):
    """Model responses keyed by canonical request, so a resumed task replays for free."""

    __tablename__ = "replay_cache"
    __table_args__ = (UniqueConstraint("workspace_id", "cache_key"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True)
    cache_key: Mapped[str] = mapped_column(String(64))
    task_id: Mapped[str | None] = mapped_column(String(64), default=None)
    model: Mapped[str] = mapped_column(String(120), default="")
    response: Mapped[dict[str, Any]] = mapped_column(default=dict)
    cost_usd: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    hits: Mapped[int] = mapped_column(Integer, default=0)
    saved_usd: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)


class WebhookEndpoint(Base, TimestampMixin):
    __tablename__ = "webhook_endpoints"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True)
    url: Mapped[str] = mapped_column(String(600))
    events: Mapped[dict[str, Any]] = mapped_column(default=dict)
    secret: Mapped[str] = mapped_column(String(128))
    disabled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)


class WebhookDelivery(Base):
    """The outbox: queued is not delivered, so attempts and failures are recorded."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (Index("ix_webhook_deliveries_pending", "workspace_id", "status", "next_try"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True)
    endpoint_id: Mapped[str] = mapped_column(String(64))
    event: Mapped[str] = mapped_column(String(48), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[str] = mapped_column(String(16), default="QUEUED")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, default=None)
    next_try: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)


TENANT_TABLES: tuple[str, ...] = (
    "actors",
    "api_keys",
    "record_sources",
    "work_orders",
    "lines",
    "tasks",
    "journal",
    "amendments",
    "drills",
    "check_scores",
    "steering_state",
    "reviewer_time",
    "downstream_receipts",
    "replay_cache",
    "webhook_endpoints",
    "webhook_deliveries",
)
