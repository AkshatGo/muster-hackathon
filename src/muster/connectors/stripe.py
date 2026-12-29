"""Stripe: charges, payment intents, refunds, disputes, invoices, payouts.

Reads ``GET /v1/<resource>`` with cursor pagination. Amounts arrive in the currency's
minor unit and leave in major units, so a mapping's ``max_amount`` is in dollars, not
cents. ``description``, ``statement_descriptor`` and ``metadata`` are written by the
merchant's code or staff and are filed as free text.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import httpx

from muster.connectors.base import ConnectorError, HttpConnector, iso, quarantine
from muster.core.money import MINOR_UNITS

RESOURCES = {"charges", "payment_intents", "refunds", "disputes", "invoices", "payouts"}
AMOUNT_FIELDS = (
    "amount",
    "amount_captured",
    "amount_refunded",
    "amount_received",
    "amount_capturable",
    "amount_due",
    "amount_paid",
    "amount_remaining",
    "total",
    "subtotal",
)
FREE_TEXT = ("description", "statement_descriptor", "statement_descriptor_suffix", "metadata")


def major_units(minor: Any, currency: str) -> str | None:
    if not isinstance(minor, int) or isinstance(minor, bool):
        return None
    exponent = MINOR_UNITS.get(currency.upper(), 2)
    return str(Decimal(minor).scaleb(-exponent))


def normalise(item: Mapping[str, Any]) -> dict[str, Any]:
    record = dict(item)
    currency = str(record.get("currency") or "usd").upper()
    record["currency"] = currency
    for name in AMOUNT_FIELDS:
        if name in record:
            converted = major_units(record[name], currency)
            if converted is not None:
                record[f"{name}_minor"] = record[name]
                record[name] = converted
    record["updated_at"] = iso(record.get("created"))
    # A charge's status, a refund's status, a dispute's status: all set by Stripe's own
    # processing, never by the cardholder or the merchant's support inbox.
    record["status_set_by"] = "stripe"
    record["record_system"] = "stripe"
    return quarantine(record, FREE_TEXT)


class StripeConnector(HttpConnector):
    name = "stripe"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.stripe.com",
        timeout: float = 15.0,
        max_pages: int = 10,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            base_url=base_url,
            headers={"authorization": f"Bearer {api_key}", "stripe-version": "2024-06-20"},
            timeout=timeout,
            max_pages=max_pages,
            client=client,
        )

    async def records(
        self, resource: str, params: Mapping[str, str], limit: int
    ) -> list[dict[str, Any]]:
        if resource not in RESOURCES:
            raise ConnectorError(
                f"stripe resource {resource!r} is not supported",
                supported=sorted(RESOURCES),
            )
        query: dict[str, Any] = dict(params)
        out: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(self.max_pages):
            query["limit"] = str(min(100, max(1, limit - len(out))))
            if cursor:
                query["starting_after"] = cursor
            response = await self.get(f"/v1/{resource}", params=query)
            body = response.json()
            items = body.get("data") or []
            out.extend(normalise(item) for item in items)
            if len(out) >= limit or not body.get("has_more") or not items:
                break
            cursor = str(items[-1]["id"])
        return out[:limit]
