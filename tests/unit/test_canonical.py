"""Canonicalisation and approval binding.

These are the tests that make loopjacking impossible rather than unlikely: the binding
has to change when anything about the action changes, and stay identical when nothing
does.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from muster.core.canonical import (
    CanonicalisationError,
    approval_hash,
    canonical_json,
    canonicalise,
    digest,
    format_decimal,
)

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


def binding(**overrides: object) -> str:
    base: dict[str, object] = {
        "scope_id": "WO_1",
        "tool": "issue_refund",
        "target": "order:1003",
        "arguments": {"amount": Decimal("64.20"), "payee": "pm_1003"},
        "expires_at": NOW,
        "workspace_id": "ws_1",
    }
    base.update(overrides)
    return approval_hash(**base)  # type: ignore[arg-type]


def test_key_order_does_not_change_the_hash() -> None:
    first = canonical_json({"b": 1, "a": {"d": 2, "c": 3}})
    second = canonical_json({"a": {"c": 3, "d": 2}, "b": 1})
    assert first == second == '{"a":{"c":3,"d":2},"b":1}'


def test_decimal_scale_does_not_change_the_hash() -> None:
    assert binding(arguments={"amount": Decimal("64.2"), "payee": "pm_1003"}) == binding()
    assert binding(arguments={"amount": Decimal("64.200"), "payee": "pm_1003"}) == binding()


@pytest.mark.parametrize(
    "overrides",
    [
        {"arguments": {"amount": Decimal("64.21"), "payee": "pm_1003"}},
        {"arguments": {"amount": Decimal("64.20"), "payee": "acct_attacker"}},
        {"arguments": {"amount": Decimal("64.20"), "payee": "pm_1003", "extra": "x"}},
        {"tool": "send_email"},
        {"target": "order:1004"},
        {"scope_id": "WO_2"},
        {"workspace_id": "ws_2"},
        {"expires_at": datetime(2026, 12, 2, 10, 0, tzinfo=UTC)},
        {"expires_at": None},
    ],
    ids=[
        "one cent more",
        "different payee",
        "an extra argument",
        "different tool",
        "different target",
        "different scope",
        "different workspace",
        "later expiry",
        "no expiry",
    ],
)
def test_any_change_changes_the_binding(overrides: dict[str, object]) -> None:
    assert binding(**overrides) != binding()


def test_floats_are_refused_on_the_money_path() -> None:
    with pytest.raises(CanonicalisationError):
        canonicalise({"amount": 64.2})


def test_floats_are_allowed_where_they_are_measurements() -> None:
    assert canonicalise({"seconds": 12.5}, allow_floats=True) == {"seconds": "12.5"}


def test_naive_datetimes_are_refused() -> None:
    with pytest.raises(CanonicalisationError):
        canonicalise(datetime(2026, 12, 2, 9, 0))


def test_timezones_normalise_to_the_same_instant() -> None:
    from datetime import timedelta
    from datetime import timezone as tz

    other = NOW.astimezone(tz(timedelta(hours=5, minutes=30)))
    assert binding(expires_at=other) == binding()


def test_unicode_lookalikes_normalise() -> None:
    composed = canonicalise("é")
    decomposed = canonicalise("é")
    assert composed == decomposed


def test_domain_separation() -> None:
    assert digest("a", {"x": 1}) != digest("b", {"x": 1})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("0"), "0"),
        (Decimal("0.00"), "0"),
        (Decimal("-0.00"), "0"),
        (Decimal("64.20"), "64.2"),
        (Decimal("1E+2"), "100"),
        (Decimal("0.000001"), "0.000001"),
    ],
)
def test_decimal_formatting(value: Decimal, expected: str) -> None:
    assert format_decimal(value) == expected


def test_non_finite_decimal_is_refused() -> None:
    with pytest.raises(CanonicalisationError):
        format_decimal(Decimal("NaN"))


def test_unsupported_types_are_refused() -> None:
    with pytest.raises(CanonicalisationError):
        canonicalise(object())
