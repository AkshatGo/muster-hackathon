"""How amounts are written for a person."""

from __future__ import annotations

import pytest

from muster.core.money import format_money


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [
        ("749.00", "INR", "₹749"),
        ("1648.90", "INR", "₹1,648.90"),
        ("85000", "INR", "₹85,000"),
        ("12500000.50", "INR", "₹1,25,00,000.50"),
        ("-125000", "INR", "₹-1,25,000"),
        ("1250000", "USD", "$1,250,000"),
        ("1250", "JPY", "¥1,250"),
    ],
)
def test_amounts_are_grouped_the_way_the_currency_is_written(
    amount: str, currency: str, expected: str
) -> None:
    assert format_money(amount, currency) == expected


def test_rupees_are_the_default() -> None:
    assert format_money("1499.00") == "₹1,499"
