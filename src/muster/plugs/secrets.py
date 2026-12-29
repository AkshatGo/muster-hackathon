"""Secret store.

Credentials never reach the agent and never sit in the journal. The data plane reads
them from a KMS-backed vault in production and from the environment in development; a
hybrid deployment keeps the whole store in the customer's own cloud.
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from typing import Any

import httpx

from muster.errors import ConfigError


class SecretStore(ABC):
    """Read-only access to named secrets."""

    @abstractmethod
    async def get(self, name: str) -> str: ...

    async def get_optional(self, name: str) -> str | None:
        try:
            return await self.get(name)
        except KeyError:
            return None

    def redact(self, value: str) -> str:
        return "***" if value else ""


class EnvSecretStore(SecretStore):
    """Development and container-injected secrets: ``MUSTER_SECRET_<NAME>``."""

    prefix = "MUSTER_SECRET_"

    def __init__(self, overrides: dict[str, str] | None = None) -> None:
        self._overrides = dict(overrides or {})

    async def get(self, name: str) -> str:
        if name in self._overrides:
            return self._overrides[name]
        key = f"{self.prefix}{name.upper().replace('-', '_')}"
        value = os.environ.get(key)
        if value is None:
            raise KeyError(f"secret {name!r} is not configured ({key} unset)")
        return value

    def put(self, name: str, value: str) -> None:
        self._overrides[name] = value


class VaultSecretStore(SecretStore):
    """HashiCorp Vault KV v2, the production path.

    Tokens are read from the environment so that the process never holds a long-lived
    credential in its own configuration file.
    """

    def __init__(
        self,
        *,
        address: str,
        token: str,
        mount: str = "secret",
        path_prefix: str = "muster",
        client: httpx.AsyncClient | None = None,
        timeout: float = 5.0,
    ) -> None:
        if not address or not token:
            raise ConfigError("Vault address and token are both required")
        self.address = address.rstrip("/")
        self.token = token
        self.mount = mount
        self.path_prefix = path_prefix.strip("/")
        self._client = client
        self.timeout = timeout
        self._cache: dict[str, str] = {}

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self._client

    async def get(self, name: str) -> str:
        if name in self._cache:
            return self._cache[name]
        client = await self._http()
        url = f"{self.address}/v1/{self.mount}/data/{self.path_prefix}/{name}"
        response = await client.get(url, headers={"X-Vault-Token": self.token})
        if response.status_code == 404:
            raise KeyError(f"secret {name!r} is not in Vault")
        response.raise_for_status()
        body: dict[str, Any] = response.json()
        value = body.get("data", {}).get("data", {}).get("value")
        if not isinstance(value, str):
            raise KeyError(f"secret {name!r} has no string value in Vault")
        self._cache[name] = value
        return value

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def default_store() -> SecretStore:
    address = os.environ.get("VAULT_ADDR")
    token = os.environ.get("VAULT_TOKEN")
    if address and token:
        return VaultSecretStore(address=address, token=token)
    return EnvSecretStore()
