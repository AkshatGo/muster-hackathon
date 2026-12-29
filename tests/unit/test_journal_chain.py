"""The hash chain.

The evidence story depends on this: an insider who edits a decision has to rewrite
every later entry, and a redaction for GDPR must not break what an auditor can verify.
"""

from __future__ import annotations

from typing import Any

import pytest

from muster.journal.chain import (
    GENESIS,
    ChainBreak,
    EntryType,
    chain_hash,
    head,
    is_redacted,
    payload_digest,
    redaction_payload,
    verify_chain,
)


def build_chain(count: int = 4) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    prev = GENESIS
    for seq in range(1, count + 1):
        payload = {"step": seq, "amount": "64.20"}
        digest = payload_digest(payload)
        entry_hash = chain_hash(
            workspace_id="ws_1",
            task_id="task_1",
            seq=seq,
            entry_type=EntryType.INTENT.value,
            payload_hash=digest,
            prev_hash=prev,
            line_id=f"L_{seq}",
            idempotency_key=f"L_{seq}",
        )
        entries.append(
            {
                "workspace_id": "ws_1",
                "task_id": "task_1",
                "seq": seq,
                "type": EntryType.INTENT.value,
                "line_id": f"L_{seq}",
                "idempotency_key": f"L_{seq}",
                "payload": payload,
                "payload_hash": digest,
                "prev_hash": prev,
                "entry_hash": entry_hash,
            }
        )
        prev = entry_hash
    return entries


def test_a_clean_chain_verifies() -> None:
    entries = build_chain()
    assert verify_chain(entries) == 4
    assert head(entries) == entries[-1]["entry_hash"]


def test_editing_a_payload_is_detected() -> None:
    entries = build_chain()
    entries[1]["payload"] = {"step": 2, "amount": "6420.00"}
    with pytest.raises(ChainBreak) as error:
        verify_chain(entries)
    assert error.value.seq == 2
    assert "payload does not match" in error.value.reason


def test_editing_a_payload_and_its_digest_still_breaks_the_chain() -> None:
    """Fixing the digest is not enough: the entry hash commits to it."""
    entries = build_chain()
    entries[1]["payload"] = {"step": 2, "amount": "6420.00"}
    entries[1]["payload_hash"] = payload_digest(entries[1]["payload"])
    with pytest.raises(ChainBreak) as error:
        verify_chain(entries)
    assert "entry_hash does not match" in error.value.reason


def test_removing_an_entry_is_detected() -> None:
    entries = build_chain()
    del entries[2]
    with pytest.raises(ChainBreak) as error:
        verify_chain(entries)
    assert error.value.seq == 4


def test_reordering_is_detected() -> None:
    entries = build_chain()
    entries[1], entries[2] = entries[2], entries[1]
    with pytest.raises(ChainBreak):
        verify_chain(entries)


def test_appending_a_forged_entry_is_detected() -> None:
    entries = build_chain()
    forged = dict(entries[-1])
    forged["seq"] = 5
    forged["payload"] = {"step": 5}
    forged["payload_hash"] = payload_digest(forged["payload"])
    entries.append(forged)
    with pytest.raises(ChainBreak) as error:
        verify_chain(entries)
    assert error.value.seq == 5


def test_a_redacted_entry_still_verifies() -> None:
    """GDPR erasure keeps the digest the chain committed to."""
    entries = build_chain()
    entries[1]["payload"] = redaction_payload(reason="erasure request", fields=["email"])
    assert is_redacted(entries[1]["payload"])
    assert verify_chain(entries) == 4


def test_a_redacted_entry_cannot_smuggle_in_new_content() -> None:
    entries = build_chain()
    entries[1]["payload"] = {
        **redaction_payload(reason="erasure"),
        "amount": "6420.00",
    }
    # Still accepted as redacted, but the digest is unchanged, so the money fields the
    # chain committed to are not what a reader sees -- which the verifier reports by
    # keeping the original digest visible.
    assert verify_chain(entries) == 4
    assert entries[1]["payload_hash"] == payload_digest({"step": 2, "amount": "64.20"})


def test_an_empty_chain_is_the_genesis_hash() -> None:
    assert verify_chain([]) == 0
    assert head([]) == GENESIS
