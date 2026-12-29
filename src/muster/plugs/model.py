"""The model plug: the only path from an agent to a model.

It is an OpenAI-compatible and Anthropic-Messages-compatible proxy, so integrating is
two settings -- a base URL and a key -- and the agent holds no provider credential.
Sitting on that path lets Muster do four things nothing downstream of it can:

* log the context, tokens and cost of every call against the task;
* enforce the spend-without-progress breaker before a looping agent burns a budget;
* replay finished steps from cache, so a resumed task costs nothing to catch up;
* record the drill-relevant fact that a model was asked at all.

Prices are per million tokens and configurable per workspace; the defaults below are
the published Anthropic API rates. Cached input reads are billed at a tenth of input.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx

from muster.clock import SYSTEM_CLOCK, Clock
from muster.config import Settings, get_settings
from muster.core.cost import BreakerPolicy, BreakerState, CostPolicy, ModelPrice, check_breaker
from muster.core.money import micro
from muster.errors import BreakerTripped, ConfigError, Undecidable
from muster.journal.chain import EntryType
from muster.journal.db import Database
from muster.journal.repo import JournalRepo, ReplayCacheRepo, TaskRepo
from muster.leases import Leases, task_lease_key
from muster.logging import get_logger
from muster.telemetry import BREAKER_TRIPS
from muster.webhooks.emitter import EventEmitter, WebhookEvent

logger = get_logger(__name__)

# Published Anthropic API list prices, per million tokens.
DEFAULT_PRICES: dict[str, ModelPrice] = {
    "claude-opus-5": ModelPrice(
        input_per_mtok=Decimal("5.00"),
        output_per_mtok=Decimal("25.00"),
        cached_input_per_mtok=Decimal("0.50"),
    ),
    "claude-opus-4-8": ModelPrice(
        input_per_mtok=Decimal("5.00"),
        output_per_mtok=Decimal("25.00"),
        cached_input_per_mtok=Decimal("0.50"),
    ),
    "claude-sonnet-5": ModelPrice(
        input_per_mtok=Decimal("3.00"),
        output_per_mtok=Decimal("15.00"),
        cached_input_per_mtok=Decimal("0.30"),
    ),
    "claude-haiku-4-5": ModelPrice(
        input_per_mtok=Decimal("1.00"),
        output_per_mtok=Decimal("5.00"),
        cached_input_per_mtok=Decimal("0.10"),
    ),
    "claude-fable-5": ModelPrice(
        input_per_mtok=Decimal("10.00"),
        output_per_mtok=Decimal("50.00"),
        cached_input_per_mtok=Decimal("1.00"),
    ),
}

DEFAULT_MODEL = "claude-opus-5"


@dataclass(slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(slots=True)
class ModelCall:
    """One normalised request, whichever wire format it arrived in."""

    model: str
    messages: list[dict[str, Any]]
    system: str | None = None
    max_tokens: int = 1024
    tools: list[dict[str, Any]] = field(default_factory=list)
    temperature: float | None = None
    stream: bool = False
    wire: str = "openai"
    extra: dict[str, Any] = field(default_factory=dict)

    def cache_payload(self) -> dict[str, Any]:
        """What makes two calls "the same step" for replay purposes."""
        return {
            "model": self.model,
            "system": self.system,
            "messages": self.messages,
            "tools": self.tools,
            "max_tokens": self.max_tokens,
            "wire": self.wire,
            "temperature": self.temperature,
            "extra": self.extra,
        }


@dataclass(slots=True)
class ModelReply:
    text: str
    usage: Usage
    raw: dict[str, Any] = field(default_factory=dict)
    model: str = DEFAULT_MODEL
    stop_reason: str = "end_turn"
    tool_calls: list[dict[str, Any]] = field(default_factory=list)


class ModelProvider:
    """Where completions actually come from."""

    name = "provider"

    async def complete(self, call: ModelCall) -> ModelReply:  # pragma: no cover - interface
        raise NotImplementedError

    async def aclose(self) -> None:
        return None


class EchoProvider(ModelProvider):
    """A deterministic provider for development, demos and the evaluation harness.

    It never reaches a network, so the test suite and the attack corpus run offline and
    reproducibly. It also makes the plug's own behaviour -- costing, caching, the
    breaker -- testable without mocking an upstream.
    """

    name = "echo"

    def __init__(self, *, tokens_per_call: int = 64, reply: str | None = None) -> None:
        self.tokens_per_call = tokens_per_call
        self.reply = reply
        self.calls: list[ModelCall] = []

    async def complete(self, call: ModelCall) -> ModelReply:
        self.calls.append(call)
        last_user = next(
            (
                _content_text(message.get("content"))
                for message in reversed(call.messages)
                if message.get("role") == "user"
            ),
            "",
        )
        text = self.reply if self.reply is not None else f"ack: {last_user[:200]}"
        prompt_chars = sum(len(_content_text(m.get("content"))) for m in call.messages)
        return ModelReply(
            text=text,
            usage=Usage(
                input_tokens=max(prompt_chars // 4, 1),
                output_tokens=max(len(text) // 4, 1),
            ),
            model=call.model,
        )


class LiteLLMProvider(ModelProvider):
    """Any provider LiteLLM supports, which is the spec's model-access choice."""

    name = "litellm"

    def __init__(self, *, api_key: str | None = None, extra: Mapping[str, Any] | None = None):
        try:
            import litellm
        except ImportError as exc:  # pragma: no cover - optional extra
            raise ConfigError(
                "the litellm extra is not installed: pip install 'muster[litellm]'"
            ) from exc
        self._litellm = litellm
        self.api_key = api_key
        self.extra = dict(extra or {})

    async def complete(self, call: ModelCall) -> ModelReply:
        messages = list(call.messages)
        if call.system:
            messages = [{"role": "system", "content": call.system}, *messages]
        response = await self._litellm.acompletion(
            model=call.model,
            messages=messages,
            max_tokens=call.max_tokens,
            temperature=call.temperature,
            api_key=self.api_key,
            **self.extra,
        )
        data = response.model_dump() if hasattr(response, "model_dump") else dict(response)
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        usage = data.get("usage") or {}
        return ModelReply(
            text=str(message.get("content") or ""),
            usage=Usage(
                input_tokens=int(usage.get("prompt_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
            ),
            raw=data,
            model=str(data.get("model") or call.model),
            stop_reason=str(choice.get("finish_reason") or "end_turn"),
            tool_calls=list(message.get("tool_calls") or []),
        )


class PassthroughProvider(ModelProvider):
    """Forward to an upstream that speaks either wire format, unchanged.

    The agent's credential never leaves Muster: the upstream key is read from the data
    plane's own configuration, and the agent authenticates to Muster instead.
    """

    name = "passthrough"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        client: httpx.AsyncClient | None = None,
        timeout: float = 120.0,
        fallback: PassthroughProvider | None = None,
    ) -> None:
        if not base_url:
            raise ConfigError("the passthrough provider needs MUSTER_MODEL_UPSTREAM_BASE_URL")
        self.fallback = fallback
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self._client = client

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout)
        return self._client

    async def complete(self, call: ModelCall) -> ModelReply:
        for attempt in range(3):
            delay = 0.25 * 2**attempt
            try:
                return await self._complete_once(call)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status not in {429, 502, 503, 504}:
                    raise Undecidable("model upstream rejected request", status=status) from None
                retry = exc.response.headers.get("retry-after")
                if retry:
                    if not retry.isdecimal() or len(retry) > 2 or int(retry) > 5:
                        break
                    delay = max(delay, float(retry))
            except (httpx.ConnectError, httpx.ConnectTimeout):
                pass
            except (httpx.TransportError, ValueError, TypeError, AttributeError):
                # A read timeout can follow a billable completion. Avoid replay.
                raise Undecidable("model upstream response unavailable") from None
            if attempt < 2:
                await asyncio.sleep(delay)
        if self.fallback:
            return await self.fallback.complete(call)
        raise Undecidable("model upstream temporarily unavailable")

    async def _complete_once(self, call: ModelCall) -> ModelReply:
        client = await self._http()
        if call.wire == "anthropic":
            payload: dict[str, Any] = {
                "model": call.model,
                "max_tokens": call.max_tokens,
                "messages": call.messages,
            }
            if call.system:
                payload["system"] = call.system
            if call.tools:
                payload["tools"] = call.tools
            if call.temperature is not None:
                payload["temperature"] = call.temperature
            payload.update(call.extra)
            headers = {
                "content-type": "application/json",
                "anthropic-version": "2023-06-01",
            }
            if self.api_key:
                headers["x-api-key"] = self.api_key
            response = await client.post("/v1/messages", json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data.get("content"), list) or not data["content"]:
                raise Undecidable("invalid model upstream response")
            usage = data.get("usage") or {}
            text = "".join(
                block.get("text", "")
                for block in data.get("content", [])
                if block.get("type") == "text"
            )
            return ModelReply(
                text=text,
                usage=Usage(
                    input_tokens=int(usage.get("input_tokens") or 0),
                    output_tokens=int(usage.get("output_tokens") or 0),
                    cached_tokens=int(usage.get("cache_read_input_tokens") or 0),
                ),
                raw=data,
                model=str(data.get("model") or call.model),
                stop_reason=str(data.get("stop_reason") or "end_turn"),
                tool_calls=[
                    block for block in data.get("content", []) if block.get("type") == "tool_use"
                ],
            )

        messages = list(call.messages)
        if call.system:
            messages = [{"role": "system", "content": call.system}, *messages]
        payload = {"model": call.model, "messages": messages, "max_tokens": call.max_tokens}
        if call.tools:
            payload["tools"] = call.tools
        if call.temperature is not None:
            payload["temperature"] = call.temperature
        payload.update(call.extra)
        headers = {"content-type": "application/json"}
        if self.api_key:
            headers["authorization"] = f"Bearer {self.api_key}"
        response = await client.post("/v1/chat/completions", json=payload, headers=headers)
        response.raise_for_status()
        data = response.json()
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise Undecidable("invalid model upstream response")
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict) or not any(
            field in message for field in ("content", "tool_calls", "refusal", "function_call")
        ):
            raise Undecidable("invalid model upstream response")
        usage = data.get("usage") or {}
        return ModelReply(
            text=str(message.get("content") or ""),
            usage=Usage(
                input_tokens=int(usage.get("prompt_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
                cached_tokens=int(
                    (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
                ),
            ),
            raw=data,
            model=str(data.get("model") or call.model),
            stop_reason=str(choice.get("finish_reason") or "end_turn"),
            tool_calls=list(message.get("tool_calls") or []),
        )

    async def aclose(self) -> None:
        if self.fallback:
            await self.fallback.aclose()
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def build_provider(settings: Settings | None = None) -> ModelProvider:
    settings = settings or get_settings()
    if settings.model_provider == "litellm":
        key = (
            settings.model_upstream_api_key.get_secret_value()
            if settings.model_upstream_api_key
            else None
        )
        return LiteLLMProvider(api_key=key)
    if settings.model_provider == "passthrough":
        return PassthroughProvider(
            base_url=settings.model_upstream_base_url or "",
            fallback=PassthroughProvider(
                base_url=settings.model_fallback_base_url,
                api_key=settings.model_fallback_api_key.get_secret_value()
                if settings.model_fallback_api_key
                else None,
            )
            if settings.model_fallback_base_url
            else None,
            api_key=(
                settings.model_upstream_api_key.get_secret_value()
                if settings.model_upstream_api_key
                else None
            ),
        )
    return EchoProvider()


@dataclass(slots=True)
class PlugResult:
    reply: ModelReply
    cost_usd: Decimal
    replayed: bool = False
    saved_usd: Decimal = Decimal(0)
    latency_ms: int = 0


class ModelPlug:
    """Costs, caches, journals and breaks. Never decides whether an action may run."""

    def __init__(
        self,
        *,
        database: Database,
        provider: ModelProvider | None = None,
        leases: Leases | None = None,
        cost_policy: CostPolicy | None = None,
        breaker_policy: BreakerPolicy | None = None,
        settings: Settings | None = None,
        clock: Clock = SYSTEM_CLOCK,
    ) -> None:
        self.settings = settings or get_settings()
        self.database = database
        self.provider = provider or build_provider(self.settings)
        self.leases = leases or Leases()
        self.cost_policy = cost_policy or CostPolicy(
            loaded_wage_per_hour=self.settings.loaded_wage_per_hour,
            prices=DEFAULT_PRICES,
            default_price=DEFAULT_PRICES[DEFAULT_MODEL],
        )
        self.breaker_policy = breaker_policy or BreakerPolicy(
            idle_cycles=self.settings.breaker_idle_cycles,
            budget_fraction=self.settings.breaker_budget_fraction,
        )
        self.clock = clock

    async def complete(
        self,
        *,
        workspace_id: str,
        task_id: str,
        call: ModelCall,
        actor_id: str = "agent",
    ) -> PlugResult:
        """One model call, costed, journalled and subject to the breaker."""
        # Serialize the breaker check, provider call and spend update for a task.
        async with self.leases.hold(task_lease_key(workspace_id, task_id), wait=10):
            return await self._complete(workspace_id, task_id, call, actor_id)

    async def _complete(
        self, workspace_id: str, task_id: str, call: ModelCall, actor_id: str
    ) -> PlugResult:
        started = time.monotonic()

        async with self.database.session(workspace_id) as session:
            tasks = TaskRepo(session, workspace_id)
            task = await tasks.ensure(task_id)
            if task.status == "TRIPPED":
                raise BreakerTripped(
                    f"task {task_id} is stopped: {task.tripped_reason}", task_id=task_id
                )
            budget = task.budget_usd

        if self.settings.replay_cache_enabled:
            # Preserve JSON number/string distinctions for sampling and tool schemas.
            cache_key = ReplayCacheRepo.key_for(
                {
                    "task": task_id,
                    "provider": self.provider.name,
                    "endpoint": getattr(self.provider, "base_url", None),
                    "request": json.dumps(call.cache_payload(), sort_keys=True, allow_nan=False),
                }
            )
            async with self.database.session(workspace_id) as session:
                cache = ReplayCacheRepo(session, workspace_id)
                hit = await cache.get(cache_key, now=self.clock.now())
                if hit is not None:
                    await cache.record_hit(hit)
                    reply = _reply_from_cache(hit.response, call)
                    await JournalRepo(session, workspace_id).append(
                        task_id=task_id,
                        entry_type=EntryType.REPLAYED,
                        payload={
                            "model": call.model,
                            "cache_key": cache_key,
                            "saved_usd": str(hit.cost_usd),
                        },
                        actor_id=actor_id,
                    )
                    return PlugResult(
                        reply=reply,
                        cost_usd=Decimal(0),
                        replayed=True,
                        saved_usd=micro(hit.cost_usd or Decimal(0)),
                        latency_ms=int((time.monotonic() - started) * 1000),
                    )

        reply = await self.provider.complete(call)
        cost = self.cost_policy.model_cost(
            reply.model or call.model,
            input_tokens=reply.usage.input_tokens,
            output_tokens=reply.usage.output_tokens,
            cached_tokens=reply.usage.cached_tokens,
        )
        latency_ms = int((time.monotonic() - started) * 1000)

        async with self.database.session(workspace_id) as session:
            journal = JournalRepo(session, workspace_id)
            tasks = TaskRepo(session, workspace_id)
            task = await tasks.record_model_spend(task_id, cost)
            await journal.append(
                task_id=task_id,
                entry_type=EntryType.MODEL_CALL,
                payload={
                    "model": reply.model or call.model,
                    "input_tokens": reply.usage.input_tokens,
                    "output_tokens": reply.usage.output_tokens,
                    "cached_tokens": reply.usage.cached_tokens,
                    "stop_reason": reply.stop_reason,
                    "latency_ms": latency_ms,
                    "messages": len(call.messages),
                    "tool_calls": len(reply.tool_calls),
                },
                cost_usd=cost,
                actor_id=actor_id,
            )
            if self.settings.replay_cache_enabled:
                await ReplayCacheRepo(session, workspace_id).put(
                    cache_key=cache_key,
                    task_id=task_id,
                    model=reply.model or call.model,
                    response=_reply_to_cache(reply),
                    cost_usd=cost,
                    ttl=self.settings.replay_cache_ttl,
                    now=self.clock.now(),
                )

            verdict = check_breaker(
                state=BreakerState(
                    cycles_since_line=task.cycles_since_line,
                    spend_since_line=task.spend_since_line_usd or Decimal(0),
                    total_spend=task.spend_usd or Decimal(0),
                ),
                policy=self.breaker_policy.model_copy(update={"task_budget": budget}),
            )
            if verdict.tripped:
                await tasks.trip(task_id, verdict.reason)
                await journal.append(
                    task_id=task_id,
                    entry_type=EntryType.BREAKER_TRIPPED,
                    payload={
                        "reason": verdict.reason,
                        "money_stopped": str(verdict.money_stopped),
                    },
                    actor_id=actor_id,
                )
                await EventEmitter(session, workspace_id, clock=self.clock).emit(
                    WebhookEvent.TASK_TRIPPED,
                    {
                        "task_id": task_id,
                        "reason": verdict.reason,
                        "money_stopped": str(verdict.money_stopped),
                    },
                )
                BREAKER_TRIPS.inc()
                logger.warning("task tripped", task_id=task_id, reason=verdict.reason)

        return PlugResult(
            reply=reply,
            cost_usd=cost,
            replayed=False,
            latency_ms=latency_ms,
        )

    async def aclose(self) -> None:
        await self.provider.aclose()


def from_openai_request(body: Mapping[str, Any]) -> ModelCall:
    """Parse an OpenAI ``/v1/chat/completions`` body."""
    messages = [dict(message) for message in body.get("messages") or []]
    system = None
    if messages and messages[0].get("role") == "system":
        system = _content_text(messages[0].get("content"))
        messages = messages[1:]
    known = {"model", "messages", "max_tokens", "tools", "temperature", "stream"}
    return ModelCall(
        model=str(body.get("model") or DEFAULT_MODEL),
        messages=messages,
        system=system,
        max_tokens=int(body.get("max_tokens") or 1024),
        tools=[dict(tool) for tool in body.get("tools") or []],
        temperature=body.get("temperature"),
        stream=bool(body.get("stream")),
        wire="openai",
        extra={key: value for key, value in body.items() if key not in known},
    )


def from_anthropic_request(body: Mapping[str, Any]) -> ModelCall:
    """Parse an Anthropic ``/v1/messages`` body."""
    system = body.get("system")
    if isinstance(system, list):
        system = "".join(_content_text(block) for block in system)
    known = {"model", "messages", "max_tokens", "tools", "temperature", "stream", "system"}
    return ModelCall(
        model=str(body.get("model") or DEFAULT_MODEL),
        messages=[dict(message) for message in body.get("messages") or []],
        system=str(system) if system else None,
        max_tokens=int(body.get("max_tokens") or 1024),
        tools=[dict(tool) for tool in body.get("tools") or []],
        temperature=body.get("temperature"),
        stream=bool(body.get("stream")),
        wire="anthropic",
        extra={key: value for key, value in body.items() if key not in known},
    )


def to_openai_response(reply: ModelReply, *, request_id: str) -> dict[str, Any]:
    return {
        "id": request_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": reply.model,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": reply.text,
                    **({"tool_calls": reply.tool_calls} if reply.tool_calls else {}),
                },
                "finish_reason": reply.stop_reason,
            }
        ],
        "usage": {
            "prompt_tokens": reply.usage.input_tokens,
            "completion_tokens": reply.usage.output_tokens,
            "total_tokens": reply.usage.total,
        },
    }


def openai_stream_chunks(reply: ModelReply, *, request_id: str) -> list[dict[str, Any]]:
    """Server-sent chunks for an OpenAI client that asked to stream.

    The reply is computed in full before the first chunk leaves, because the plug has to
    cost the call and apply the spend-without-progress breaker before anything reaches
    the agent. So this is buffer-then-stream, not true token streaming: a streaming
    client works unchanged, and nothing is returned that the gate has not accounted for.
    Time to first token is the honest cost of sitting on the decision path.
    """
    created = int(time.time())
    base = {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": reply.model,
    }
    chunks: list[dict[str, Any]] = [
        {**base, "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}
    ]
    for piece in _split_for_stream(reply.text):
        chunks.append(
            {**base, "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]}
        )
    if reply.tool_calls:
        chunks.append(
            {
                **base,
                "choices": [
                    {"index": 0, "delta": {"tool_calls": reply.tool_calls}, "finish_reason": None}
                ],
            }
        )
    chunks.append(
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": reply.stop_reason}]}
    )
    return chunks


def anthropic_stream_events(
    reply: ModelReply, *, request_id: str
) -> list[tuple[str, dict[str, Any]]]:
    """The Anthropic Messages event sequence, from an already-complete reply."""
    events: list[tuple[str, dict[str, Any]]] = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": request_id,
                    "type": "message",
                    "role": "assistant",
                    "model": reply.model,
                    "content": [],
                    "stop_reason": None,
                    "usage": {
                        "input_tokens": reply.usage.input_tokens,
                        "output_tokens": 0,
                    },
                },
            },
        ),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
    ]
    for piece in _split_for_stream(reply.text):
        events.append(
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": piece},
                },
            )
        )
    events.append(("content_block_stop", {"type": "content_block_stop", "index": 0}))
    events.append(
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": reply.stop_reason},
                "usage": {"output_tokens": reply.usage.output_tokens},
            },
        )
    )
    events.append(("message_stop", {"type": "message_stop"}))
    return events


def _split_for_stream(text: str, size: int = 24) -> list[str]:
    if not text:
        return []
    return [text[index : index + size] for index in range(0, len(text), size)]


def to_anthropic_response(reply: ModelReply, *, request_id: str) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "text", "text": reply.text}]
    content.extend(reply.tool_calls)
    return {
        "id": request_id,
        "type": "message",
        "role": "assistant",
        "model": reply.model,
        "content": content,
        "stop_reason": reply.stop_reason,
        "usage": {
            "input_tokens": reply.usage.input_tokens,
            "output_tokens": reply.usage.output_tokens,
            "cache_read_input_tokens": reply.usage.cached_tokens,
        },
    }


def _content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, Mapping):
        return str(content.get("text") or "")
    if isinstance(content, list):
        return "".join(_content_text(item) for item in content)
    return str(content)


def _reply_to_cache(reply: ModelReply) -> dict[str, Any]:
    return {
        "text": reply.text,
        "model": reply.model,
        "stop_reason": reply.stop_reason,
        "tool_calls": reply.tool_calls,
        "usage": {
            "input_tokens": reply.usage.input_tokens,
            "output_tokens": reply.usage.output_tokens,
            "cached_tokens": reply.usage.cached_tokens,
        },
    }


def _reply_from_cache(data: Mapping[str, Any], call: ModelCall) -> ModelReply:
    usage = data.get("usage") or {}
    return ModelReply(
        text=str(data.get("text") or ""),
        usage=Usage(
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            cached_tokens=int(usage.get("cached_tokens") or 0),
        ),
        raw={"replayed": True},
        model=str(data.get("model") or call.model),
        stop_reason=str(data.get("stop_reason") or "end_turn"),
        tool_calls=list(data.get("tool_calls") or []),
    )


__all__ = [
    "DEFAULT_PRICES",
    "EchoProvider",
    "LiteLLMProvider",
    "ModelCall",
    "ModelPlug",
    "ModelProvider",
    "ModelReply",
    "PassthroughProvider",
    "PlugResult",
    "anthropic_stream_events",
    "from_anthropic_request",
    "from_openai_request",
    "openai_stream_chunks",
    "to_anthropic_response",
    "to_openai_response",
]
