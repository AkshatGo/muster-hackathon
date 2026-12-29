"""Workspace administration: tenants, people, API keys.

Kept small on purpose -- SSO and SCIM own identity in a real deployment, and these
endpoints exist for bootstrapping, self-hosted installs and the demo kit.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from muster.api.auth import generate_key, hash_key
from muster.api.deps import PrincipalDep, RuntimeDep
from muster.api.schemas import CreateActorRequest, CreateApiKeyRequest, CreateWorkspaceRequest
from muster.errors import Conflict, Forbidden
from muster.journal.repo import WorkspaceRepo

router = APIRouter(prefix="/v1/workspaces", tags=["workspaces"])


@router.post("", status_code=201)
async def create_workspace(
    body: CreateWorkspaceRequest, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    principal.require("admin")
    async with runtime.database.session() as session:
        workspace = await WorkspaceRepo(session).ensure(
            workspace_id=body.workspace_id, name=body.name
        )
    return {"workspace_id": workspace.id, "name": workspace.name}


@router.post("/{workspace_id}/actors", status_code=201)
async def create_actor(
    workspace_id: str,
    body: CreateActorRequest,
    runtime: RuntimeDep,
    principal: PrincipalDep,
) -> dict[str, Any]:
    principal.require("admin")
    _same_workspace(principal, workspace_id)
    async with runtime.database.session(workspace_id) as session:
        actor = await WorkspaceRepo(session).add_actor(
            workspace_id=workspace_id,
            email=body.email,
            roles=body.roles,
            display_name=body.display_name,
            team=body.team,
        )
    return {
        "actor_id": actor.id,
        "email": actor.email,
        "roles": (actor.roles or {}).get("roles", []),
        "team": actor.team,
    }


@router.get("/{workspace_id}/actors")
async def list_actors(
    workspace_id: str, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    principal.require("admin", "signer")
    _same_workspace(principal, workspace_id)
    async with runtime.database.read_session(workspace_id) as session:
        actors = await WorkspaceRepo(session).actors(workspace_id=workspace_id)
    return {
        "actors": [
            {
                "actor_id": actor.id,
                "email": actor.email,
                "roles": (actor.roles or {}).get("roles", []),
                "team": actor.team,
            }
            for actor in actors
        ]
    }


@router.post("/{workspace_id}/api-keys", status_code=201)
async def create_api_key(
    workspace_id: str,
    body: CreateApiKeyRequest,
    runtime: RuntimeDep,
    principal: PrincipalDep,
) -> dict[str, Any]:
    """Issue a key. The raw value is shown once; only a peppered hash is stored."""
    principal.require("admin")
    raw = generate_key()
    digest = hash_key(raw, pepper=runtime.settings.secret_key.get_secret_value())
    _same_workspace(principal, workspace_id)
    async with runtime.database.session(workspace_id) as session:
        repo = WorkspaceRepo(session)
        actor_id = None
        if body.actor_email:
            actor = await repo.actor_by_email(workspace_id=workspace_id, email=body.actor_email)
            actor_id = actor.id if actor else None
        key = await repo.create_api_key(
            workspace_id=workspace_id,
            name=body.name,
            role=body.role,
            key_hash=digest,
            actor_id=actor_id,
        )
    return {
        "key_id": key.id,
        "api_key": raw,
        "role": key.role,
        "note": "store this now; it cannot be retrieved again",
    }


@router.get("/{workspace_id}/api-keys")
async def list_api_keys(
    workspace_id: str, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """The live keys: name, role and last use, newest first. Never the keys themselves."""
    principal.require("admin")
    _same_workspace(principal, workspace_id)
    async with runtime.database.read_session(workspace_id) as session:
        keys = await WorkspaceRepo(session).api_keys(workspace_id=workspace_id)
    return {
        "api_keys": [
            {
                "key_id": key.id,
                "name": key.name,
                "role": key.role,
                "created_at": key.created_at.isoformat() if key.created_at else None,
                "last_used_at": key.last_used_at.isoformat() if key.last_used_at else None,
            }
            for key in keys
        ]
    }


@router.delete("/{workspace_id}/api-keys/{key_id}")
async def revoke_api_key(
    workspace_id: str, key_id: str, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    principal.require("admin")
    _same_workspace(principal, workspace_id)
    async with runtime.database.session(workspace_id) as session:
        await WorkspaceRepo(session).revoke_api_key(workspace_id=workspace_id, key_id=key_id)
    return {"key_id": key_id, "revoked": True}


@router.post("/{workspace_id}/sample-data", status_code=201)
async def load_sample_data(
    workspace_id: str, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Give a workspace with no records a made-up returns queue to try things on."""
    principal.require("admin")
    _same_workspace(principal, workspace_id)
    if await runtime.work_orders.sources(workspace_id=workspace_id):
        raise Conflict("this workspace already has records")
    from muster.demo import seed

    return await seed(runtime, workspace_id=workspace_id)


@router.get("/me")
async def whoami(principal: PrincipalDep) -> dict[str, Any]:
    """Who the caller is and what they may do, as Muster sees them."""
    identity: dict[str, Any] = principal.as_dict()
    return identity


def _same_workspace(principal: Any, workspace_id: str) -> None:
    """Admin of *this* workspace. Being admin somewhere is not authority everywhere: without
    this, an admin of one tenant could add themselves to another and issue its keys."""
    if principal.workspace_id != workspace_id:
        raise Forbidden(
            "you can only manage the workspace you are signed in to",
            workspace_id=workspace_id,
        )
