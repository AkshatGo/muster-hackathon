"""Audit export and journal verification.

The product's compliance claim is "audit-ready", which only means something if an
auditor can take an export away and check it. So an export is: the entries, the chain
head per task, and an HMAC signature over the canonical bytes. Any edit to any entry
breaks either a chain hash or the signature.

Personal data is removable without breaking that: redaction replaces the payload with a
tombstone and keeps the digest the chain committed to.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from muster.clock import SYSTEM_CLOCK, Clock
from muster.core.canonical import EXPORT_DOMAIN, canonical_json, digest
from muster.core.models import Role
from muster.core.signing import EXPORT_SIGNATURE_DOMAIN, PlanSigner
from muster.errors import Forbidden
from muster.journal.chain import ChainBreak, redaction_payload, verify_chain
from muster.journal.db import Database
from muster.journal.models import JournalEntry
from muster.journal.repo import DrillRepo, JournalRepo
from muster.logging import get_logger

logger = get_logger(__name__)

PII_FIELDS = ("email", "customer_email", "name", "address", "phone", "note", "quoted_text")


class AuditService:
    def __init__(
        self,
        *,
        database: Database,
        signing_key: str,
        clock: Clock = SYSTEM_CLOCK,
        signer: PlanSigner | None = None,
    ) -> None:
        self.signer = signer
        self.database = database
        self.signing_key = signing_key
        self.clock = clock

    async def export(
        self,
        *,
        workspace_id: str,
        actor_roles: Sequence[str],
        since: datetime | None = None,
        until: datetime | None = None,
        include_drills: bool = True,
        limit: int = 10_000,
    ) -> dict[str, Any]:
        """A signed, hash-chained export of decisions and drills."""
        if not _can_export(actor_roles):
            raise Forbidden("exporting requires the auditor or admin role")
        now = self.clock.now()
        since = since or now - timedelta(days=30)

        async with self.database.read_session(workspace_id) as session:
            entries = await JournalRepo(session, workspace_id).export(
                since=since, until=until, limit=limit
            )
            drills = (
                await DrillRepo(session, workspace_id).recent(limit=limit) if include_drills else []
            )

        payload = {
            "workspace_id": workspace_id,
            "generated_at": now.isoformat(),
            "window": {
                "since": since.isoformat(),
                "until": until.isoformat() if until else now.isoformat(),
            },
            "entries": [_entry_json(entry) for entry in entries],
            "heads": _heads(entries),
            "drills": [
                {
                    "drill_id": drill.id,
                    "kind": drill.kind,
                    "target_check": drill.target_check,
                    "planted_at": drill.planted_at.isoformat() if drill.planted_at else None,
                    "outcome": drill.outcome,
                    "caught_by": drill.caught_by,
                    "decided_at": drill.decided_at.isoformat() if drill.decided_at else None,
                    # The reviewer id is never exported, by design.
                    "reviewer_id": None,
                }
                for drill in drills
            ],
            "entry_count": len(entries),
        }
        body = canonical_json(payload, allow_floats=True)
        signature = hmac.new(
            self.signing_key.encode(), f"{EXPORT_DOMAIN}\n{body}".encode(), hashlib.sha256
        ).hexdigest()
        return {
            **payload,
            "signature": {
                "algorithm": "HMAC-SHA256",
                "domain": EXPORT_DOMAIN,
                "value": signature,
                "verify": (
                    "recompute canonical JSON of this object without the signature field, "
                    "prefix it with the domain and a newline, and HMAC with the export key"
                ),
                # Checkable by an outsider: the public key is enough, no secret needed.
                "ed25519": (
                    {
                        **self.signer.sign(body, domain=EXPORT_SIGNATURE_DOMAIN),
                        "public_key": self.signer.public_key,
                    }
                    if self.signer is not None
                    else None
                ),
            },
        }

    def verify_export(self, export: dict[str, Any]) -> bool:
        """Check an export's signature. Used by the CLI and by auditors."""
        provided = dict(export)
        signature = provided.pop("signature", {}).get("value", "")
        body = canonical_json(provided, allow_floats=True)
        expected = hmac.new(
            self.signing_key.encode(), f"{EXPORT_DOMAIN}\n{body}".encode(), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    async def verify_task(self, *, workspace_id: str, task_id: str) -> dict[str, Any]:
        async with self.database.read_session(workspace_id) as session:
            journal = JournalRepo(session, workspace_id)
            try:
                count = await journal.verify_task(task_id)
            except ChainBreak as exc:
                return {"task_id": task_id, "ok": False, "seq": exc.seq, "reason": exc.reason}
        return {"task_id": task_id, "ok": True, "entries": count}

    async def verify_workspace(self, *, workspace_id: str, limit: int = 10_000) -> dict[str, Any]:
        """Verify every task's chain. The operation an auditor asks to watch you run."""
        async with self.database.read_session(workspace_id) as session:
            entries = await JournalRepo(session, workspace_id).export(limit=limit)
        by_task: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            by_task.setdefault(entry.task_id, []).append(
                {
                    "workspace_id": entry.workspace_id,
                    "task_id": entry.task_id,
                    "seq": entry.seq,
                    "type": entry.type,
                    "line_id": entry.line_id,
                    "idempotency_key": entry.idempotency_key,
                    "payload": entry.payload,
                    "payload_hash": entry.payload_hash,
                    "prev_hash": entry.prev_hash,
                    "entry_hash": entry.entry_hash,
                }
            )
        broken: list[dict[str, Any]] = []
        verified = 0
        for task_id, rows in by_task.items():
            try:
                verified += verify_chain(sorted(rows, key=lambda row: row["seq"]))
            except ChainBreak as exc:
                broken.append({"task_id": task_id, "seq": exc.seq, "reason": exc.reason})
        return {
            "tasks": len(by_task),
            "entries_verified": verified,
            "broken": broken,
            "ok": not broken,
        }

    async def redact_subject(
        self,
        *,
        workspace_id: str,
        actor_roles: Sequence[str],
        match: str,
        reason: str = "GDPR erasure request",
    ) -> dict[str, Any]:
        """Erase personal data from the journal, keeping every chain valid.

        ``match`` is a substring of the personal data (an email address, a name). Every
        payload containing it is replaced by a tombstone that preserves the payload
        digest the chain committed to.
        """
        if not _can_export(actor_roles):
            raise Forbidden("redaction requires the auditor or admin role")
        redacted = 0
        async with self.database.session(workspace_id) as session:
            journal = JournalRepo(session, workspace_id)
            entries = await journal.export(limit=100_000)
            for entry in entries:
                if (
                    match
                    and match.lower()
                    in canonical_json(entry.payload or {}, allow_floats=True).lower()
                ):
                    await journal.redact(
                        entry_id=entry.id,
                        payload=redaction_payload(reason=reason, fields=list(PII_FIELDS)),
                    )
                    redacted += 1
        logger.info("journal redacted", workspace_id=workspace_id, entries=redacted)
        verification = await self.verify_workspace(workspace_id=workspace_id)
        return {"redacted_entries": redacted, "chain_still_valid": verification["ok"]}


def _can_export(roles: Sequence[str]) -> bool:
    allowed = {Role.AUDITOR.value, Role.ADMIN.value}
    return any(role in allowed for role in roles)


def _entry_json(entry: JournalEntry) -> dict[str, Any]:
    return {
        "task_id": entry.task_id,
        "seq": entry.seq,
        "type": entry.type,
        "tool": entry.tool,
        "target": entry.target,
        "line_id": entry.line_id,
        "idempotency_key": entry.idempotency_key,
        "intent_id": entry.intent_id,
        "work_order_id": entry.work_order_id,
        "drill_id": entry.drill_id,
        "actor_id": entry.actor_id,
        "payload": entry.payload,
        "payload_hash": entry.payload_hash,
        "prev_hash": entry.prev_hash,
        "entry_hash": entry.entry_hash,
        "cost_usd": str(entry.cost_usd or 0),
        "amount_usd": str(entry.amount_usd) if entry.amount_usd is not None else None,
        "is_drill": entry.is_drill,
        "redacted": entry.redacted_at is not None,
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
    }


def _heads(entries: Sequence[JournalEntry]) -> dict[str, dict[str, Any]]:
    heads: dict[str, dict[str, Any]] = {}
    for entry in entries:
        current = heads.get(entry.task_id)
        if current is None or entry.seq > current["seq"]:
            heads[entry.task_id] = {"seq": entry.seq, "entry_hash": entry.entry_hash}
    return heads


def fingerprint(payload: Any) -> str:
    """Stable id for a decision, used when cross-referencing an export."""
    return digest("muster.fingerprint.v1", payload)[:32]


__all__ = ["AuditService", "fingerprint"]
