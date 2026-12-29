"""The fetcher a deployment uses: connectors by query prefix, seeded records otherwise."""

from __future__ import annotations

from typing import Any

from muster.config import Settings
from muster.connectors.base import ConnectorError, HttpConnector, parse_query
from muster.connectors.erp import ErpConnector
from muster.connectors.shopify import ShopifyConnector
from muster.connectors.stripe import StripeConnector
from muster.core.records import RecordSource
from muster.services.workorders import RecordFetcher


class ConnectorRecordFetcher(RecordFetcher):
    """Routes ``stripe:``, ``shopify:`` and ``erp:`` queries to their connector.

    A source that names a connector which is not configured fails closed: building a
    work order from nothing would look like "no eligible records", which is the wrong
    answer to give a signer.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        fallback: RecordFetcher,
        connectors: dict[str, HttpConnector] | None = None,
    ) -> None:
        self.settings = settings
        self.fallback = fallback
        self._connectors: dict[str, HttpConnector] = dict(connectors or {})

    def configured(self) -> list[str]:
        names = set(self._connectors)
        if self.settings.stripe_api_key:
            names.add("stripe")
        if self.settings.shopify_shop_domain and self.settings.shopify_access_token:
            names.add("shopify")
        if self.settings.erp_base_url:
            names.add("erp")
        return sorted(names)

    def connector(self, name: str) -> HttpConnector:
        if name in self._connectors:
            return self._connectors[name]
        settings = self.settings
        common: dict[str, Any] = {
            "timeout": settings.connector_timeout_seconds,
            "max_pages": settings.connector_max_pages,
        }
        built: HttpConnector
        if name == "stripe" and settings.stripe_api_key:
            built = StripeConnector(
                api_key=settings.stripe_api_key.get_secret_value(),
                base_url=settings.stripe_api_base,
                **common,
            )
        elif name == "shopify" and settings.shopify_shop_domain and settings.shopify_access_token:
            built = ShopifyConnector(
                shop_domain=settings.shopify_shop_domain,
                access_token=settings.shopify_access_token.get_secret_value(),
                api_version=settings.shopify_api_version,
                **common,
            )
        elif name == "erp" and settings.erp_base_url:
            built = ErpConnector(
                base_url=settings.erp_base_url,
                api_key=settings.erp_api_key.get_secret_value() if settings.erp_api_key else None,
                auth_header=settings.erp_auth_header,
                auth_scheme=settings.erp_auth_scheme,
                **common,
            )
        else:
            raise ConnectorError(
                f"record source names the {name!r} connector, which is not configured",
                connector=name,
                configured=self.configured(),
            )
        self._connectors[name] = built
        return built

    async def fetch(
        self, *, source: RecordSource, workspace_id: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        parsed = parse_query(source.query)
        if parsed is None:
            if ":" in source.query:
                raise ConnectorError("malformed connector query")
            return await self.fallback.fetch(source=source, workspace_id=workspace_id, limit=limit)
        return await self.connector(parsed.connector).records(parsed.resource, parsed.params, limit)

    async def aclose(self) -> None:
        for connector in self._connectors.values():
            await connector.aclose()
