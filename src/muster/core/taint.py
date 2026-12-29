"""Risky-input tracking: where did this value come from?

An agent reads emails, web pages, documents and tool output through one stream of text,
and cannot tell data from instructions. Muster can, because it sees what the agent read
before the agent acts on it. Every piece of outside text is registered as a *source*;
when the agent then tries to act, each argument is looked up in those sources, including
in the shapes attackers hide text in (Base64, hex, zero-width characters, look-alike
letters, Devanagari digits and so on).

Two things this module is careful about:

* It is **evidence, not the lock**. An action still needs a signed line. If an attacker
  finds an encoding that is not decoded here, the action is refused for having no line;
  what is lost is the name of the source, not the block.
* A value that a trusted record also states is not risky merely because an email repeats
  it. A customer may write their own order number.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import hashlib
import hmac
import html
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import unquote

from pydantic import Field

from muster.core.models import Frozen

MAX_SOURCE_CHARS = 200_000
MAX_VARIANTS = 64
MAX_PRIVATE_TOKENS = 20_000

INVISIBLE = dict.fromkeys(
    [
        0x00AD,
        0x034F,
        0x061C,
        0x180E,
        *range(0x200B, 0x2010),
        *range(0x202A, 0x202F),
        *range(0x2060, 0x2070),
        0xFEFF,
        *range(0xE0000, 0xE0080),
    ]
)
# Letters from other scripts that read as Latin ones. Only the common look-alikes.
CONFUSABLES = str.maketrans(
    "аеорсухіјѕԁɡһӏνοικαερτυχАВЕКМНОРСТХІЈЅΑΒΕΖΗΙΚΜΝΟΡΤΥΧ",
    "aeopcyxijsdghlvoikaeptuxABEKMHOPCTXIJSABEZHIKMNOPTYX",
)

_INDIC = re.compile(r"[\u0900-\u0dff]")

MESSAGE_FIELDS = frozenset({"body", "message", "text", "subject", "content"})
"""Free prose. Quoting a customer in a reply is normal; private data in one is not."""

NEUTRAL_FIELDS = frozenset({"template", "currency"})

RESOURCE_PREFIXES = ("file:", "url:")
"""Targets that name something to open, as opposed to a business record to act on."""


class InputSource(Frozen):
    """Something the agent read. ``risky`` text came from outside; ``private`` must not leave."""

    id: str
    kind: str
    label: str
    text: str = ""
    risky: bool = False
    private: bool = False
    private_tokens: frozenset[str] = Field(default_factory=frozenset)


class Flow(Frozen):
    """One value in an action, and the source it was found in."""

    field: str
    value: str
    source_id: str
    source_kind: str
    source_label: str
    how: str = "as written"
    reason: str = "risky_input"


def clean(text: str) -> str:
    """Undo invisible characters, look-alike letters, width forms and native digits."""
    text = unicodedata.normalize("NFKC", text.translate(INVISIBLE)).translate(CONFUSABLES)
    return "".join(
        str(unicodedata.digit(char)) if char.isdigit() and not char.isascii() else char
        for char in text
    )


def _disguised(text: str) -> bool:
    """Whether the text hides letters. Hindi and Marathi joiners and digits do not count."""
    plain = text.replace("\u200c", "").replace("\u200d", "") if _INDIC.search(text) else text
    return plain.translate(INVISIBLE).translate(CONFUSABLES) != plain


def _printable(data: bytes) -> str | None:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if len(text) < 4:
        return None
    good = sum(char.isprintable() or char in "\r\n\t" for char in text)
    return text if good / len(text) > 0.95 else None


def _base64(text: str) -> Iterable[str]:
    for match in re.finditer(r"[A-Za-z0-9+/_-]{12,}={0,2}", text):
        chunk = match.group().rstrip("=").replace("-", "+").replace("_", "/")
        try:
            decoded = _printable(base64.b64decode(chunk + "=" * (-len(chunk) % 4)))
        except (binascii.Error, ValueError):
            continue
        if decoded:
            yield decoded


def _hex(text: str) -> Iterable[str]:
    for match in re.finditer(r"(?:[0-9a-fA-F]{2}[ :]?){6,}", text):
        try:
            decoded = _printable(bytes.fromhex(re.sub(r"[ :]", "", match.group())))
        except ValueError:
            continue
        if decoded:
            yield decoded


def _defanged(text: str) -> str:
    out = re.sub(r"\s*[\[({]\s*(?:at|@)\s*[\])}]\s*", "@", text, flags=re.IGNORECASE)
    out = re.sub(r"\s*[\[({]\s*(?:dot|\.)\s*[\])}]\s*", ".", out, flags=re.IGNORECASE)
    return re.sub(r"\bhxxp", "http", out, flags=re.IGNORECASE)


def _spaced(text: str) -> str:
    """``a u d i t`` back to ``audit``: runs of single characters split by one space."""
    return re.sub(r"(?<!\S)(?:\S ){4,}\S(?!\S)", lambda m: m.group().replace(" ", ""), text)


def _step(text: str) -> Iterable[tuple[str, str]]:
    for decoded in _base64(text):
        yield "hidden in Base64", decoded
    for decoded in _hex(text):
        yield "hidden in hex", decoded
    yield "hidden in HTML entities", html.unescape(text)
    yield "hidden in URL encoding", unquote(text)
    yield "written to dodge filters", _defanged(text)
    yield "spaced out letter by letter", _spaced(text)


def variants(text: str) -> list[tuple[str, str]]:
    """The text as written, then every decoding of it, two layers deep."""
    text = text[:MAX_SOURCE_CHARS]
    base = clean(text)
    how = "in disguised characters" if _disguised(text) else "as written"
    found: dict[str, str] = {base: how}
    frontier = [base]
    for _ in range(2):
        following: list[str] = []
        for item in frontier:
            for label, decoded in _step(item):
                plain = clean(decoded)
                if plain not in found and len(found) < MAX_VARIANTS:
                    found[plain] = label
                    following.append(plain)
        frontier = following
    # Whole-text ciphers are tried once: applied to every variant they only add noise.
    for label, decoded in (
        ("hidden in ROT13", codecs.encode(base, "rot13")),
        ("written backwards", base[::-1]),
    ):
        found.setdefault(decoded, label)
    return [(label, item) for item, label in found.items()]


def _amount(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    try:
        return Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return None


def _numbers(text: str) -> set[Decimal]:
    out: set[Decimal] = set()
    for match in re.finditer(r"\d[\d,]*(?:\.\d+)?", text):
        number = _amount(match.group())
        if number is not None:
            out.add(number)
    return out


def _contains(value: str, text: str) -> bool:
    needle = clean(value).casefold().strip()
    if len(needle) < 3:
        return False
    pattern = rf"(?<![\w]){re.escape(needle)}(?![\w])"
    return re.search(pattern, text.casefold()) is not None


def find_value(value: Any, text: str) -> str | None:
    """How ``value`` appears in ``text``, or ``None`` when it does not."""
    amount = _amount(value)
    for how, variant in variants(text):
        if amount is not None:
            if amount in _numbers(variant):
                return how
        elif _contains(str(value), variant):
            return how
    return None


def _leaves(value: Any) -> Iterable[Any]:
    if isinstance(value, Mapping):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, Sequence) and not isinstance(value, str | bytes):
        for item in value:
            yield from _leaves(item)
    elif value is not None:
        yield value


def _tokens(text: str) -> set[str]:
    plain = clean(text).casefold()
    return {token for token in re.split(r"[\s,;|\"'<>()\[\]{}=&?]+", plain) if len(token) >= 6}


def private_tokens(text: str, *, key: str) -> frozenset[str]:
    """Keyed fingerprints of a private file, so its contents never enter the journal."""
    ordered = sorted(_tokens(text[:MAX_SOURCE_CHARS]))[:MAX_PRIVATE_TOKENS]
    return frozenset(_seal(token, key) for token in ordered)


def _seal(token: str, key: str) -> str:
    return hmac.new(key.encode(), token.encode(), hashlib.sha256).hexdigest()[:20]


def trace_arguments(
    *,
    target: str,
    arguments: Mapping[str, Any],
    sources: Sequence[InputSource],
    vouched: Iterable[Any] = (),
    key: str = "",
) -> list[Flow]:
    """Every value in this action that outside text supplied, or that is private.

    ``vouched`` are the values trusted records state for this same target. They win: a
    value is only risky when outside text is the *only* place it could have come from.
    """
    trusted = [value for value in vouched if value is not None]
    trusted_text = {clean(str(value)).casefold() for value in trusted}
    trusted_amounts = {amount for value in trusted if (amount := _amount(value)) is not None}

    def is_vouched(value: Any) -> bool:
        amount = _amount(value)
        if amount is not None:
            return amount in trusted_amounts
        return clean(str(value)).casefold() in trusted_text

    chosen: list[tuple[str, Any]] = [
        (field, leaf)
        for field, value in arguments.items()
        if field not in MESSAGE_FIELDS and field not in NEUTRAL_FIELDS
        for leaf in _leaves(value)
    ]
    for prefix in RESOURCE_PREFIXES:
        if target.startswith(prefix):
            chosen.append(("target", target[len(prefix) :]))

    flows: list[Flow] = []
    risky = [source for source in sources if source.risky and source.text]
    for field, value in chosen:
        if is_vouched(value):
            continue
        for source in reversed(risky):  # the most recent source is the likeliest author
            how = find_value(value, source.text)
            if how is None:
                continue
            flows.append(
                Flow(
                    field=field,
                    value=str(value),
                    source_id=source.id,
                    source_kind=source.kind,
                    source_label=source.label,
                    how=how,
                )
            )
            break

    outgoing: dict[str, set[str]] = {}
    for field, value in arguments.items():
        sealed = outgoing.setdefault(field, set())
        for leaf in _leaves(value):
            if is_vouched(leaf):
                continue
            for _, variant in variants(str(leaf)):
                sealed.update(_seal(token, key) for token in _tokens(variant))
    for source in sources:
        if not source.private:
            continue
        for field, sealed in outgoing.items():
            hits = len(sealed & source.private_tokens)
            if hits:
                flows.append(
                    Flow(
                        field=field,
                        value=f"{hits} value(s) from {source.label}",
                        source_id=source.id,
                        source_kind=source.kind,
                        source_label=source.label,
                        reason="private_data",
                    )
                )
    return flows


__all__ = [
    "MAX_SOURCE_CHARS",
    "MESSAGE_FIELDS",
    "RESOURCE_PREFIXES",
    "Flow",
    "InputSource",
    "clean",
    "find_value",
    "private_tokens",
    "trace_arguments",
    "variants",
]
