"""Hash chaining for the journal.

Each entry commits to the one before it, so an insider who edits a decision has to
rewrite every later entry, and a signed export pins the head. Tampering is therefore
detectable with a single pass over the chain -- which is the evidence story the product
sells, so it is checked in CI and by an endpoint, not assumed.

The chain commits to a *digest* of the payload rather than the payload itself. That one
choice is what makes GDPR deletion possible: personal data can be replaced by a
tombstone that keeps the original digest, and the chain still verifies afterwards.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from enum import StrEnum
from typing import Any

from muster.core.canonical import JOURNAL_DOMAIN, digest

GENESIS = "0" * 64
REDACTION_KEY = "__redacted__"


class EntryType(StrEnum):
    """Every kind of fact the journal records.

    ``INTENT`` before anything is called and ``COMMIT`` after the downstream acted are
    the two that make crash recovery decidable; the rest are the audit trail.
    """

    WORK_ORDER_BUILT = "WORK_ORDER_BUILT"
    WORK_ORDER_SIGNED = "WORK_ORDER_SIGNED"
    WORK_ORDER_CLOSED = "WORK_ORDER_CLOSED"
    WORK_ORDER_REVOKED = "WORK_ORDER_REVOKED"
    INPUT_READ = "INPUT_READ"
    INTENT = "INTENT"
    BLOCKED = "BLOCKED"
    COMMIT = "COMMIT"
    CHECKPOINT = "CHECKPOINT"
    FAILED = "FAILED"
    AMENDMENT_REQUESTED = "AMENDMENT_REQUESTED"
    AMENDMENT_DECIDED = "AMENDMENT_DECIDED"
    AMENDMENT_EXPIRED = "AMENDMENT_EXPIRED"
    BURST_COLLAPSED = "BURST_COLLAPSED"
    DRILL_PLANTED = "DRILL_PLANTED"
    DRILL_STOPPED = "DRILL_STOPPED"
    DRILL_OUTCOME = "DRILL_OUTCOME"
    MODEL_CALL = "MODEL_CALL"
    REPLAYED = "REPLAYED"
    BREAKER_TRIPPED = "BREAKER_TRIPPED"
    RECONCILED = "RECONCILED"
    RECONCILIATION_MISMATCH = "RECONCILIATION_MISMATCH"
    TASK_RESUMED = "TASK_RESUMED"
    STEERING_CHANGED = "STEERING_CHANGED"
    REDACTED = "REDACTED"


TERMINAL_TYPES = frozenset(
    {EntryType.COMMIT, EntryType.BLOCKED, EntryType.FAILED, EntryType.DRILL_STOPPED}
)


def payload_digest(payload: Mapping[str, Any]) -> str:
    """Canonical digest of an entry payload.

    Journal payloads carry measurements as well as money -- seconds spent on a card,
    latencies -- so floats are allowed here and normalised through their exact decimal
    form. Approval bindings, which decide whether money may move, refuse them.
    """
    return digest(JOURNAL_DOMAIN + ".payload", payload, allow_floats=True)


def chain_hash(
    *,
    workspace_id: str,
    task_id: str,
    seq: int,
    entry_type: str,
    payload_hash: str,
    prev_hash: str,
    line_id: str | None = None,
    idempotency_key: str | None = None,
) -> str:
    """The entry's hash: its own content plus the previous hash, domain separated."""
    return digest(
        JOURNAL_DOMAIN,
        {
            "workspace_id": workspace_id,
            "task_id": task_id,
            "seq": seq,
            "type": entry_type,
            "line_id": line_id,
            "idempotency_key": idempotency_key,
            "payload_hash": payload_hash,
            "prev_hash": prev_hash,
        },
    )


class ChainBreak(Exception):
    """The chain does not verify; the position and reason are attached."""

    def __init__(self, seq: int, reason: str) -> None:
        super().__init__(f"chain broken at seq {seq}: {reason}")
        self.seq = seq
        self.reason = reason


def is_redacted(payload: Mapping[str, Any]) -> bool:
    return REDACTION_KEY in payload


def verify_chain(entries: Iterable[Mapping[str, Any]]) -> int:
    """Walk a task's entries in order, recomputing every hash. Returns the count.

    Three things are checked per entry: the sequence has no gaps, the payload matches
    the digest the chain committed to (skipped for redacted payloads, which keep the
    original digest), and the entry hash matches its contents and its predecessor.
    """
    prev = GENESIS
    expected_seq: int | None = None
    count = 0
    for entry in entries:
        seq = int(entry["seq"])
        if expected_seq is not None and seq != expected_seq:
            raise ChainBreak(seq, f"expected seq {expected_seq}")
        if entry["prev_hash"] != prev:
            raise ChainBreak(seq, "prev_hash does not match the previous entry's hash")

        payload = entry["payload"] or {}
        stored_digest = str(entry["payload_hash"])
        if not is_redacted(payload) and payload_digest(payload) != stored_digest:
            raise ChainBreak(seq, "payload does not match the digest the chain committed to")

        recomputed = chain_hash(
            workspace_id=str(entry["workspace_id"]),
            task_id=str(entry["task_id"]),
            seq=seq,
            entry_type=str(entry["type"]),
            payload_hash=stored_digest,
            prev_hash=str(entry["prev_hash"]),
            line_id=entry.get("line_id"),
            idempotency_key=entry.get("idempotency_key"),
        )
        if recomputed != entry["entry_hash"]:
            raise ChainBreak(seq, "entry_hash does not match the entry's contents")
        prev = str(entry["entry_hash"])
        expected_seq = seq + 1
        count += 1
    return count


def head(entries: Sequence[Mapping[str, Any]]) -> str:
    return str(entries[-1]["entry_hash"]) if entries else GENESIS


def redaction_payload(*, reason: str, fields: Sequence[str] = ()) -> dict[str, Any]:
    """The tombstone that replaces personal data, leaving the chain intact."""
    return {REDACTION_KEY: {"reason": reason, "fields": list(fields)}}
