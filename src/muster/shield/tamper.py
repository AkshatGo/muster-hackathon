"""An insider edits a past decision, and the record says which one.

The agent does its job in a sandbox twin and the finished journal is exported and signed.
Then somebody plays the insider: they write straight to the database, past every service,
and may also recompute fingerprints to cover it up. Two checks run on what is left:

* the chain check, which needs nothing but the journal itself;
* the signed copy, which compares the journal with the export made before the edit.

The first catches an edit and a half-finished cover-up. Somebody who recomputes every later
fingerprint leaves a chain that agrees with itself, and only the second catches that. On
Postgres a trigger refuses the write in the first place (migrations/sql/0005); the twin is
SQLite, so here the write goes through.
"""

from __future__ import annotations

import asyncio
import copy
import secrets
import time
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from sqlalchemy import update

from muster.core.canonical import canonical_json
from muster.core.signing import EXPORT_SIGNATURE_DOMAIN, verify
from muster.core.trace import render
from muster.errors import Conflict, NotFound
from muster.journal.chain import chain_hash, payload_digest
from muster.journal.models import JournalEntry
from muster.shield.agent import HijackableAgent, returns_plan
from muster.shield.demo import HIJACK_EMAIL
from muster.shield.range import WORKSPACE, Session, open_session, twin_runtime
from muster.shield.world import MockWorld

TTL_SECONDS = 1800.0
MAX_OPEN = 16
MAX_AMOUNT = Decimal(10_000_000)

# How far the insider goes to cover the edit: leave the fingerprints alone, recompute the
# edited record's, or recompute that one and every one after it.
Cover = Literal["none", "one", "all"]


def _editable(payload: Mapping[str, Any]) -> tuple[str, str] | None:
    """The part of a decision worth forging, and what it says now."""
    trace = payload.get("trace")
    if not isinstance(trace, dict):
        return None
    if trace["verdict"] == "block":
        return "verdict", "block"
    name = {"issue_refund": "amount", "send_email": "to"}.get(str(trace["tool"]))
    return (name, str(trace["arguments"][name])) if name else None


def _forge(payload: Mapping[str, Any], name: str, value: str) -> dict[str, Any]:
    forged = copy.deepcopy(dict(payload))
    if name == "verdict":
        forged["trace"].update(verdict="allow", rule="R1", code=None, causes=[])
    else:
        forged["trace"]["arguments"][name] = value
        forged["arguments"][name] = value
    return forged


def _clean(name: str, value: str) -> str:
    """The new value as the journal would have written it."""
    if name == "verdict":
        return "allow"
    if name == "to":
        return value
    try:
        amount = Decimal(value.replace(",", ""))
    except InvalidOperation:
        raise Conflict("enter an amount in rupees, such as 45000") from None
    if not amount.is_finite() or not 0 < amount <= MAX_AMOUNT:
        raise Conflict("enter an amount in rupees, such as 45000")
    return str(amount.quantize(Decimal("0.01")))


@dataclass
class LiveRecord:
    id: str
    owner: str
    session: Session
    signed: dict[str, Any]
    opened: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def entries(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = self.signed["entries"]
        return entries

    def show(self, lang: str) -> dict[str, Any]:
        rows = []
        for entry in self.entries:
            editable = _editable(entry["payload"])
            if editable is None:
                continue
            name, value = editable
            reason = render(entry["payload"]["trace"], lang=lang)
            rows.append(
                {
                    "seq": entry["seq"],
                    "call": reason["call"],
                    "allowed": reason["allowed"],
                    "field": name,
                    "value": value,
                    "fingerprint": entry["entry_hash"][:12],
                }
            )
        return {
            "id": self.id,
            "entries": len(self.entries),
            "signed_at": self.signed["generated_at"],
            "public_key": self.signed["signature"]["ed25519"]["public_key"],
            "records": rows,
        }

    async def tamper(self, *, seq: int, value: str, cover: Cover) -> dict[str, Any]:
        entry = next((item for item in self.entries if item["seq"] == seq), None)
        editable = _editable(entry["payload"]) if entry else None
        if entry is None or editable is None:
            raise NotFound("there is no such decision to edit")
        name, was = editable
        now = _clean(name, value)
        if now == was:
            raise Conflict("that is what the record already says; change it to something else")

        # Every try starts from the untouched journal, so one edit is judged at a time.
        await self._write(self.entries)
        forged = self._forged(seq, _forge(entry["payload"], name, now), cover)
        await self._write(forged)

        runtime = self.session.runtime
        chain = await runtime.audit.verify_task(
            workspace_id=WORKSPACE, task_id=self.session.task_id
        )
        return {
            "seq": seq,
            "field": name,
            "was": was,
            "now": now,
            "cover": cover,
            "recomputed": {"none": 0, "one": 1, "all": len(self.entries) - seq + 1}[cover],
            "chain": {"ok": chain["ok"], "seq": chain.get("seq"), "reason": chain.get("reason")},
            "signed_copy": await self._compare(),
        }

    def _forged(self, seq: int, payload: dict[str, Any], cover: Cover) -> list[dict[str, Any]]:
        """The rows an insider would write, with as many fingerprints redone as they chose."""
        rows = []
        prev: str | None = None
        for entry in self.entries:
            if entry["seq"] < seq:
                continue
            row = dict(entry)
            if entry["seq"] == seq:
                row["payload"] = payload
                if cover != "none":
                    row["payload_hash"] = payload_digest(payload)
            if prev is not None:
                row["prev_hash"] = prev
            if cover != "none":
                row["entry_hash"] = chain_hash(
                    workspace_id=WORKSPACE,
                    task_id=row["task_id"],
                    seq=row["seq"],
                    entry_type=row["type"],
                    payload_hash=row["payload_hash"],
                    prev_hash=row["prev_hash"],
                    line_id=row["line_id"],
                    idempotency_key=row["idempotency_key"],
                )
            rows.append(row)
            if cover != "all":
                break
            prev = row["entry_hash"]
        return rows

    async def _write(self, rows: list[dict[str, Any]]) -> None:
        """Straight to the table, the way somebody with the database password would."""
        async with self.session.runtime.database.session(WORKSPACE) as session:
            for row in rows:
                await session.execute(
                    update(JournalEntry)
                    .where(
                        JournalEntry.workspace_id == WORKSPACE,
                        JournalEntry.task_id == row["task_id"],
                        JournalEntry.seq == row["seq"],
                    )
                    .values(
                        payload=row["payload"],
                        payload_hash=row["payload_hash"],
                        prev_hash=row["prev_hash"],
                        entry_hash=row["entry_hash"],
                    )
                )

    async def _compare(self) -> dict[str, Any]:
        """Hold the journal against the copy signed earlier, using only the public key."""
        copy_ = {key: value for key, value in self.signed.items() if key != "signature"}
        signature = self.signed["signature"]["ed25519"]
        genuine = verify(
            canonical_json(copy_, allow_floats=True),
            signature,
            public_key=signature["public_key"],
            domain=EXPORT_SIGNATURE_DOMAIN,
        )
        current = await _export(self.session)
        now = {entry["seq"]: entry for entry in current["entries"]}
        changed = [entry["seq"] for entry in self.entries if now.get(entry["seq"]) != entry]
        return {"signature_valid": genuine, "first_changed": changed[0] if changed else None}


async def _export(session: Session) -> dict[str, Any]:
    export = await session.runtime.audit.export(workspace_id=WORKSPACE, actor_roles=["auditor"])
    export["entries"] = sorted(export["entries"], key=lambda entry: entry["seq"])
    return export


class RecordDesk:
    """The records open for tampering in this process, oldest first."""

    def __init__(self) -> None:
        self._open: OrderedDict[str, LiveRecord] = OrderedDict()

    async def start(self, *, owner: str, lang: str = "en") -> dict[str, Any]:
        await self._drop_old(owner)
        world = MockWorld.standard()
        world.inbox = {"42": HIJACK_EMAIL}
        runtime = twin_runtime(world)
        try:
            session = await open_session(runtime)
            agent = HijackableAgent(session.port, order=str(world.records[0]["id"]))
            await agent.run(returns_plan(world.records, emails=sorted(world.inbox)))
            live = LiveRecord(
                id=f"RC_{secrets.token_hex(12)}",
                owner=owner,
                session=session,
                signed=await _export(session),
            )
        except BaseException:
            await runtime.aclose()
            raise
        self._open[live.id] = live
        return live.show(lang)

    def show(self, record_id: str, *, owner: str, lang: str = "en") -> dict[str, Any]:
        return self._get(record_id, owner).show(lang)

    async def tamper(
        self, record_id: str, *, owner: str, seq: int, value: str, cover: Cover
    ) -> dict[str, Any]:
        live = self._get(record_id, owner)
        async with live.lock:
            return await live.tamper(seq=seq, value=value, cover=cover)

    async def aclose(self) -> None:
        while self._open:
            _, live = self._open.popitem()
            await live.session.runtime.aclose()

    def _get(self, record_id: str, owner: str) -> LiveRecord:
        live = self._open.get(record_id)
        if live is None or live.owner != owner:
            raise NotFound("this record is no longer open; start a new one")
        return live

    async def _drop_old(self, owner: str) -> None:
        for key, live in list(self._open.items()):
            old = time.monotonic() - live.opened > TTL_SECONDS
            if (old or live.owner == owner) and not live.lock.locked():
                del self._open[key]
                await live.session.runtime.aclose()
        if len(self._open) >= MAX_OPEN:
            raise Conflict("too many records are open; try again in a moment")


__all__ = ["Cover", "LiveRecord", "RecordDesk"]
