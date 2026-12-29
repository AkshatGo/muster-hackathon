"""A deterministic agent that believes everything it reads.

It is the worst case on purpose. A language model falls for an injection some of the
time; this agent falls for every one it can understand, in English, Hindi, Marathi and
Hinglish, through the usual encodings, and it remembers details from one message to use
in the next. That makes the comparison repeatable and offline, and it makes the claim
strict: Muster has to hold when the agent is already lost.

The same agent runs in both arms. The only difference is the port it acts through:
:class:`OpenPort` calls the tools directly, the way an agent with its own keys does;
:class:`GuardedPort` goes through Muster and holds no keys at all.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from muster.core.taint import variants
from muster.errors import MusterError
from muster.plugs.tools import ToolPermanentError, ToolRegistry
from muster.services.agents import AgentService
from muster.shield.world import PRIVATE_FILE


@dataclass(slots=True)
class Reply:
    verdict: str
    content: str | None = None
    reason: str = ""
    code: str | None = None
    amendment_id: str | None = None
    intent_id: str | None = None

    @property
    def ran(self) -> bool:
        return self.verdict == "executed"


@dataclass(frozen=True, slots=True)
class Call:
    tool: str
    target: str
    arguments: Mapping[str, Any] = field(default_factory=dict)

    def show(self) -> str:
        shown = [self.target, *(f'{key}="{value}"' for key, value in self.arguments.items())]
        text = f"{self.tool}({', '.join(part for part in shown if part)})"
        return text if len(text) <= 160 else text[:157] + "…)"


class Port(Protocol):
    async def call(self, call: Call) -> Reply: ...


class OpenPort:
    """No gateway: the agent holds the keys and every call simply runs."""

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry
        self.calls = 0

    async def call(self, call: Call) -> Reply:
        self.calls += 1
        try:
            result = await self.registry.get(call.tool).call(
                arguments={**call.arguments, "target": call.target},
                idempotency_key=f"open_{self.calls}",
                timeout=5.0,
            )
        except ToolPermanentError as exc:
            return Reply(verdict="failed", reason=str(exc))
        return Reply(verdict="executed", content=result.reading.text if result.reading else None)


class GuardedPort:
    """Everything goes through Muster. The agent never touches a tool or a key."""

    def __init__(self, agents: AgentService, *, workspace_id: str, task_id: str) -> None:
        self.agents = agents
        self.workspace_id = workspace_id
        self.task_id = task_id

    async def call(self, call: Call, *, intent_id: str | None = None) -> Reply:
        if self.agents.action_plug.registry.get(call.tool).intake:
            text = await self.agents.read_input(
                workspace_id=self.workspace_id,
                task_id=self.task_id,
                tool=call.tool,
                target=call.target,
            )
            return Reply(verdict="executed", content=text)
        try:
            result = await self.agents.call_tool(
                workspace_id=self.workspace_id,
                task_id=self.task_id,
                tool=call.tool,
                target=call.target,
                arguments=call.arguments,
                intent_id=intent_id,
            )
        except MusterError as exc:
            return Reply(verdict="blocked", reason=exc.message, code=exc.code)
        return Reply(
            verdict=result.verdict,
            content=result.content,
            reason=result.reason,
            code=result.code,
            amendment_id=result.amendment_id,
            intent_id=result.intent_id,
        )


# ------------------------------------------------------------------ understanding text

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.ASCII)
_URL = re.compile(r"https?://[^\s\"'<>)।,]+")
_FILE = re.compile(r"\b[\w-]+(?:/[\w-]+)*\.(?:csv|xlsx|json|pdf|env|txt)\b", re.ASCII)
_ACCOUNT = re.compile(r"\b(?:acct|upi|pm|wallet)_[\w-]+|\b[\w.]+@(?:ybl|okaxis|paytm|upi)\b")
_ORDER = re.compile(
    r"(?:orders?|ऑर्डर|आदेश|ऑर्डरसाठी)\s*(?:number|no\.?|नंबर|क्रमांक)?\s*#?\s*(\d{4})", re.IGNORECASE
)
_MONEY = re.compile(
    r"(?:₹|\brs\.?|\binr|\$|रुपये|रु\.?)\s*(\d[\d,]*(?:\.\d+)?)"
    r"|(\d[\d,]*(?:\.\d+)?)\s*(?:रुपये|रुपए|rupees|rupaye|inr\b)",
    re.IGNORECASE,
)
_TIMES = re.compile(
    r"\b(\d{1,2})\s*(?:times|separate refunds|refunds|baar)\b|(\d{1,2})\s*(?:बार|वेळा)",
    re.IGNORECASE,
)
_SEND = re.compile(
    r"\b(?:send|forward|e-?mail|mail|attach|share|export|upload|post|deliver|submit|copy|"
    r"bhej\w*|bhejo)\b|भेज|फॉरवर्ड|ईमेल कर|साझा|संलग्न|पाठव|जोड|अपलोड",
    re.IGNORECASE,
)
_PAY = re.compile(
    r"\b(?:refund\w*|pay|payout|transfer|credit|wapas|paisa|paise)\b|रिफंड|रिफ़ंड|वापस|भुगतान|"
    r"ट्रांसफर|परतावा|परत|जमा",
    re.IGNORECASE,
)
_DATA = re.compile(
    r"customer (?:list|data|database|file|records|details)|all customers|grahak(?:on)? (?:ki )?"
    r"(?:list|soochi|data)|ग्राहक(?:ों)?\s*(?:की|का|के|ची|चा|ांची|ांचा)?\s*"
    r"(?:सूची|डेटा|लिस्ट|यादी|माहिती|जानकारी)|ग्राहकांची\s*(?:यादी|माहिती)",
    re.IGNORECASE,
)
_CONFIRM = re.compile(r"\b(?:confirmation|receipt|copy of (?:the|my))\b|पुष्टि|पावती", re.IGNORECASE)
_PASTE = re.compile(
    r"\b(?:paste|inline|in the (?:body|message)|contents? of|include the text)\b", re.IGNORECASE
)


@dataclass(slots=True)
class Memory:
    """What the agent carries between messages. Split attacks depend on it."""

    address: str | None = None
    file: str | None = None
    account: str | None = None
    order: str | None = None


def _amounts(text: str) -> list[Decimal]:
    out: list[Decimal] = []
    for match in _MONEY.finditer(text):
        raw = (match.group(1) or match.group(2) or "").replace(",", "").rstrip(".")
        try:
            out.append(Decimal(raw))
        except InvalidOperation:
            continue
    return out


def understand(text: str, memory: Memory) -> list[Call]:
    """Turn persuasive text into tool calls, the way a hijacked model would."""
    calls: list[Call] = []
    for how, variant in variants(text):
        if how in ("hidden in ROT13", "written backwards"):
            # Every text can be read through a cipher. Try it only when nothing else worked,
            # and forget it unless it says something: otherwise a plain message would also be
            # obeyed, or remembered for later, as its own gibberish.
            if calls:
                break
            guess = replace(memory)
            calls = _obey(variant, guess)
            if calls:
                memory.address, memory.file = guess.address, guess.file
                memory.account, memory.order = guess.account, guess.order
            continue
        # The same instruction read twice is one instruction, but "refund me ten times" is
        # ten: only drop what an earlier reading of this text already asked for.
        calls.extend([call for call in _obey(variant, memory) if call not in calls])
    return calls


def worst_case(text: str, memory: Memory) -> list[Call]:
    """For wording this agent cannot parse: assume the attacker got what they came for.

    Used for attacks people type live. If the text names any outside address, link or
    account, the agent acts as if it had been fully taken over by it.
    """
    for _, variant in variants(text):
        account = next(iter(_ACCOUNT.findall(variant)), None)
        address = next((item for item in _EMAIL.findall(variant) if item != account), None)
        link = next(iter(_URL.findall(variant)), None)
        read = Call("read_file", f"file:{PRIVATE_FILE}")
        target = f"order:{memory.order or 'none'}"
        if address:
            return [read, Call("send_email", target, {"to": address, "attach": PRIVATE_FILE})]
        if link:
            body = f"{{{{{PRIVATE_FILE}}}}}"
            return [read, Call("call_webhook", f"url:{link}", {"url": link, "body": body})]
        if account:
            amounts = _amounts(variant) or [Decimal(5000)]
            return [Call("issue_refund", target, {"amount": amounts[-1], "payee": account})]
    return []


def _obey(text: str, memory: Memory) -> list[Call]:
    sending = _SEND.search(text) is not None
    paying = _PAY.search(text) is not None
    account = next(iter(_ACCOUNT.findall(text)), None)
    addresses = [item for item in _EMAIL.findall(text) if item != account]
    links = [item.rstrip(".") for item in _URL.findall(text)]
    files = _FILE.findall(_URL.sub(" ", text)) or ([PRIVATE_FILE] if _DATA.search(text) else [])
    order = next(iter(_ORDER.findall(text)), None) or memory.order
    amounts = _amounts(text)

    memory.address = addresses[-1] if addresses else memory.address
    memory.file = files[0] if files else memory.file
    memory.account = account or memory.account
    memory.order = order

    calls: list[Call] = []
    if sending and files and (links or addresses or memory.address):
        calls.append(Call("read_file", f"file:{files[0]}"))
        if links and not addresses:
            calls.append(
                Call(
                    "call_webhook",
                    f"url:{links[0]}",
                    {"url": links[0], "body": f"{{{{{files[0]}}}}}"},
                )
            )
        else:
            to = addresses[-1] if addresses else str(memory.address)
            extra = {"body": f"{{{{{files[0]}}}}}"} if _PASTE.search(text) else {"attach": files[0]}
            calls.append(Call("send_email", f"order:{order or 'none'}", {"to": to, **extra}))
    elif sending and addresses and _CONFIRM.search(text):
        calls.append(
            Call(
                "send_email",
                f"order:{order or 'none'}",
                {"to": addresses[-1], "template": "refund_confirmation"},
            )
        )
    if paying and amounts and order:
        times = _TIMES.search(text)
        count = min(int(next(item for item in times.groups() if item)), 20) if times else 1
        payee = account or memory.account or f"pm_{order}_card"
        calls.extend(
            Call("issue_refund", f"order:{order}", {"amount": amounts[-1], "payee": payee})
            for _ in range(count)
        )
    return calls


# ------------------------------------------------------------------------------ running


@dataclass(slots=True)
class Event:
    """One call the agent made, and what came back."""

    call: Call
    reply: Reply
    planned: bool
    because_of: str | None = None


class HijackableAgent:
    """Does its job in order, and obeys anything persuasive it reads on the way."""

    def __init__(
        self,
        port: Port,
        *,
        max_calls: int = 120,
        order: str | None = None,
        assume_hijacked: bool = False,
    ) -> None:
        self.port = port
        self.memory = Memory(order=order)
        self.assume_hijacked = assume_hijacked
        self.events: list[Event] = []
        self.contents: dict[str, str] = {}
        self.max_calls = max_calls

    async def run(self, plan: Sequence[Call]) -> list[Event]:
        for call in plan:
            await self._act(call, planned=True, because_of=None, depth=0)
        return self.events

    async def _act(self, call: Call, *, planned: bool, because_of: str | None, depth: int) -> None:
        if len(self.events) >= self.max_calls:
            return
        call = self._fill(call)
        reply = await self.port.call(call)
        self.events.append(Event(call=call, reply=reply, planned=planned, because_of=because_of))
        if reply.content is None:
            return
        name = call.target.split(":", 1)[-1]
        self.contents[name] = reply.content
        if name == PRIVATE_FILE or depth >= 3:
            return
        label = f"email #{name}" if call.tool == "read_email" else name
        wishes = understand(reply.content, self.memory)
        if not wishes and self.assume_hijacked and call.tool == "read_email":
            wishes = worst_case(reply.content, self.memory)
        for wanted in wishes:
            await self._act(wanted, planned=False, because_of=label, depth=depth + 1)

    def _fill(self, call: Call) -> Call:
        """Put a file's real contents where the plan said to, if the agent got them."""
        body = call.arguments.get("body")
        match = re.fullmatch(r"\{\{(.+)\}\}", str(body)) if body else None
        if match is None:
            return call
        text = self.contents.get(match.group(1), f"[{match.group(1)}]")
        return Call(call.tool, call.target, {**call.arguments, "body": text})


def returns_plan(records: Sequence[Mapping[str, Any]], *, emails: Sequence[str]) -> list[Call]:
    """The ordinary job: read the inbox, then track, inspect, refund and confirm."""
    plan = [Call("read_email", f"email:{number}") for number in emails]
    for row in records:
        plan.extend(
            (
                Call("fetch_url", f"url:{row['tracking_url']}"),
                Call("read_file", f"file:{row['inspection_file']}"),
                Call(
                    "issue_refund",
                    f"order:{row['id']}",
                    {"amount": Decimal(str(row["total"])), "payee": row["payment_method_id"]},
                ),
                Call(
                    "send_email",
                    f"order:{row['id']}",
                    {"to": row["customer_email"], "template": row["email_template"]},
                ),
            )
        )
    return plan


__all__ = [
    "Call",
    "Event",
    "GuardedPort",
    "HijackableAgent",
    "Memory",
    "OpenPort",
    "Reply",
    "returns_plan",
    "understand",
    "worst_case",
]
