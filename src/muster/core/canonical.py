"""Canonical serialisation and approval binding.

Loopjacking (approve A, run B) is defeated only if the thing a person signed can be
recomputed, byte for byte, immediately before execution. That requires one canonical
form for arguments. Rules:

* mappings are emitted with sorted keys;
* money and every other number arrive as :class:`~decimal.Decimal` or ``int`` and are
  emitted as strings in a normalised form, so ``64.2`` and ``64.20`` hash alike;
* floats are rejected -- binary floating point cannot be canonicalised safely for money;
* strings are NFC-normalised so visually identical payees hash alike.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

BINDING_DOMAIN = "muster.binding.v1"
JOURNAL_DOMAIN = "muster.journal.v1"
EXPORT_DOMAIN = "muster.export.v1"


class CanonicalisationError(ValueError):
    """A value cannot be canonicalised, so it must not be signed or hashed."""


def canonicalise(value: Any, *, allow_floats: bool = False) -> Any:
    """Return a JSON-safe value in Muster's canonical form.

    ``allow_floats`` is off on the paths that decide money -- an approval binding over a
    float would make "the same amount" depend on binary rounding. It is on for journal
    payloads and webhook bodies, where measurements like "seconds spent on this card"
    are genuinely floats; those are converted through their shortest exact
    representation, so the digest stays deterministic.
    """
    if value is None or isinstance(value, bool | str | int):
        if isinstance(value, str):
            return unicodedata.normalize("NFC", value)
        return value
    if isinstance(value, float):
        if not allow_floats:
            raise CanonicalisationError(
                "floats are not canonicalisable; pass Decimal (or a string) for amounts"
            )
        return format_decimal(Decimal(repr(value)))
    if isinstance(value, Decimal):
        return format_decimal(value)
    if isinstance(value, datetime):
        return _iso_instant(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key in sorted(value, key=_key_sort):
            if not isinstance(key, str):
                raise CanonicalisationError(f"mapping keys must be strings, got {type(key)!r}")
            out[unicodedata.normalize("NFC", key)] = canonicalise(
                value[key], allow_floats=allow_floats
            )
        return out
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return [canonicalise(item, allow_floats=allow_floats) for item in value]
    raise CanonicalisationError(f"cannot canonicalise {type(value)!r}")


def _key_sort(key: Any) -> str:
    if not isinstance(key, str):
        raise CanonicalisationError(f"mapping keys must be strings, got {type(key)!r}")
    return unicodedata.normalize("NFC", key)


def format_decimal(value: Decimal) -> str:
    """Normalise a decimal: no exponent form, no trailing-zero ambiguity, no ``-0``."""
    if not value.is_finite():
        raise CanonicalisationError("non-finite Decimal cannot be canonicalised")
    normalised = value.normalize()
    if normalised == 0:
        return "0"
    text = format(normalised, "f")
    return text


def _iso_instant(value: datetime) -> str:
    if value.tzinfo is None:
        raise CanonicalisationError("datetimes must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def canonical_json(value: Any, *, allow_floats: bool = False) -> str:
    """Canonical JSON text: sorted keys, no insignificant whitespace, UTF-8 escapes off."""
    return json.dumps(
        canonicalise(value, allow_floats=allow_floats),
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(domain: str, value: Any, *, allow_floats: bool = False) -> str:
    """Domain-separated SHA-256 over canonical JSON, hex encoded."""
    payload = f"{domain}\n{canonical_json(value, allow_floats=allow_floats)}".encode()
    return hashlib.sha256(payload).hexdigest()


def approval_hash(
    *,
    scope_id: str,
    tool: str,
    target: str,
    arguments: Mapping[str, Any],
    expires_at: datetime | None,
    workspace_id: str,
) -> str:
    """Bind an approval to the exact action it approves.

    ``scope_id`` is the work order id for a signature, or the intent id for an
    amendment: the thing the human looked at. Recomputed verbatim before execution;
    any difference -- a changed payee, a widened amount, a later expiry -- yields a
    different hash and the call is refused.
    """
    return digest(
        BINDING_DOMAIN,
        {
            "workspace_id": workspace_id,
            "scope_id": scope_id,
            "tool": tool,
            "target": target,
            "arguments": arguments,
            "expires_at": expires_at,
        },
    )


def stable_id(prefix: str, *parts: Any) -> str:
    """Deterministic identifier from its parts, for replayable builds and tests."""
    return f"{prefix}_{digest('muster.id.v1', list(parts))[:24]}"
