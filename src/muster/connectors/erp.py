"""A generic JSON-over-HTTP connector for ERPs and internal systems.

``erp:returns?status=RECEIVED`` reads ``GET <MUSTER_ERP_BASE_URL>/returns?status=RECEIVED``.
The response may be a JSON list, or an object holding the list under ``items``,
``data``, ``results``, ``records`` or ``value`` (OData). Pagination follows a ``next``
URL in the body (``next``, ``next_url``, ``@odata.nextLink``) or a ``Link`` header.

Unlike Stripe and Shopify, Muster cannot know which process wrote an ERP field, so it
does not add ``status_set_by``: the ERP must return its own provenance field, and the
source's eligibility rule names it. A record without one is simply ineligible.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urljoin

import httpx

from muster.connectors.base import ConnectorError, HttpConnector, iso, quarantine
from muster.connectors.shopify import NEXT_LINK

LIST_KEYS = ("items", "data", "results", "records", "value")
NEXT_KEYS = ("next", "next_url", "nextLink", "@odata.nextLink")
FREE_TEXT = ("note", "notes", "comment", "comments", "description", "message", "memo")


def normalise(item: Mapping[str, Any]) -> dict[str, Any]:
    record = dict(item)
    if "id" in record:
        record["id"] = str(record["id"])
    for name in ("updated_at", "modified_at", "last_modified", "lastModifiedDateTime"):
        stamp = iso(record.get(name))
        if stamp:
            record["updated_at"] = stamp
            break
    record["record_system"] = "erp"
    return quarantine(record, FREE_TEXT)


class ErpConnector(HttpConnector):
    name = "erp"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        auth_header: str = "authorization",
        auth_scheme: str = "Bearer",
        timeout: float = 15.0,
        max_pages: int = 10,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not base_url.startswith("https://") and not base_url.startswith("http://localhost"):
            raise ConnectorError("MUSTER_ERP_BASE_URL must use https", base_url=base_url)
        headers = {"accept": "application/json"}
        if api_key:
            headers[auth_header] = f"{auth_scheme} {api_key}".strip()
        super().__init__(
            base_url=base_url, headers=headers, timeout=timeout, max_pages=max_pages, client=client
        )

    async def records(
        self, resource: str, params: Mapping[str, str], limit: int
    ) -> list[dict[str, Any]]:
        if ".." in resource or resource.startswith(("http:", "https:")):
            raise ConnectorError("an ERP resource is a path under the base URL", resource=resource)
        out: list[dict[str, Any]] = []
        url: str | None = f"/{resource}"
        query: dict[str, Any] | None = dict(params)
        visited: set[str] = set()
        for _ in range(self.max_pages):
            if url is None:
                break
            response = await self.get(url, params=query)
            body = response.json()
            items, next_url = _unwrap(body)
            out.extend(normalise(item) for item in items if isinstance(item, Mapping))
            if len(out) >= limit:
                break
            if not next_url:
                match = NEXT_LINK.search(response.headers.get("link", ""))
                next_url = match.group(1) if match else None
            if next_url:
                next_url = urljoin(f"{self.base_url}/", next_url)
                # Never follow a pagination link off the configured host: the token
                # would go with it.
                if not next_url.startswith(self.base_url):
                    raise ConnectorError(
                        "the ERP's next page points at another host", next_url=next_url
                    )
                # A next link that repeats would page forever over the same records.
                if next_url in visited:
                    break
                visited.add(next_url)
            url, query = next_url, None
        return out[:limit]


def _unwrap(body: Any) -> tuple[list[Any], str | None]:
    if isinstance(body, list):
        return body, None
    if isinstance(body, Mapping):
        next_url = next((str(body[key]) for key in NEXT_KEYS if body.get(key)), None)
        for key in LIST_KEYS:
            if isinstance(body.get(key), list):
                return list(body[key]), next_url
    raise ConnectorError("the ERP did not return a list of records")
