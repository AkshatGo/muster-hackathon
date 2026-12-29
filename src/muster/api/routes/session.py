"""Signing up, signing in and signing out, for the website.

The session is the same signed cookie the console uses. Keys travel once, in the request
that exchanges one for a session or in the reply that creates it, and are never stored
by the page.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response

from muster.api.auth import SESSION_COOKIE, Principal, read_session
from muster.api.deps import PrincipalDep, RuntimeDep
from muster.api.schemas import SignInRequest, SignUpRequest
from muster.console.accounts import open_workspace, set_session
from muster.core.models import Role
from muster.errors import NotFound, Unauthenticated
from muster.journal.repo import WorkspaceRepo

router = APIRouter(prefix="/v1", tags=["session"])


@router.get("/site")
async def site(request: Request, runtime: RuntimeDep) -> dict[str, Any]:
    """What this deployment offers a visitor. Public: the page asks before anyone signs in."""
    settings = runtime.settings
    cookie = request.cookies.get(SESSION_COOKIE, "")
    return {
        "signed_in": read_session(cookie, secret=settings.secret_key.get_secret_value())
        is not None,
        "signup_open": settings.signup_enabled,
        "sso": bool(settings.oidc_issuer),
        # Only a laptop runs without sign-in, so only there can the demo be opened directly.
        "demo_without_sign_in": settings.dev_auth_enabled and not settings.is_production,
    }


async def _describe(runtime: RuntimeDep, principal: Principal) -> dict[str, Any]:
    async with runtime.database.read_session(principal.workspace_id) as session:
        try:
            workspace = await WorkspaceRepo(session).get(principal.workspace_id)
        except NotFound as exc:
            raise Unauthenticated("that workspace no longer exists; sign in again") from exc
    return {
        "workspace_id": principal.workspace_id,
        "workspace_name": workspace.name,
        "email": principal.actor_id,
        "roles": principal.roles,
    }


@router.post("/signup", status_code=201)
async def sign_up(
    body: SignUpRequest, request: Request, response: Response, runtime: RuntimeDep
) -> dict[str, Any]:
    """Create a private workspace, sign its owner in and show both keys, once."""
    created = await open_workspace(
        request,
        name=body.name,
        email=body.email,
        workspace_name=body.workspace_name,
        sample_data=body.sample_data,
    )
    response.headers["cache-control"] = "no-store"
    set_session(response, runtime, principal=created.owner)
    return {
        "workspace_id": created.workspace_id,
        "workspace_name": created.name,
        "admin_key": created.admin_key,
        "agent_key": created.agent_key,
        "sample_data": created.sample_data,
    }


@router.post("/session")
async def sign_in(
    body: SignInRequest, request: Request, response: Response, runtime: RuntimeDep
) -> dict[str, Any]:
    """Exchange a person's own key for a session. Agent keys are refused."""
    principal = await request.app.state.authenticator.from_api_key(body.api_key)
    if principal is None:
        raise Unauthenticated("that key is not recognised or has been revoked")
    if principal.roles == [Role.AGENT.value] or principal.actor_id.startswith("key:"):
        raise Unauthenticated("that is an agent's key; sign in with a person's key")
    described = await _describe(runtime, principal)
    set_session(response, runtime, principal=principal)
    return described


@router.get("/session")
async def current(runtime: RuntimeDep, principal: PrincipalDep) -> dict[str, Any]:
    """Who is signed in, and to which workspace."""
    return await _describe(runtime, principal)


@router.delete("/session")
async def sign_out(response: Response) -> dict[str, Any]:
    """Sign this browser out."""
    response.delete_cookie(SESSION_COOKIE)
    return {"signed_out": True}
