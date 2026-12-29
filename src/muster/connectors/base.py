"""What every connector shares: query parsing, HTTP with retries, record hygiene."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl

import httpx

from muster.core.records import FREE_TEXT_MARKER
from muster.errors import MusterError

RETRYABLE = {429, 500, 502, 503, 504}


class ConnectorError(MusterError):
    """A system of record could not be read. Nothing is built from a partial answer."""

    code = "connector_error"
    http_status = 502


@dataclass(frozen=True, slots=True)
class ConnectorQuery:
    connector: str
    resource: str
    params: dict[str, str] = field(default_factory=dict)


def parse_query(query: str) -> ConnectorQuery | None:
    """``stripe:charges?limit=5`` -> ConnectorQuery; anything else -> None."""
    head, sep, rest = query.strip().partition(":")
    if not sep or not head or not head.isidentifier() or rest.startswith("//"):
        return None
    resource, _, raw = rest.partition("?")
    resource = resource.strip().strip("/")
    if not resource:
        return None
    return ConnectorQuery(
        connector=head.lower(),
        resource=resource,
        params=dict(parse_qsl(raw, keep_blank_values=False)),
    )


def iso(value: Any) -> str | None:
    """A Unix timestamp or ISO string as timezone-aware ISO 8601."""
    if value is None or value == "":
        return None
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value, tz=UTC).isoformat()
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.isoformat() if parsed.tzinfo else None
    return None


def quarantine(record: dict[str, Any], keys: Sequence[str]) -> dict[str, Any]:
    """Move free-text keys under ``free_text`` so no mapping can read them."""
    moved = {
        key: record.pop(key) for key in keys if key in record and record[key] not in (None, "")
    }
    for key in keys:
        record.pop(key, None)
    if moved:
        record[FREE_TEXT_MARKER] = moved
    return record


class HttpConnector:
    """A small, careful HTTP client: timeouts, bounded retries, no partial results."""

    name = "http"

    def __init__(
        self,
        *,
        base_url: str,
        headers: Mapping[str, str] | None = None,
        timeout: float = 15.0,
        max_pages: int = 10,
        max_attempts: int = 3,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = dict(headers or {})
        self.timeout = timeout
        self.max_pages = max(1, max_pages)
        self.max_attempts = max(1, max_attempts)
        self._client = client
        self._owns_client = client is None

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self._client

    async def get(self, url: str, *, params: Mapping[str, Any] | None = None) -> httpx.Response:
        client = await self._http()
        full = url if url.startswith("http") else f"{self.base_url}/{url.lstrip('/')}"
        last: str = ""
        for attempt in range(1, self.max_attempts + 1):
            try:
                response = await client.get(full, params=params, headers=self.headers)
            except httpx.HTTPError as exc:
                last = f"{type(exc).__name__}: {str(exc)[:200]}"
            else:
                if response.status_code < 300:
                    return response
                last = f"HTTP {response.status_code}"
                if response.status_code not in RETRYABLE:
                    break
                retry_after = response.headers.get("retry-after")
                if retry_after and retry_after.replace(".", "", 1).isdigit():
                    await asyncio.sleep(min(float(retry_after), 10.0))
                    continue
            if attempt < self.max_attempts:
                await asyncio.sleep(min(0.25 * 2**attempt, 4.0))
        raise ConnectorError(
            f"{self.name} could not be read: {last}", connector=self.name, url=full.split("?")[0]
        )

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def records(
        self, resource: str, params: Mapping[str, str], limit: int
    ) -> list[dict[str, Any]]:  # pragma: no cover - interface
        raise NotImplementedError
