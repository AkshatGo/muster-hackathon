"""Rows to domain models.

The models in ``muster.core`` know nothing about the database, and the rows know nothing
about the rules. These converters are the single seam between them, so the mapping lives
in one place rather than being re-derived wherever a row is read.
"""

from __future__ import annotations

from datetime import UTC, datetime

from muster.core.models import Amendment, AmendmentDiff, AmendmentStatus, Approver
from muster.journal.models import AmendmentRow


def row_to_amendment(row: AmendmentRow) -> Amendment:
    approvers = [
        Approver.model_validate(item) for item in (row.approvers or {}).get("decisions", [])
    ]
    return Amendment(
        id=row.id,
        workspace_id=row.workspace_id,
        task_id=row.task_id,
        intent_id=row.intent_id,
        diff=AmendmentDiff.model_validate(row.diff),
        approval_hash=row.approval_hash,
        requested_by=row.requested_by,
        approvers=approvers,
        status=AmendmentStatus(row.status),
        required_approvals=row.required_approvals,
        expires_at=_aware(row.expires_at),
        created_at=_aware(row.created_at),
        is_drill=row.is_drill,
        drill_id=row.drill_id,
        burst_of=list((row.burst_of or {}).get("ids", [])),
    )


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; the domain requires timezone-aware ones."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value
