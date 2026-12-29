"""Leases: one writer per work order.

The only serialisation point in the data plane. Throughput therefore grows with the
number of concurrent work orders rather than being capped by a global lock.

Correctness does not depend on the lease -- line consumption is an atomic conditional
UPDATE, and the journal allocates its sequence under a row lock. The lease exists to
keep two workers from doing the same wasted work, and to make "stuck work order"
diagnosable.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from redis.exceptions import RedisError

from muster.errors import Undecidable


class LeaseError(Undecidable, RuntimeError):
    """Coordination is unavailable or another writer owns the lease."""

    code = "lease_unavailable"


class LeaseBusy(LeaseError):
    """A live writer still owns this lease."""


class LeaseBackend(Protocol):
    async def acquire(self, key: str, *, token: str, ttl: float) -> bool: ...
    async def release(self, key: str, *, token: str) -> None: ...
    async def extend(self, key: str, *, token: str, ttl: float) -> bool: ...


class LocalLeases:
    """In-process leases: correct for a single worker, used in tests and dev."""

    def __init__(self) -> None:
        self._held: dict[str, tuple[str, float]] = {}
        self._guard = asyncio.Lock()

    async def acquire(self, key: str, *, token: str, ttl: float) -> bool:
        async with self._guard:
            now = time.monotonic()
            holder = self._held.get(key)
            if holder is not None and holder[1] > now:
                return False
            self._held[key] = (token, now + ttl)
            return True

    async def release(self, key: str, *, token: str) -> None:
        async with self._guard:
            holder = self._held.get(key)
            if holder is not None and holder[0] == token:
                self._held.pop(key, None)

    async def extend(self, key: str, *, token: str, ttl: float) -> bool:
        async with self._guard:
            holder = self._held.get(key)
            now = time.monotonic()
            if holder is None or holder[0] != token or holder[1] <= now:
                return False
            self._held[key] = (token, now + ttl)
            return True


class RedisLeases:
    """Redis SET NX PX with a token, released only by its holder."""

    _RELEASE = """
    if redis.call('get', KEYS[1]) == ARGV[1] then
        return redis.call('del', KEYS[1])
    end
    return 0
    """
    _EXTEND = """
    if redis.call('get', KEYS[1]) == ARGV[1] then
        return redis.call('pexpire', KEYS[1], ARGV[2])
    end
    return 0
    """

    def __init__(self, client: Any) -> None:
        self.client = client

    async def acquire(self, key: str, *, token: str, ttl: float) -> bool:
        try:
            return bool(await self.client.set(key, token, nx=True, px=int(ttl * 1000)))
        except RedisError as exc:
            raise LeaseError("lease backend unavailable") from exc

    async def release(self, key: str, *, token: str) -> None:
        await self.client.eval(self._RELEASE, 1, key, token)

    async def extend(self, key: str, *, token: str, ttl: float) -> bool:
        return bool(await self.client.eval(self._EXTEND, 1, key, token, int(ttl * 1000)))


@dataclass
class _Ownership:
    backend: LeaseBackend
    key: str
    token: str
    ttl: float
    lost: bool = False

    async def renew(self) -> None:
        if not self.lost:
            try:
                async with asyncio.timeout(self.ttl):
                    if await self.backend.extend(self.key, token=self.token, ttl=self.ttl):
                        return
            except Exception as exc:
                self.lost = True
                raise LeaseError(f"cannot verify lease {self.key}") from exc
        self.lost = True
        raise LeaseError(f"lost lease {self.key}")

    async def heartbeat(self) -> None:
        while True:
            await asyncio.sleep(self.ttl / 3)
            try:
                await self.renew()
            except LeaseError:
                return


_held: ContextVar[tuple[_Ownership, ...]] = ContextVar("held_leases", default=())


async def check_ownership() -> None:
    """Revalidate every enclosing lease before a side effect or commit."""
    for owner in _held.get():
        await owner.renew()


class Leases:
    """Facade with a context manager and a clear failure mode."""

    def __init__(self, backend: LeaseBackend | None = None, *, ttl: float = 30.0) -> None:
        self.backend: LeaseBackend = backend or LocalLeases()
        self.ttl = ttl

    @asynccontextmanager
    async def hold(
        self, key: str, *, ttl: float | None = None, wait: float = 5.0, poll: float = 0.05
    ) -> AsyncIterator[str]:
        """Hold the lease for ``key``, waiting up to ``wait`` seconds for it."""
        token = secrets.token_hex(24)
        lease_ttl = self.ttl if ttl is None else ttl
        if lease_ttl < 0.001:
            raise ValueError("lease TTL must be at least one millisecond")
        deadline = time.monotonic() + wait
        while True:
            if await self.backend.acquire(key, token=token, ttl=lease_ttl):
                break
            if time.monotonic() >= deadline:
                raise LeaseBusy(f"lease {key} is held by another writer")
            await asyncio.sleep(poll)
        owner = _Ownership(self.backend, key, token, lease_ttl)
        scope = _held.set((*_held.get(), owner))
        heartbeat = asyncio.create_task(owner.heartbeat())
        try:
            yield token
            await owner.renew()
        finally:
            _held.reset(scope)
            owner.lost = True
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
            with contextlib.suppress(Exception):
                await self.backend.release(key, token=token)


def work_order_lease_key(workspace_id: str, work_order_id: str) -> str:
    return f"muster:lease:wo:{workspace_id}:{work_order_id}"


def task_lease_key(workspace_id: str, task_id: str) -> str:
    return f"muster:lease:task:{workspace_id}:{task_id}"
