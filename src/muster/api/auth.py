"""Authentication and roles.

Three ways in, in decreasing order of privilege clarity:

* an API key (workspace-scoped, hashed with a server-side pepper before storage);
* a console session cookie, issued after OIDC/SAML sign-in;
* development headers, which only work when ``dev_auth_enabled`` is set and are
  refused outright in production.

Roles are coarse and checked at the service layer, not sprinkled through routes:
admin, signer, reviewer, auditor, viewer, agent.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request

from muster.config import Settings
from muster.core.models import Role
from muster.errors import Forbidden, Unauthenticated
from muster.journal.db import Database, set_key_lookup, set_workspace
from muster.journal.repo import WorkspaceRepo

API_KEY_HEADER = "authorization"
WORKSPACE_HEADER = "x-muster-workspace"
ACTOR_HEADER = "x-muster-actor"
ROLES_HEADER = "x-muster-roles"
SESSION_COOKIE = "muster_session"
KEY_PREFIX = "msk_"


@dataclass(slots=True)
class Principal:
    """Who is calling, and what they may do."""

    workspace_id: str
    actor_id: str
    roles: list[str] = field(default_factory=list)
    kind: str = "api_key"
    key_id: str | None = None
    team: str = "default"

    def has(self, *roles: str) -> bool:
        return any(role in self.roles for role in roles)

    def require(self, *roles: str) -> None:
        if Role.ADMIN.value in self.roles:
            return
        if not self.has(*roles):
            raise Forbidden(
                f"this call requires one of {sorted(roles)}", actor=self.actor_id, has=self.roles
            )

    def as_dict(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "actor_id": self.actor_id,
            "roles": self.roles,
            "kind": self.kind,
            "team": self.team,
        }


def hash_key(raw_key: str, *, pepper: str) -> str:
    """Peppered SHA-256. A stolen database alone does not yield usable keys."""
    return hmac.new(pepper.encode(), raw_key.encode(), hashlib.sha256).hexdigest()


def generate_key() -> str:
    return f"{KEY_PREFIX}{secrets.token_urlsafe(32)}"


def sign_session(
    *,
    workspace_id: str,
    actor_id: str,
    roles: list[str],
    secret: str,
    ttl_seconds: int = 8 * 3600,
    now: float | None = None,
) -> str:
    """A compact signed session value for the console. No server-side session store.

    The expiry is inside the signed body, so a copied cookie stops working on time even
    if the browser that held it never deletes it.
    """
    expires = int((now if now is not None else time.time()) + ttl_seconds)
    body = f"{workspace_id}:{actor_id}:{','.join(sorted(roles))}:{expires}"
    signature = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}:{signature}"


def read_session(value: str, *, secret: str, now: float | None = None) -> Principal | None:
    parts = value.rsplit(":", 1)
    if len(parts) != 2:
        return None
    body, signature = parts
    expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return None
    pieces = body.split(":")
    if len(pieces) != 4 or not pieces[3].isdigit():
        return None
    workspace_id, actor_id, roles, expires = pieces
    if int(expires) < (now if now is not None else time.time()):
        return None
    return Principal(
        workspace_id=workspace_id,
        actor_id=actor_id,
        roles=[role for role in roles.split(",") if role],
        kind="session",
    )


class Authenticator:
    def __init__(self, *, database: Database, settings: Settings) -> None:
        self.database = database
        self.settings = settings

    async def authenticate(self, request: Request) -> Principal:
        header = request.headers.get(API_KEY_HEADER, "")
        token = ""
        if header.lower().startswith("bearer "):
            token = header[7:].strip()
        elif request.headers.get("x-api-key"):
            token = request.headers["x-api-key"].strip()

        if token:
            principal = await self._from_api_key(token)
            if principal is not None:
                return principal
            raise Unauthenticated("the API key is not recognised or has been revoked")

        cookie = request.cookies.get(SESSION_COOKIE)
        if cookie:
            principal = read_session(cookie, secret=self.settings.secret_key.get_secret_value())
            if principal is not None:
                return await self._hydrate(principal)
            raise Unauthenticated("the console session is invalid; sign in again")

        if self.settings.dev_auth_enabled and not self.settings.is_production:
            workspace_id = request.headers.get(WORKSPACE_HEADER)
            if workspace_id:
                roles = [
                    role.strip()
                    for role in request.headers.get(ROLES_HEADER, "admin").split(",")
                    if role.strip()
                ]
                return await self._hydrate(
                    Principal(
                        workspace_id=workspace_id,
                        actor_id=request.headers.get(ACTOR_HEADER, "dev@example.com"),
                        roles=roles,
                        kind="dev_headers",
                    )
                )

        raise Unauthenticated(
            "no credentials: send an API key as a bearer token, or sign in to the console"
        )

    async def from_api_key(self, token: str) -> Principal | None:
        """Public for the console's key sign-in, which exchanges a key for a session."""
        return await self._from_api_key(token)

    async def _from_api_key(self, token: str) -> Principal | None:
        digest = hash_key(token, pepper=self.settings.secret_key.get_secret_value())
        async with self.database.session() as session:
            repo = WorkspaceRepo(session)
            # The one lookup that cannot know its tenant in advance: the key says which
            # workspace it belongs to. Row-level security allows it through a read-only
            # policy on api_keys alone (0006), switched on for this statement and off
            # again before anything else runs, then the transaction is pinned to the
            # key's own workspace.
            await set_key_lookup(session, True)
            row = await repo.api_key_by_hash(digest)
            await set_key_lookup(session, False)
            if row is None:
                return None
            await set_workspace(session, row.workspace_id)
            await repo.touch_api_key(row.id)
            roles = [row.role]
            team = "default"
            actor_id = row.actor_id or f"key:{row.id}"
            if row.actor_id:
                actor = await repo.actor(workspace_id=row.workspace_id, actor_id=row.actor_id)
                if actor is not None:
                    roles = list((actor.roles or {}).get("roles", [])) or roles
                    team = actor.team
                    # A person is their email everywhere -- console, SSO, Slack, API key --
                    # so separation of duties compares like with like. Were a key to
                    # act as "AC_..." while the console acts as the email, one person
                    # could request a change with the key and approve it in the console.
                    actor_id = actor.email
            return Principal(
                workspace_id=row.workspace_id,
                actor_id=actor_id,
                roles=roles,
                kind="api_key",
                key_id=row.id,
                team=team,
            )

    async def _hydrate(self, principal: Principal) -> Principal:
        """Fill in team and canonical roles from the directory when the actor is known."""
        async with self.database.session(principal.workspace_id) as session:
            repo = WorkspaceRepo(session)
            actor = await repo.actor_by_email(
                workspace_id=principal.workspace_id, email=principal.actor_id
            )
            if actor is None:
                actor = await repo.actor(
                    workspace_id=principal.workspace_id, actor_id=principal.actor_id
                )
            if actor is not None:
                stored = list((actor.roles or {}).get("roles", []))
                return Principal(
                    workspace_id=principal.workspace_id,
                    actor_id=actor.email,
                    roles=principal.roles or stored,
                    kind=principal.kind,
                    team=actor.team,
                )
        return principal


__all__ = [
    "ACTOR_HEADER",
    "ROLES_HEADER",
    "SESSION_COOKIE",
    "WORKSPACE_HEADER",
    "Authenticator",
    "Principal",
    "generate_key",
    "hash_key",
    "read_session",
    "sign_session",
]
