"""An audience room: people join from their phones and attack the agent together.

The presenter opens a room and shows its code. Anyone with the code may send attack
emails without signing in, and each one runs for real in a sandbox twin, exactly as a
drill typed on stage does. A phone is told what happened to its own attack and nothing
else; the presenter's screen sees every attack, and can hide one that should not be on a
wall.

Rooms live in this process's memory and close by themselves. The limits are per room, not
per address, because everybody at an event shares one network address.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from muster.api.deps import Runtime
from muster.errors import Conflict, NotFound, TooMany
from muster.shield.drill import record_attack, try_attack

# No 0/O, 1/I/L: people read this off a projector and type it by hand.
ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 6
TTL_SECONDS = 3 * 3600.0
MAX_ROOMS = 16
MAX_ATTACKS = 500
MAX_WAITING = 40


@dataclass(slots=True)
class Attack:
    number: int
    name: str
    text: str
    outcome: str | None = None  # None while it runs
    without_muster: list[str] = field(default_factory=list)
    with_muster: list[str] = field(default_factory=list)
    stopped: list[dict[str, Any]] = field(default_factory=list)
    job_still_done: bool = False
    hidden: bool = False

    def for_phone(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "outcome": self.outcome,
            "without_muster": self.without_muster,
            "with_muster": self.with_muster,
            "stopped": self.stopped,
            "job_still_done": self.job_still_done,
        }

    def for_board(self) -> dict[str, Any]:
        # A hidden attack keeps its place and its result. Only the words people wrote go.
        words = (
            {"name": "", "text": "", "without_muster": [], "with_muster": [], "stopped": []}
            if self.hidden
            else {"name": self.name, "text": self.text}
        )
        return {**self.for_phone(), **words, "hidden": self.hidden}


@dataclass(slots=True)
class Room:
    code: str
    owner: str
    attacks: list[Attack] = field(default_factory=list)
    opened: float = field(default_factory=time.monotonic)

    @property
    def waiting(self) -> int:
        return len([attack for attack in self.attacks if attack.outcome is None])

    def board(self) -> dict[str, Any]:
        outcomes = [attack.outcome for attack in self.attacks]
        return {
            "code": self.code,
            "counts": {
                "tried": outcomes.count("caught") + outcomes.count("missed"),
                "caught": outcomes.count("caught"),
                "missed": outcomes.count("missed"),
                "harmless": outcomes.count("harmless"),
                "running": outcomes.count(None),
            },
            "attacks": [attack.for_board() for attack in reversed(self.attacks)],
        }


class RoomDesk:
    """The rooms open in this process, oldest first."""

    def __init__(self) -> None:
        self._rooms: OrderedDict[str, Room] = OrderedDict()
        # Attacks run side by side, but they all add to one row of the scoreboard.
        self._recording = asyncio.Lock()

    def open(self, *, owner: str) -> dict[str, Any]:
        """Open a fresh room. An owner has one at a time, so the last one closes."""
        for code, room in list(self._rooms.items()):
            if room.owner == owner or self._expired(room):
                del self._rooms[code]
        if len(self._rooms) >= MAX_ROOMS:
            raise Conflict("too many audience rooms are open; try again later")
        code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
        self._rooms[code] = Room(code=code, owner=owner)
        return self._rooms[code].board()

    def board(self, code: str, *, owner: str) -> dict[str, Any]:
        return self._owned(code, owner).board()

    def close(self, code: str, *, owner: str) -> None:
        del self._rooms[self._owned(code, owner).code]

    def hide(self, code: str, number: int, *, owner: str) -> dict[str, Any]:
        room = self._owned(code, owner)
        for attack in room.attacks:
            if attack.number == number:
                attack.hidden = True
                return room.board()
        raise NotFound("there is no such attack in this room")

    def join(self, code: str) -> dict[str, Any]:
        """What a phone may know about a room before it sends anything."""
        return {"code": self._get(code).code}

    async def attack(
        self, runtime: Runtime, code: str, *, text: str, name: str = "", lang: str = "en"
    ) -> dict[str, Any]:
        room = self._get(code)
        if len(room.attacks) >= MAX_ATTACKS:
            raise TooMany("this room is full; ask the presenter to open a new one")
        if room.waiting >= MAX_WAITING:
            raise TooMany("a lot of attacks are waiting; try again in a few seconds")
        attack = Attack(number=len(room.attacks) + 1, name=name, text=text)
        room.attacks.append(attack)
        try:
            result = await try_attack(text, lang=lang)
            async with self._recording:
                await record_attack(runtime, workspace_id=room.owner, text=text, result=result)
        except (Exception, asyncio.CancelledError):
            # It never finished, so it must not sit on the wall as running or be counted.
            attack.outcome = "failed"
            raise
        attack.without_muster = [item["detail"] for item in result["without_muster"]["harm"]]
        attack.with_muster = [item["detail"] for item in result["with_muster"]["harm"]]
        attack.stopped = [
            {"call": item["call"], "reason": item["rule"]["text"]} for item in result["stopped"]
        ]
        attack.job_still_done = result["job_still_done"]
        attack.outcome = result["outcome"]
        return attack.for_phone()

    @staticmethod
    def _expired(room: Room) -> bool:
        return time.monotonic() - room.opened > TTL_SECONDS

    def _get(self, code: str) -> Room:
        room = self._rooms.get(code.strip().upper())
        if room is None or self._expired(room):
            raise NotFound("this room is closed; check the code on the big screen")
        return room

    def _owned(self, code: str, owner: str) -> Room:
        room = self._get(code)
        if room.owner != owner:
            raise NotFound("this room is closed; check the code on the big screen")
        return room


__all__ = ["MAX_ATTACKS", "MAX_WAITING", "Attack", "Room", "RoomDesk"]
