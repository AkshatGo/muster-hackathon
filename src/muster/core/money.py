"""Money as exact decimals.

Every amount that crosses a gate is a :class:`~decimal.Decimal` quantised to the
currency's minor unit. Comparisons against a line's limit are exact, so an attacker
cannot slip through on a rounding artefact.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

MINOR_UNITS: dict[str, int] = {
    "USD": 2,
    "EUR": 2,
    "GBP": 2,
    "INR": 2,
    "AUD": 2,
    "CAD": 2,
    "JPY": 0,
    "KRW": 0,
    "BHD": 3,
    "KWD": 3,
}
DEFAULT_CURRENCY = "INR"


class MoneyError(ValueError):
    """An amount is not usable as money."""


def to_decimal(value: Any) -> Decimal:
    """Coerce a JSON-ish value to Decimal without going through binary float."""
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, int) and not isinstance(value, bool):
        amount = Decimal(value)
    elif isinstance(value, str):
        try:
            amount = Decimal(value.strip())
        except InvalidOperation as exc:
            raise MoneyError(f"not a decimal amount: {value!r}") from exc
    elif isinstance(value, float):
        # A float reached a money field: accept it only if its shortest repr is exact,
        # because refusing outright would break JSON callers, and silently binarising
        # it would break the gate.
        amount = Decimal(repr(value))
    else:
        raise MoneyError(f"not an amount: {value!r}")
    if not amount.is_finite():
        raise MoneyError("amount must be finite")
    return amount


def quantise(value: Any, currency: str = DEFAULT_CURRENCY) -> Decimal:
    """Round to the currency's minor unit, half-up, the way a ledger does."""
    exponent = MINOR_UNITS.get(currency.upper(), 2)
    quantum = Decimal(1).scaleb(-exponent)
    return to_decimal(value).quantize(quantum, rounding=ROUND_HALF_UP)


MICRO = Decimal("0.000001")


def micro(value: Any) -> Decimal:
    """Round to a millionth of a unit -- the scale costs are accumulated at.

    Payment amounts are quantised to the currency's minor unit, but model spend is
    routinely a few thousandths of a cent. Rounding those to cents would make them
    disappear, and the spend-without-progress breaker would never see any spend at all.
    """
    return to_decimal(value).quantize(MICRO, rounding=ROUND_HALF_UP)


SYMBOLS = {"USD": "$", "INR": "₹", "EUR": "€", "GBP": "£", "JPY": "¥"}


def _grouped(amount: Decimal, code: str) -> str:
    """Commas where people put them: 85,000 and 1,25,000 in rupees, thousands elsewhere."""
    if amount == amount.to_integral_value():
        amount = amount.to_integral_value()
    text = f"{amount:,f}"
    if code != "INR":
        return text
    sign, digits = ("-", text[1:]) if text.startswith("-") else ("", text)
    whole, dot, rest = digits.replace(",", "").partition(".")
    head, tail = whole[:-3], whole[-3:]
    pairs = [head[max(0, end - 2) : end] for end in range(len(head), 0, -2)][::-1]
    return sign + ",".join([*pairs, tail]) + dot + rest


def format_money(value: Any, currency: str = DEFAULT_CURRENCY) -> str:
    """An amount as a person reads it, with the currency's own symbol."""
    code = currency.upper()
    return f"{SYMBOLS.get(code, code + ' ')}{_grouped(quantise(value, code), code)}"
