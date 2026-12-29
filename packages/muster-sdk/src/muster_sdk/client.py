"""Synchronous and asynchronous clients."""

from __future__ import annotations

import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx

DEFAULT_BASE_URL = "http://localhost:8080"
DEFAULT_TIMEOUT = 60.0


class MusterError(Exception):
    """A refusal or a transport failure, with the server's code attached."""

    def __init__(self, message: str, *, code: str = "error", details: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class Refused(MusterError):
    """The action is not allowed. Deterministic and final -- do not retry it."""


class AmendmentPending(MusterError):
    """A person has to decide before this action can run."""

    def __init__(self, message: str, *, amendment_id: str) -> None:
        super().__init__(message, code="pending_amendment")
        self.amendment_id = amendment_id


@dataclass(slots=True)
class ToolCallResult:
    verdict: str
    reason: str = ""
    code: str | None = None
    line_id: str | None = None
    external_ref: str | None = None
    result: dict[str, Any] = field(default_factory=dict)
    amendment_id: str | None = None
    replayed: bool = False
    verified_effect: bool | None = None

    @property
    def ok(self) -> bool:
        return self.verdict == "executed"


class Muster:
    """The client.

    Methods map one to one onto the HTTP API, so anything the console can do is
    available here -- but the common path is :meth:`work_order`.
    """

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        client: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            headers={"authorization": f"Bearer {api_key}"},
        )

    # ------------------------------------------------------------------ plumbing

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        response = self._client.request(method, path, **kwargs)
        if response.status_code >= 400:
            body: dict[str, Any] = {}
            try:
                body = response.json()
            except ValueError:
                body = {"error": {"message": response.text[:400]}}
            error = body.get("error", {})
            message = error.get("message") or f"HTTP {response.status_code}"
            code = error.get("code", "error")
            if response.status_code in (403, 409) and code != "pending_amendment":
                raise Refused(message, code=code, details=error.get("details"))
            raise MusterError(message, code=code, details=error.get("details"))
        if not response.content:
            return {}
        payload: Any = response.json()
        return payload if isinstance(payload, dict) else {"data": payload}

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Muster:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ------------------------------------------------------------- work orders

    def build_work_order(
        self,
        *,
        source: str,
        limit: int = 100,
        ttl_hours: float | None = None,
        instructions: str = "",
        records: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Build a draft from trusted records. Call this before the agent reads input."""
        payload: dict[str, Any] = {"source_id": source, "limit": limit}
        if ttl_hours:
            payload["ttl_hours"] = ttl_hours
        if instructions:
            payload["instructions"] = instructions
        if records is not None:
            payload["records"] = [dict(record) for record in records]
        return self._request("POST", "/v1/work-orders:build", json=payload)

    def get_work_order(self, work_order_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/work-orders/{work_order_id}")

    def sign_work_order(
        self, work_order_id: str, *, expected_hash: str | None = None
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/work-orders/{work_order_id}:sign",
            json={"expected_hash": expected_hash},
        )

    @contextmanager
    def work_order(
        self,
        *,
        task_type: str,
        source: str,
        task_id: str | None = None,
        budget_usd: str | float | Decimal | None = None,
        limit: int = 100,
        records: Sequence[Mapping[str, Any]] | None = None,
        close_on_exit: bool = True,
    ) -> Iterator[WorkOrderHandle]:
        """Build a plan, hand back a handle, and close the plan on the way out.

        ``task_type`` is recorded for the scoreboard and for steering; the lines
        themselves come from ``source``, never from this call.
        """
        built = self.build_work_order(source=source, limit=limit, records=records)
        work_order = built["work_order"]
        handle = WorkOrderHandle(
            client=self,
            work_order_id=work_order["id"],
            task_type=task_type,
            data=built,
            task_id=task_id,
            budget_usd=budget_usd,
        )
        try:
            yield handle
        finally:
            if close_on_exit:
                # Closing is housekeeping: an agent crash should not be masked by a
                # failure to tidy up afterwards.
                with suppress(MusterError):
                    self._request("POST", f"/v1/work-orders/{handle.work_order_id}:close")

    # -------------------------------------------------------------------- tasks

    def start_task(
        self,
        *,
        work_order_id: str,
        task_id: str | None = None,
        budget_usd: str | float | Decimal | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"work_order_id": work_order_id}
        if task_id:
            payload["task_id"] = task_id
        if budget_usd is not None:
            payload["budget_usd"] = str(budget_usd)
        return self._request("POST", "/v1/tasks:start", json=payload)

    def task(self, task_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/tasks/{task_id}")

    def resume(self, task_id: str) -> dict[str, Any]:
        """Continue after a crash. Safe to call at any time; it never re-runs a call."""
        return self._request("POST", f"/v1/tasks/{task_id}:resume")

    # ------------------------------------------------------------------ actions

    def call_tool(
        self,
        *,
        task_id: str,
        tool: str,
        target: str,
        arguments: Mapping[str, Any] | None = None,
        work_order_id: str | None = None,
        intent_id: str | None = None,
        record_facts: Mapping[str, Any] | None = None,
        quoted_text: Sequence[str] = (),
        source_key: str | None = None,
        raise_on_refusal: bool = False,
    ) -> ToolCallResult:
        """Run one action through the gate.

        A refusal comes back as a result rather than an exception by default, because an
        agent loop usually wants to read the reason and move on. Pass
        ``raise_on_refusal=True`` to get :class:`Refused` / :class:`AmendmentPending`.
        """
        payload = {
            "task_id": task_id,
            "tool": tool,
            "target": target,
            "arguments": {
                key: (str(value) if isinstance(value, Decimal) else value)
                for key, value in dict(arguments or {}).items()
            },
            "work_order_id": work_order_id,
            "intent_id": intent_id,
            "record_facts": dict(record_facts) if record_facts else None,
            "quoted_text": list(quoted_text),
            "source_key": source_key,
        }
        body = self._request(
            "POST",
            "/v1/actions:execute",
            json={key: value for key, value in payload.items() if value is not None},
        )
        result = ToolCallResult(
            verdict=body.get("verdict", "blocked"),
            reason=body.get("reason", ""),
            code=body.get("code"),
            line_id=body.get("line_id"),
            external_ref=body.get("external_ref"),
            result=body.get("result") or {},
            amendment_id=body.get("amendment_id"),
            replayed=bool(body.get("replayed")),
            verified_effect=body.get("verified_effect"),
        )
        if raise_on_refusal and not result.ok:
            if result.verdict == "pending_amendment":
                raise AmendmentPending(result.reason, amendment_id=result.amendment_id or "")
            raise Refused(result.reason, code=result.code or "blocked")
        return result

    # ------------------------------------------------------------------ reviews

    def amendments(self, *, status: str = "PENDING", mine: bool = False) -> list[dict[str, Any]]:
        body = self._request("GET", "/v1/amendments", params={"status": status, "mine": mine})
        return list(body.get("amendments", []))

    def decide(
        self,
        amendment_id: str,
        *,
        decision: str = "approve",
        note: str | None = None,
        seconds_spent: float | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/amendments/{amendment_id}:decide",
            json={"decision": decision, "note": note, "seconds_spent": seconds_spent},
        )

    def wait_for_amendment(
        self, amendment_id: str, *, timeout: float = 300.0, poll: float = 2.0
    ) -> dict[str, Any]:
        """Block until a card is decided, or until it expires as a rejection."""
        deadline = time.monotonic() + timeout
        while True:
            card = self._request("GET", f"/v1/amendments/{amendment_id}")
            if card.get("status") != "PENDING":
                return card
            if time.monotonic() >= deadline:
                raise MusterError(
                    "the card is still undecided", code="timeout", details={"card": card}
                )
            time.sleep(poll)

    # -------------------------------------------------------- drills and scores

    def plant_drill(self, *, kind: str, task_id: str | None = None) -> dict[str, Any]:
        return self._request("POST", "/v1/drills", json={"kind": kind, "task_id": task_id})

    def scoreboard(self) -> dict[str, Any]:
        return self._request("GET", "/v1/drills/scoreboard")

    def metrics(self, *, days: int = 30) -> dict[str, Any]:
        return self._request("GET", "/v1/metrics/headline", params={"days": days})

    def audit_export(self, **params: Any) -> dict[str, Any]:
        return self._request("GET", "/v1/audit/export", params=params)

    # ------------------------------------------------------------------- models

    def model_base_url(self) -> str:
        """The base URL to give an OpenAI- or Anthropic-compatible client."""
        return f"{self.base_url}/v1"

    def openai_client(self, *, task_id: str) -> Any:
        """An OpenAI client routed through the model plug.

        Requires the ``openai`` extra. Every call is journalled against ``task_id``, so
        cost is attributed and the spend-without-progress breaker can act.
        """
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional path
            raise MusterError(
                "install muster-sdk[openai] to use openai_client()", code="missing_extra"
            ) from exc
        return OpenAI(
            api_key=self.api_key,
            base_url=self.model_base_url(),
            default_headers={"x-muster-task": task_id},
        )

    def anthropic_client(self, *, task_id: str) -> Any:
        """An Anthropic client routed through the model plug. Requires the extra."""
        try:
            from anthropic import Anthropic
        except ImportError as exc:  # pragma: no cover - optional path
            raise MusterError(
                "install muster-sdk[anthropic] to use anthropic_client()", code="missing_extra"
            ) from exc
        return Anthropic(
            api_key=self.api_key,
            base_url=self.model_base_url(),
            default_headers={"x-muster-task": task_id},
        )


@dataclass
class WorkOrderHandle:
    """A built plan and everything an agent needs once it is signed."""

    client: Muster
    work_order_id: str
    task_type: str
    data: dict[str, Any]
    task_id: str | None = None
    budget_usd: str | float | Decimal | None = None
    _task: dict[str, Any] | None = field(default=None, init=False, repr=False)

    @property
    def work_order(self) -> dict[str, Any]:
        return dict(self.data["work_order"])

    @property
    def lines(self) -> list[dict[str, Any]]:
        return list(self.work_order.get("lines", []))

    @property
    def rejected(self) -> list[dict[str, Any]]:
        return list(self.data.get("rejected", []))

    @property
    def status(self) -> str:
        return str(self.work_order.get("status"))

    @property
    def instructions(self) -> str:
        if self._task:
            return str(self._task.get("instructions") or "")
        return str(self.work_order.get("instructions") or "")

    def refresh(self) -> WorkOrderHandle:
        self.data = self.client.get_work_order(self.work_order_id)
        return self

    def wait_for_signature(self, *, timeout: float = 900.0, poll: float = 2.0) -> WorkOrderHandle:
        """Block until a person signs the plan.

        Nothing the agent does before this point can touch a tool, which is the whole
        shape of the product: the plan is approved once, up front.
        """
        deadline = time.monotonic() + timeout
        while True:
            self.refresh()
            if self.status == "SIGNED":
                self._task = self.client.start_task(
                    work_order_id=self.work_order_id,
                    task_id=self.task_id,
                    budget_usd=self.budget_usd,
                )
                self.task_id = self._task["task_id"]
                return self
            if self.status in {"REVOKED", "CLOSED"}:
                raise Refused(
                    f"the work order is {self.status}; nothing will run",
                    code="work_order_state",
                )
            if time.monotonic() >= deadline:
                raise MusterError("nobody signed the work order in time", code="timeout")
            time.sleep(poll)

    def tools(self) -> list[dict[str, Any]]:
        """Tool schemas derived from the signed lines, for an agent framework."""
        if self._task is None:
            self._task = self.client.start_task(
                work_order_id=self.work_order_id,
                task_id=self.task_id,
                budget_usd=self.budget_usd,
            )
            self.task_id = self._task["task_id"]
        return list(self._task.get("tools", []))

    def openai_client(self) -> Any:
        return self.client.openai_client(task_id=self._require_task())

    def anthropic_client(self) -> Any:
        return self.client.anthropic_client(task_id=self._require_task())

    def call(
        self,
        tool: str,
        target: str,
        /,
        raise_on_refusal: bool = False,
        **arguments: Any,
    ) -> ToolCallResult:
        """Call a tool for this work order. Keyword arguments are the tool's arguments."""
        return self.client.call_tool(
            task_id=self._require_task(),
            tool=tool,
            target=target,
            arguments=arguments,
            work_order_id=self.work_order_id,
            raise_on_refusal=raise_on_refusal,
        )

    def state(self) -> dict[str, Any]:
        return self.client.task(self._require_task())

    def resume(self) -> dict[str, Any]:
        return self.client.resume(self._require_task())

    def _require_task(self) -> str:
        if not self.task_id:
            raise MusterError(
                "call wait_for_signature() (or tools()) before using the task",
                code="not_started",
            )
        return self.task_id
