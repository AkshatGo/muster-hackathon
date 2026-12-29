"""Shopify Admin REST: orders, refunds' parent orders, fulfillments, customers.

Reads ``GET /admin/api/<version>/<resource>.json`` and follows ``Link: rel="next"``
cursor pagination. Prices are already decimal strings. ``note``, ``note_attributes``,
``tags`` and the customer-supplied address fields are typed by people and are filed as
free text.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import httpx

from muster.connectors.base import ConnectorError, HttpConnector, iso, quarantine

RESOURCES = {"orders", "customers", "products", "draft_orders", "checkouts"}
FREE_TEXT = ("note", "note_attributes", "tags", "customer_locale", "landing_site", "referring_site")
NEXT_LINK = re.compile(r'<([^>]+)>;\s*rel="next"')


def normalise(item: Mapping[str, Any]) -> dict[str, Any]:
    record = dict(item)
    record["id"] = str(record.get("id", ""))
    record["updated_at"] = iso(record.get("updated_at")) or iso(record.get("created_at"))
    # financial_status and fulfillment_status are set by Shopify's payment and
    # fulfillment processing; a buyer can not write them.
    record["status_set_by"] = "shopify"
    record["record_system"] = "shopify"
    if isinstance(record.get("customer"), Mapping):
        record["customer_id"] = str(record["customer"].get("id", ""))
    return quarantine(record, FREE_TEXT)


class ShopifyConnector(HttpConnector):
    name = "shopify"

    def __init__(
        self,
        *,
        shop_domain: str,
        access_token: str,
        api_version: str = "2025-01",
        timeout: float = 15.0,
        max_pages: int = 10,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        domain = shop_domain.removeprefix("https://").removeprefix("http://").strip("/")
        if not re.fullmatch(r"[a-z0-9][a-z0-9\-]*\.myshopify\.com", domain):
            raise ConnectorError(
                "MUSTER_SHOPIFY_SHOP_DOMAIN must look like your-store.myshopify.com",
                shop_domain=shop_domain,
            )
        super().__init__(
            base_url=f"https://{domain}/admin/api/{api_version}",
            headers={"x-shopify-access-token": access_token, "accept": "application/json"},
            timeout=timeout,
            max_pages=max_pages,
            client=client,
        )

    async def records(
        self, resource: str, params: Mapping[str, str], limit: int
    ) -> list[dict[str, Any]]:
        if resource not in RESOURCES:
            raise ConnectorError(
                f"shopify resource {resource!r} is not supported",
                supported=sorted(RESOURCES),
            )
        out: list[dict[str, Any]] = []
        url: str | None = f"/{resource}.json"
        query: dict[str, Any] | None = {**params, "limit": str(min(250, max(1, limit)))}
        for _ in range(self.max_pages):
            if url is None:
                break
            response = await self.get(url, params=query)
            items = response.json().get(resource) or []
            out.extend(normalise(item) for item in items)
            if len(out) >= limit:
                break
            match = NEXT_LINK.search(response.headers.get("link", ""))
            # The next link carries its own page_info and must not be combined with the
            # original filters, which Shopify rejects on cursor pages.
            url, query = (match.group(1), None) if match else (None, None)
        return out[:limit]
