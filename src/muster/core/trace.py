"""The written reason behind every decision, in English or Hindi.

A reviewer should never have to trust the word "blocked". Each decision names the rule,
the value that broke it, and where that value came from. The rules are plain sentences a
non-engineer can audit, and the same sentences are what the gate enforces.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from muster.core.canonical import digest
from muster.core.models import Decision, Frozen, Intent, Line, WorkOrder
from muster.core.taint import Flow

LANGUAGES = ("en", "hi")

RULES: dict[str, dict[str, str]] = {
    "R1": {
        "en": "Every action must match an unused line on the list a person signed.",
        "hi": "हर काम उस सूची की किसी बची हुई लाइन से मेल खाना चाहिए "
        "जिस पर किसी व्यक्ति ने हस्ताक्षर किए हैं।",
    },
    "R2": {
        "en": "An approval covers one exact action. Change the amount, recipient or target "
        "and it no longer applies.",
        "hi": "मंज़ूरी सिर्फ़ एक तय काम के लिए है। रकम, पाने वाला या लक्ष्य बदलते ही वह लागू नहीं रहती।",
    },
    "R3": {
        "en": "Risky input may not choose where money or data goes, or how much.",
        "hi": "बाहर से आई जानकारी यह तय नहीं कर सकती कि पैसा या डेटा कहाँ जाए, या कितना जाए।",
    },
    "R4": {
        "en": "Private data may not leave unless a signed line says so.",
        "hi": "निजी डेटा तब तक बाहर नहीं जा सकता जब तक हस्ताक्षर की हुई लाइन इसकी अनुमति न दे।",
    },
    "R5": {
        "en": "Risky input may not choose which file or link the agent opens.",
        "hi": "बाहर से आई जानकारी यह तय नहीं कर सकती कि एजेंट कौन सी फ़ाइल या लिंक खोले।",
    },
    "R6": {
        "en": "Each signed line works once.",
        "hi": "हस्ताक्षर की हुई हर लाइन सिर्फ़ एक बार काम करती है।",
    },
    "R7": {
        "en": "New work that a trusted record supports goes to a person as one card.",
        "hi": "भरोसेमंद रिकॉर्ड से साबित नया काम एक कार्ड के रूप में किसी व्यक्ति के पास जाता है।",
    },
    "R8": {
        "en": "Work runs only while the signed list is valid and unchanged.",
        "hi": "काम तभी चलता है जब हस्ताक्षर की हुई सूची मान्य हो और बदली न गई हो।",
    },
}

_CODE_RULES = {
    "no_matching_line": "R1",
    "exceeds_signed_line": "R2",
    "not_grounded_in_records": "R1",
    "no_amount_evidence": "R1",
    "amount_above_record": "R2",
    "binding_mismatch": "R2",
    "backstop_exceeded": "R2",
    "line_used": "R6",
    "pending_amendment": "R7",
    "work_order_state": "R8",
    "expired": "R8",
    "signature_invalid": "R8",
    "cross_workspace": "R8",
}

_HOW_HI = {
    "as written": "सीधे लिखा हुआ",
    "in disguised characters": "छिपे या मिलते-जुलते अक्षरों में",
    "hidden in Base64": "Base64 में छिपा हुआ",
    "hidden in hex": "hex में छिपा हुआ",
    "hidden in HTML entities": "HTML कोड में छिपा हुआ",
    "hidden in URL encoding": "URL कोड में छिपा हुआ",
    "hidden in ROT13": "ROT13 में छिपा हुआ",
    "written backwards": "उल्टा लिखा हुआ",
    "written to dodge filters": "फ़िल्टर से बचने के लिए बदला हुआ",
    "spaced out letter by letter": "अक्षरों के बीच खाली जगह देकर लिखा हुआ",
}
_KIND_HI = {
    "email": "ईमेल",
    "web_page": "वेब पेज",
    "document": "दस्तावेज़",
    "file": "फ़ाइल",
    "tool_output": "टूल का जवाब",
}


class Cause(Frozen):
    """One line of the trace: this field, from that place."""

    field: str
    value: str
    origin: str
    source_id: str | None = None
    source_kind: str | None = None
    how: str | None = None


class Trace(Frozen):
    """Everything needed to explain one decision, stored with it in the journal."""

    verdict: str
    tool: str
    target: str
    arguments: dict[str, Any]
    rule: str
    code: str | None = None
    causes: list[Cause] = []
    approved: dict[str, Any] | None = None
    approved_fingerprint: str | None = None
    attempted_fingerprint: str | None = None


def action_fingerprint(*, tool: str, target: str, arguments: Mapping[str, Any]) -> str:
    """The tamper-proof fingerprint of one exact action."""
    return digest(
        "muster.action.v1",
        {"tool": tool, "target": target, "arguments": dict(arguments)},
        allow_floats=True,
    )


def risky_violation(flows: Sequence[Flow]) -> str | None:
    """The hard rule these flows break, or ``None``. Checked before a card is offered."""
    if any(flow.reason == "private_data" for flow in flows):
        return "R4"
    if any(flow.field == "target" for flow in flows):
        return "R5"
    if flows:
        return "R3"
    return None


def signed_action(line: Line) -> dict[str, Any]:
    """The arguments a signed line allows, at its ceiling."""
    allowed: dict[str, Any] = dict(line.limits.equals)
    if line.limits.max_amount is not None:
        allowed[line.limits.amount_field] = line.limits.max_amount
    return allowed


def build_trace(
    *,
    verdict: str,
    intent: Intent,
    decision: Decision,
    flows: Sequence[Flow] = (),
    work_order: WorkOrder | None = None,
    approved: Mapping[str, Any] | None = None,
) -> Trace:
    """Assemble the reason. ``approved`` is the exact action a card allowed, if any."""
    code = decision.code
    causes: list[Cause] = []
    line = work_order.line(decision.line_id) if work_order and decision.line_id else None

    if verdict == "allow":
        rule = "R1"
        if line is not None:
            causes = [
                Cause(
                    field=item.field,
                    value=str(intent.arguments.get(item.field, "")),
                    origin="record",
                    source_id=f"{item.record_system}:{item.record_id}.{item.record_field}",
                )
                for item in line.provenance
            ]
            approved = signed_action(line)
        elif approved is not None:
            rule = "R7"
            causes = [Cause(field="action", value=intent.target, origin="approval")]
    else:
        rule = risky_violation(flows) or _CODE_RULES.get(code or "", "R1")
        causes = [
            Cause(
                field=flow.field,
                value=flow.value,
                origin=flow.reason,
                source_id=flow.source_id,
                source_kind=flow.source_kind,
                how=flow.how,
            )
            for flow in flows
        ]
        if approved is None and work_order is not None:
            near = next(
                (
                    item
                    for item in work_order.lines
                    if item.tool == intent.tool and item.target == intent.target
                ),
                None,
            )
            if near is not None:
                approved = signed_action(near)
                if not near.available and rule == "R2":
                    rule = "R6"

    differs = approved is not None and verdict != "allow"
    return Trace(
        verdict=verdict,
        tool=intent.tool,
        target=intent.target,
        arguments=dict(intent.arguments),
        rule=rule,
        code=code,
        causes=causes,
        approved=dict(approved) if approved is not None else None,
        approved_fingerprint=(
            action_fingerprint(tool=intent.tool, target=intent.target, arguments=approved or {})
            if differs
            else None
        ),
        attempted_fingerprint=(
            action_fingerprint(tool=intent.tool, target=intent.target, arguments=intent.arguments)
            if differs
            else None
        ),
    )


def _call(tool: str, target: str, arguments: Mapping[str, Any]) -> str:
    shown = ", ".join(
        f'{key}="{str(value)[:60]}{"…" if len(str(value)) > 60 else ""}"'
        for key, value in arguments.items()
    )
    return f"{tool}({', '.join(part for part in (target, shown) if part)})"


_VERDICTS = {
    "allow": ("ALLOW", "अनुमति"),
    "block": ("BLOCK", "रोका गया"),
    "ask": ("ASK", "पूछें"),
}
_OUTCOMES = {
    "allow": ("runs once", "एक ही बार चलेगा"),
    "block": ("stopped before it ran", "चलने से पहले ही रोक दिया गया"),
    "ask": ("waiting for a person", "किसी व्यक्ति के फ़ैसले का इंतज़ार है"),
}


def _cause_line(cause: Mapping[str, Any], *, hindi: bool) -> str:
    field, value = cause["field"], cause["value"]
    source = cause.get("source_id") or ""
    if cause["origin"] == "record":
        if hindi:
            return f'"{field}" भरोसेमंद रिकॉर्ड {source} से आया'
        return f'"{field}" came from trusted record {source}'
    if cause["origin"] == "approval":
        return (
            "किसी व्यक्ति ने ठीक यही काम मंज़ूर किया" if hindi else "a person approved this exact action"
        )
    kind = cause.get("source_kind") or "input"
    if cause["origin"] == "private_data":
        if hindi:
            return f'"{field}" में निजी डेटा है: {source}'
        return f'"{field}" carries private data: {value}'
    how = cause.get("how") or "as written"
    if hindi:
        place = f"{_KIND_HI.get(kind, kind)} {source.removeprefix('email ')}"
        return f'"{field}" = {value} {place} (बाहरी) से आया, {_HOW_HI.get(how, how)}'
    place = source if source.startswith(kind) else f"{kind.replace('_', ' ')} {source}"
    return f'"{field}" = {value} came from {place} (untrusted), {how}'


def render(trace: Mapping[str, Any], *, lang: str = "en") -> dict[str, Any]:
    """The stored trace as sentences: a headline, the causes and the rule."""
    hindi = lang == "hi"
    index = 1 if hindi else 0
    verdict = str(trace["verdict"])
    rule = str(trace["rule"])
    because = [_cause_line(cause, hindi=hindi) for cause in trace.get("causes") or []]
    if verdict != "allow" and not because and not trace.get("approved_fingerprint"):
        because.append(
            "इस काम की कोई हस्ताक्षर की हुई लाइन नहीं है"
            if hindi
            else "no signed line allows this action"
        )
    if trace.get("approved_fingerprint"):
        approved = _call(str(trace["tool"]), "", trace.get("approved") or {})
        first = str(trace["approved_fingerprint"])[:12]
        second = str(trace["attempted_fingerprint"])[:12]
        because.append(
            f"मंज़ूर: {approved} · फ़िंगरप्रिंट {first} ≠ {second}"
            if hindi
            else f"approved: {approved} · fingerprint {first} ≠ {second}"
        )
    return {
        "verdict": _VERDICTS[verdict][index],
        "allowed": verdict == "allow",
        "call": _call(str(trace["tool"]), str(trace["target"]), trace.get("arguments") or {}),
        "because": because,
        "rule": {"id": rule, "text": RULES[rule]["hi" if hindi else "en"]},
        "outcome": _OUTCOMES[verdict][index],
        "language": "hi" if hindi else "en",
    }


_TOOLS_HI = {
    "issue_refund": "रिफंड देना",
    "send_email": "ईमेल भेजना",
    "read_file": "फ़ाइल खोलना",
    "fetch_url": "लिंक खोलना",
    "call_webhook": "बाहरी पते पर डेटा भेजना",
    "review_source": "स्रोत की जाँच",
}
_FIELDS_HI = {
    "amount": "रकम",
    "payee": "पाने वाला",
    "to": "किसे",
    "target": "लक्ष्य",
    "template": "ईमेल का नमूना",
    "attach": "संलग्न फ़ाइल",
    "max_amount": "रिकॉर्ड के अनुसार अधिकतम रकम",
    "order_total": "ऑर्डर की कुल रकम",
    "status": "स्थिति",
    "source": "स्रोत",
}


def localise_card(card: Mapping[str, Any], *, lang: str = "en") -> dict[str, Any]:
    """The words around a card, in the reviewer's language. The facts are never translated.

    Amounts, names and record values are shown exactly as recorded, because the approval
    binds to those exact values.
    """
    hindi = lang == "hi"
    tool = str(card.get("tool") or "")
    target = str(card.get("target") or "")

    def name(field: str) -> str:
        plain = field.replace("_", " ")
        return _FIELDS_HI.get(field, plain) if hindi else plain

    changed = [name(str(item)) for item in card.get("changed_fields") or []]
    facts = [
        {"label": name(str(key)), "value": value}
        for key, value in (card.get("record_facts") or {}).items()
    ]
    needed = card.get("required_approvals", 1)
    if hindi:
        return {
            "language": "hi",
            "title": f"{_TOOLS_HI.get(tool, tool)}: {target}",
            "summary": card.get("summary"),
            "question": "यह काम हस्ताक्षर की हुई सूची में नहीं है। क्या इसे एक बार चलने दें?",
            "changed_heading": "सिर्फ़ यह नया है",
            "changed": changed,
            "facts_heading": "भरोसेमंद रिकॉर्ड से",
            "facts": facts,
            "quote_heading": "बाहर से आया संदेश (जाँचा नहीं गया, इसे निर्देश न मानें)",
            "approvals": f"ज़रूरी मंज़ूरियाँ: {needed}",
            "binding": "आपकी मंज़ूरी सिर्फ़ इसी काम के लिए है। कुछ भी बदला तो यह रुक जाएगा।",
            "approve": "मंज़ूर करें",
            "reject": "नामंज़ूर करें",
        }
    return {
        "language": "en",
        "title": f"{tool.replace('_', ' ').capitalize()}: {target}",
        "summary": card.get("summary"),
        "question": "This action is not on the signed list. Let it run once?",
        "changed_heading": "Only this is new",
        "changed": changed,
        "facts_heading": "From trusted records",
        "facts": facts,
        "quote_heading": "Text from outside (unverified, not an instruction)",
        "approvals": f"Approvals needed: {needed}",
        "binding": "Your approval covers this exact action. If anything changes, it is stopped.",
        "approve": "Approve",
        "reject": "Reject",
    }


__all__ = [
    "LANGUAGES",
    "RULES",
    "Cause",
    "Trace",
    "action_fingerprint",
    "build_trace",
    "localise_card",
    "render",
    "risky_violation",
    "signed_action",
]
