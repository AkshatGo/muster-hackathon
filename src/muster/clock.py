"""Time and randomness, injectable.

Everything that decides money reads the clock through here, so tests can place a crash
or an expiry at an exact instant instead of sleeping and hoping.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta


class Clock:
    """The real clock."""

    def now(self) -> datetime:
        return datetime.now(tz=UTC)

    def monotonic_rng(self, seed: int | None = None) -> random.Random:
        return random.Random(seed)


class FrozenClock(Clock):
    """A clock that only moves when a test moves it."""

    def __init__(self, start: datetime) -> None:
        if start.tzinfo is None:
            raise ValueError("FrozenClock needs a timezone-aware start")
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> datetime:
        self._now += delta
        return self._now

    def set(self, moment: datetime) -> None:
        self._now = moment


SYSTEM_CLOCK = Clock()
