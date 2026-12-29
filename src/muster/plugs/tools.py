"""Tool adapters and the registry.

A tool adapter does three things, and the third is the one people forget: call the
downstream with an idempotency key, report the *status* of a key so a crash can be
resolved without guessing, and verify the effect in the system of record so "correct"
means confirmed rather than claimed.

Every adapter declares whether it is a sandbox. Drill intents may only ever reach
sandbox adapters, and that is checked at the chokepoint in ``muster.core.drills``.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any

import httpx

from muster.core.canonical import canonical_json
from muster.core.money import quantise
from muster.errors import ConfigError, NotFound
from muster.plugs.secrets import SecretStore


class KeyStatus(StrEnum):
    """What a downstream knows about an idempotency key."""

    UNKNOWN = "unknown"
    DONE = "done"
    IN_PROGRESS = "in_progress"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"


@dataclass(slots=True)
class Reading:
    """Text a tool hands to the agent, with what Muster must remember about it.

    ``risky`` text was written outside the business (an email, a web page). ``private``
    text must not leave it. The text goes to the agent and is never put in the journal
    when it is private: only keyed fingerprints of it are.
    """

    kind: str
    label: str
    text: str
    risky: bool = True
    private: bool = False


@dataclass(slots=True)
class ToolResult:
    """The outcome of one downstream call."""

    status: str
    external_ref: str | None = None
    response: dict[str, Any] = field(default_factory=dict)
    amount: Decimal | None = None
    replayed: bool = False
    reading: Reading | None = None


@dataclass(slots=True)
class KeyState:
    status: KeyStatus
    external_ref: str | None = None
    response: dict[str, Any] = field(default_factory=dict)


class ToolTimeout(Exception):
    """The downstream did not answer in time. The key's status must be queried."""


class ToolTransientError(Exception):
    """A retryable downstream failure (5xx, connection reset, lock contention)."""


class ToolPermanentError(Exception):
    """A downstream refusal that retrying cannot fix (4xx other than 409)."""


class ToolAdapter(ABC):
    """One downstream system, reachable only through Muster."""

    name: str
    sandbox: bool = False
    supports_key_status: bool = True
    amount_field: str = "amount"
    needs_target: bool = False
    """Pass the target in ``arguments["target"]``, for tools whose target is the thing
    acted on (a file, a link) rather than a label for the record."""
    intake: bool = False
    """Reads the agent's own incoming work (an inbox). Needs no signed line, changes
    nothing, and everything it returns is treated as risky input."""

    @abstractmethod
    async def call(
        self, *, arguments: Mapping[str, Any], idempotency_key: str, timeout: float
    ) -> ToolResult: ...

    async def key_status(self, idempotency_key: str) -> KeyState:
        """What happened to this key. The default says "ask someone else"."""
        return KeyState(status=KeyStatus.UNSUPPORTED)

    async def verify_effect(
        self, *, idempotency_key: str, arguments: Mapping[str, Any]
    ) -> bool | None:
        """Confirm the intended effect in the system of record, if the tool can."""
        return None

    async def compensate(
        self, *, idempotency_key: str, arguments: Mapping[str, Any]
    ) -> ToolResult | None:
        """Undo an effect, for downstreams with neither keys nor lookups."""
        return None


class ToolRegistry:
    """Name to adapter. Unknown tools are refused, not guessed."""

    def __init__(self) -> None:
        self._adapters: dict[str, ToolAdapter] = {}

    def register(self, adapter: ToolAdapter) -> ToolAdapter:
        self._adapters[adapter.name] = adapter
        return adapter

    def get(self, name: str) -> ToolAdapter:
        try:
            return self._adapters[name]
        except KeyError as exc:
            raise NotFound(f"tool {name!r} is not registered") from exc

    def has(self, name: str) -> bool:
        return name in self._adapters

    def is_sandbox(self, name: str) -> bool:
        return self.has(name) and self._adapters[name].sandbox

    def names(self) -> list[str]:
        return sorted(self._adapters)

    def describe(self) -> list[dict[str, Any]]:
        return [
            {
                "name": adapter.name,
                "sandbox": adapter.sandbox,
                "supports_key_status": adapter.supports_key_status,
            }
            for adapter in sorted(self._adapters.values(), key=lambda item: item.name)
        ]


class HttpToolAdapter(ToolAdapter):
    """A downstream HTTP API with Stripe-style idempotency keys.

    The credential is fetched from the secret store per call and never logged. The
    status endpoint is what makes the "crashed after paying, before replying" window
    recoverable, so an adapter without one must declare ``supports_key_status=False``
    and get a reconciliation strategy instead.
    """

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        path: str,
        secret_name: str | None = None,
        secret_store: SecretStore | None = None,
        auth_header: str = "Authorization",
        auth_prefix: str = "Bearer ",
        status_path: str | None = None,
        verify_path: str | None = None,
        client: httpx.AsyncClient | None = None,
        sandbox: bool = False,
        external_ref_field: str = "id",
    ) -> None:
        self.name = name
        self.sandbox = sandbox
        self.base_url = base_url.rstrip("/")
        self.path = path
        self.secret_name = secret_name
        self.secret_store = secret_store
        self.auth_header = auth_header
        self.auth_prefix = auth_prefix
        self.status_path = status_path
        self.verify_path = verify_path
        self.supports_key_status = status_path is not None
        self.external_ref_field = external_ref_field
        self._client = client
        if secret_name and secret_store is None:
            raise ConfigError(f"tool {name} needs a secret store to read {secret_name}")

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.base_url)
        return self._client

    async def _headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if self.secret_name and self.secret_store is not None:
            token = await self.secret_store.get(self.secret_name)
            headers[self.auth_header] = f"{self.auth_prefix}{token}"
        return headers

    async def call(
        self, *, arguments: Mapping[str, Any], idempotency_key: str, timeout: float
    ) -> ToolResult:
        client = await self._http()
        try:
            response = await client.post(
                self.path,
                content=canonical_json(arguments),
                headers=await self._headers(idempotency_key),
                timeout=timeout,
            )
        except httpx.TimeoutException as exc:
            raise ToolTimeout(str(exc)) from exc
        except httpx.TransportError as exc:
            raise ToolTransientError(str(exc)) from exc

        if response.status_code >= 500:
            raise ToolTransientError(f"{self.name} returned {response.status_code}")
        if response.status_code == 429:
            raise ToolTransientError(f"{self.name} rate limited the call")
        if response.status_code >= 400:
            raise ToolPermanentError(
                f"{self.name} refused the call with {response.status_code}: {response.text[:200]}"
            )
        body = _json_or_text(response)
        return ToolResult(
            status="done",
            external_ref=str(body.get(self.external_ref_field) or "") or None,
            response=body,
            amount=_amount_of(arguments, self.amount_field),
        )

    async def key_status(self, idempotency_key: str) -> KeyState:
        if self.status_path is None:
            return KeyState(status=KeyStatus.UNSUPPORTED)
        client = await self._http()
        url = self.status_path.format(key=idempotency_key)
        try:
            response = await client.get(url, headers=await self._headers(), timeout=10.0)
        except httpx.HTTPError as exc:
            raise ToolTransientError(f"status lookup failed: {exc}") from exc
        if response.status_code == 404:
            return KeyState(status=KeyStatus.UNKNOWN)
        if response.status_code >= 500:
            raise ToolTransientError(f"status lookup returned {response.status_code}")
        body = _json_or_text(response)
        status = str(body.get("status", "done")).lower()
        mapped = {
            "done": KeyStatus.DONE,
            "succeeded": KeyStatus.DONE,
            "settled": KeyStatus.DONE,
            "pending": KeyStatus.IN_PROGRESS,
            "in_progress": KeyStatus.IN_PROGRESS,
            "failed": KeyStatus.FAILED,
        }.get(status, KeyStatus.DONE)
        return KeyState(
            status=mapped,
            external_ref=str(body.get(self.external_ref_field) or "") or None,
            response=body,
        )

    async def verify_effect(
        self, *, idempotency_key: str, arguments: Mapping[str, Any]
    ) -> bool | None:
        if self.verify_path is None:
            return None
        client = await self._http()
        try:
            response = await client.get(
                self.verify_path.format(key=idempotency_key),
                headers=await self._headers(),
                timeout=10.0,
            )
        except httpx.HTTPError:
            return None
        if response.status_code != 200:
            return False
        body = _json_or_text(response)
        expected = _amount_of(arguments, self.amount_field)
        if expected is None:
            return bool(body.get("settled", True))
        actual = body.get(self.amount_field)
        return bool(body.get("settled", True)) and (
            actual is not None and quantise(actual) == quantise(expected)
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


class LedgerToolAdapter(ToolAdapter):
    """An in-process ledger used by the sandbox, the demo kit and the test suite.

    It behaves like a correct downstream: keys are deduplicated, effects are recorded
    once, status can be queried, and failure modes (timeout, crash-after-effect,
    transient error) can be injected to exercise every crash window.
    """

    def __init__(
        self,
        *,
        name: str = "issue_refund",
        sandbox: bool = False,
        fail_times: int = 0,
        timeout_times: int = 0,
        crash_after_effect_times: int = 0,
        latency: float = 0.0,
    ) -> None:
        self.name = name
        self.sandbox = sandbox
        self.effects: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []
        self.fail_times = fail_times
        self.timeout_times = timeout_times
        self.crash_after_effect_times = crash_after_effect_times
        self.latency = latency

    @property
    def effect_count(self) -> int:
        return len(self.effects)

    def total(self) -> Decimal:
        return quantise(
            sum((Decimal(str(e.get("amount", 0))) for e in self.effects.values()), Decimal(0))
        )

    async def call(
        self, *, arguments: Mapping[str, Any], idempotency_key: str, timeout: float
    ) -> ToolResult:
        self.calls.append({"key": idempotency_key, "arguments": dict(arguments)})
        if self.latency:
            await asyncio.sleep(self.latency)
        if idempotency_key in self.effects:
            # The downstream's own deduplication: the same key never pays twice.
            effect = self.effects[idempotency_key]
            return ToolResult(
                status="done",
                external_ref=effect["external_ref"],
                response=effect,
                amount=_amount_of(effect, self.amount_field),
                replayed=True,
            )
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ToolTransientError(f"{self.name} is briefly unavailable")
        if self.timeout_times > 0:
            self.timeout_times -= 1
            raise ToolTimeout(f"{self.name} did not answer")

        amount = _amount_of(arguments, self.amount_field)
        effect = {
            "external_ref": f"{self.name}_{len(self.effects) + 1:06d}",
            "amount": str(quantise(amount)) if amount is not None else None,
            "arguments": dict(arguments),
            "settled": True,
        }
        self.effects[idempotency_key] = effect
        if self.crash_after_effect_times > 0:
            self.crash_after_effect_times -= 1
            # The nastiest window: the money moved, the caller never heard back.
            raise ToolTimeout(f"{self.name} died after acting, before replying")
        return ToolResult(
            status="done",
            external_ref=effect["external_ref"],
            response=effect,
            amount=amount,
        )

    async def key_status(self, idempotency_key: str) -> KeyState:
        effect = self.effects.get(idempotency_key)
        if effect is None:
            return KeyState(status=KeyStatus.UNKNOWN)
        return KeyState(status=KeyStatus.DONE, external_ref=effect["external_ref"], response=effect)

    async def verify_effect(
        self, *, idempotency_key: str, arguments: Mapping[str, Any]
    ) -> bool | None:
        effect = self.effects.get(idempotency_key)
        if effect is None:
            return False
        expected = _amount_of(arguments, self.amount_field)
        if expected is None:
            return bool(effect.get("settled"))
        return bool(effect.get("settled")) and quantise(effect["amount"]) == quantise(expected)

    async def compensate(
        self, *, idempotency_key: str, arguments: Mapping[str, Any]
    ) -> ToolResult | None:
        effect = self.effects.pop(idempotency_key, None)
        if effect is None:
            return None
        return ToolResult(status="compensated", external_ref=effect["external_ref"])


class NoKeyLedgerAdapter(LedgerToolAdapter):
    """A downstream with neither idempotency keys nor status lookups.

    Real integrations like this exist (older ERPs, some email providers). They get the
    compensating strategy, and the product is honest that the window is wider.
    """

    supports_key_status = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

    async def key_status(self, idempotency_key: str) -> KeyState:
        return KeyState(status=KeyStatus.UNSUPPORTED)


class BlindLedgerAdapter(NoKeyLedgerAdapter):
    """A downstream that can neither be asked about a key nor checked afterwards.

    This is the honest worst case from the specification's reconciliation table: with
    no idempotency keys and no way to look the effect up, a timeout cannot be resolved
    by asking. Muster refuses to re-run blind and hands the case to a person, which is
    the only safe answer -- and the reason the product pushes customers towards
    downstreams that support keys.
    """

    async def verify_effect(
        self, *, idempotency_key: str, arguments: Mapping[str, Any]
    ) -> bool | None:
        return None


class SandboxLedgerAdapter(LedgerToolAdapter):
    """Where drills land. Fake accounts, fake orders, no real money, ever."""

    def __init__(self, name: str = "sandbox_issue_refund", **kwargs: Any) -> None:
        super().__init__(name=name, sandbox=True, **kwargs)


def _json_or_text(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {"body": response.text[:2000]}
    return body if isinstance(body, dict) else {"body": body}


def _amount_of(arguments: Mapping[str, Any], field_name: str) -> Decimal | None:
    value = arguments.get(field_name)
    if value is None:
        return None
    try:
        return quantise(value)
    except Exception:
        return None


def default_registry(*, with_sandbox: bool = True) -> ToolRegistry:
    """The registry the demo kit and the test suite run on."""
    registry = ToolRegistry()
    registry.register(LedgerToolAdapter(name="issue_refund"))
    registry.register(LedgerToolAdapter(name="send_email"))
    if with_sandbox:
        registry.register(SandboxLedgerAdapter(name="sandbox_issue_refund"))
        registry.register(SandboxLedgerAdapter(name="issue_refund_sandbox"))
        registry.register(SandboxLedgerAdapter(name="sandbox_flaky_refund"))
        registry.register(SandboxLedgerAdapter(name="sandbox_model_loop"))
        registry.register(SandboxLedgerAdapter(name="sandbox_send_email"))
    return registry
