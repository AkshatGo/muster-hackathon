"""Self-serve accounts: the home page, sign-up, and a team page for each workspace.

Sign-up creates a private workspace and makes the person who created it its admin.
Workspaces are isolated by row-level security, so a new user sees only their own
data. Keys are shown once and stored only as peppered hashes, as everywhere else.
"""

from __future__ import annotations

import re
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from muster.api.auth import SESSION_COOKIE, Principal, generate_key, hash_key, sign_session
from muster.api.deps import Runtime, get_runtime
from muster.bootstrap import ADMIN_ROLES
from muster.core.models import Role
from muster.errors import Forbidden, NotFound, SignupProblem
from muster.journal.repo import WorkspaceRepo
from muster.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
PERSON_ROLES = {
    "signer": ["signer"],
    "reviewer": ["reviewer"],
    "auditor": ["auditor"],
    "admin": list(ADMIN_ROLES),
}

# Sign-ups per client address in the last hour. One process serves a small
# deployment; a larger one puts a rate limit at its edge as well.
_recent: dict[str, deque[float]] = defaultdict(deque)


def _allow_signup(address: str, limit: int) -> bool:
    now = time.monotonic()
    seen = _recent[address]
    while seen and now - seen[0] > 3600:
        seen.popleft()
    if len(seen) >= limit:
        return False
    seen.append(now)
    return True


def _slug(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "workspace"
    return f"{base}-{secrets.token_hex(3)}"


def set_session(response: Response, runtime: Runtime, *, principal: Principal) -> None:
    settings = runtime.settings
    response.set_cookie(
        SESSION_COOKIE,
        sign_session(
            workspace_id=principal.workspace_id,
            actor_id=principal.actor_id,
            roles=list(principal.roles),
            secret=settings.secret_key.get_secret_value(),
            ttl_seconds=int(settings.session_ttl.total_seconds()),
        ),
        httponly=True,
        samesite="lax",
        secure=settings.is_production or bool((settings.public_url or "").startswith("https")),
        max_age=int(settings.session_ttl.total_seconds()),
    )


def _signed_in_person(request: Request) -> Principal:
    from muster.console.routes import _principal

    return _principal(request)


def _require_admin(principal: Principal) -> None:
    if Role.ADMIN.value not in principal.roles:
        raise Forbidden("only a workspace admin can manage the team")


@dataclass(slots=True)
class NewWorkspace:
    """What sign-up hands back once. The keys are not stored and cannot be shown again."""

    workspace_id: str
    name: str
    email: str
    admin_key: str
    agent_key: str
    sample_data: bool

    @property
    def owner(self) -> Principal:
        return Principal(
            workspace_id=self.workspace_id, actor_id=self.email, roles=list(ADMIN_ROLES)
        )


async def open_workspace(
    request: Request, *, name: str, email: str, workspace_name: str, sample_data: bool
) -> NewWorkspace:
    """Create a private workspace and its owner. The page and the API both sign up here."""
    runtime = get_runtime(request)
    settings = runtime.settings
    if not settings.signup_enabled:
        raise NotFound("sign-up is not open on this deployment")
    name, email, workspace_name = name.strip(), email.strip().lower(), workspace_name.strip()
    if not EMAIL.match(email):
        raise SignupProblem("Enter a valid email address.", field="email")
    if not 1 <= len(workspace_name) <= 80:
        raise SignupProblem(
            "Give your workspace a name (up to 80 characters).", field="workspace_name"
        )
    if not 1 <= len(name) <= 120:
        raise SignupProblem("Enter your name.", field="name")
    if not _allow_signup(
        request.client.host if request.client else "?", settings.signup_limit_per_hour
    ):
        raise SignupProblem(
            "Too many workspaces created from this network in the last hour. Try later."
        )

    workspace_id = _slug(workspace_name)
    pepper = settings.secret_key.get_secret_value()
    admin_key, agent_key = generate_key(), generate_key()
    async with runtime.database.session(workspace_id) as session:
        repo = WorkspaceRepo(session)
        await repo.ensure(workspace_id=workspace_id, name=workspace_name)
        admin = await repo.add_actor(
            workspace_id=workspace_id, email=email, roles=list(ADMIN_ROLES), display_name=name
        )
        await repo.create_api_key(
            workspace_id=workspace_id,
            name=f"{email} (owner)",
            role="admin",
            key_hash=hash_key(admin_key, pepper=pepper),
            actor_id=admin.id,
        )
        await repo.create_api_key(
            workspace_id=workspace_id,
            name="first agent",
            role="agent",
            key_hash=hash_key(agent_key, pepper=pepper),
        )
    if sample_data:
        from muster.demo import seed

        await seed(runtime, workspace_id=workspace_id)
    logger.info("workspace created", workspace_id=workspace_id, sample_data=sample_data)
    return NewWorkspace(
        workspace_id=workspace_id,
        name=workspace_name,
        email=email,
        admin_key=admin_key,
        agent_key=agent_key,
        sample_data=sample_data,
    )


@router.get("/")
async def home(request: Request) -> Response:
    runtime = get_runtime(request)
    settings = runtime.settings
    if settings.signup_enabled:
        return templates.TemplateResponse(request=request, name="home.html", context={})
    return RedirectResponse(url="/console", status_code=307)


@router.get("/console/signup")
async def signup_form(request: Request) -> Response:
    if not get_runtime(request).settings.signup_enabled:
        return RedirectResponse(url="/console/login", status_code=303)
    return templates.TemplateResponse(
        request=request, name="signup.html", context={"error": "", "form": {}}
    )


@router.post("/console/signup")
async def signup(
    request: Request,
    name: str = Form(...),
    email: str = Form(...),
    workspace_name: str = Form(...),
    sample_data: str | None = Form(None),
) -> Response:
    runtime = get_runtime(request)
    try:
        created = await open_workspace(
            request,
            name=name,
            email=email,
            workspace_name=workspace_name,
            sample_data=bool(sample_data),
        )
    except SignupProblem as problem:
        return templates.TemplateResponse(
            request=request,
            name="signup.html",
            context={
                "error": problem.message,
                "form": {"name": name, "email": email, "workspace_name": workspace_name},
            },
            status_code=422,
        )

    response = templates.TemplateResponse(
        request=request,
        name="welcome.html",
        context={
            "workspace_id": created.workspace_id,
            "workspace_name": created.name,
            "admin_key": created.admin_key,
            "agent_key": created.agent_key,
            "base_url": (runtime.settings.public_url or str(request.base_url)).rstrip("/"),
            "sample_data": created.sample_data,
        },
    )
    response.headers["cache-control"] = "no-store"
    set_session(response, runtime, principal=created.owner)
    return response


async def _team_page(
    request: Request, principal: Principal, *, issued: dict[str, Any] | None = None, error: str = ""
) -> Response:
    runtime = get_runtime(request)
    async with runtime.database.read_session(principal.workspace_id) as session:
        repo = WorkspaceRepo(session)
        actors = await repo.actors(workspace_id=principal.workspace_id)
        keys = await repo.api_keys(workspace_id=principal.workspace_id)
    response = templates.TemplateResponse(
        request=request,
        name="team.html",
        context={
            "principal": principal,
            "actors": [
                {"email": a.email, "roles": (a.roles or {}).get("roles", []), "id": a.id}
                for a in actors
            ],
            "keys": [
                {
                    "id": k.id,
                    "name": k.name,
                    "role": k.role,
                    "last_used_at": k.last_used_at,
                    "created_at": k.created_at,
                }
                for k in keys
            ],
            "issued": issued,
            "error": error,
            "base_url": (runtime.settings.public_url or str(request.base_url)).rstrip("/"),
        },
        status_code=422 if error else 200,
    )
    response.headers["cache-control"] = "no-store"
    return response


@router.get("/console/team")
async def team(request: Request) -> Response:
    principal = _signed_in_person(request)
    _require_admin(principal)
    return await _team_page(request, principal)


@router.post("/console/team/people")
async def add_person(request: Request, email: str = Form(...), role: str = Form(...)) -> Response:
    principal = _signed_in_person(request)
    _require_admin(principal)
    email = email.strip().lower()
    if not EMAIL.match(email) or role not in PERSON_ROLES:
        return await _team_page(request, principal, error="Enter an email and pick a role.")
    runtime = get_runtime(request)
    raw = generate_key()
    async with runtime.database.session(principal.workspace_id) as session:
        repo = WorkspaceRepo(session)
        actor = await repo.add_actor(
            workspace_id=principal.workspace_id, email=email, roles=PERSON_ROLES[role]
        )
        await repo.create_api_key(
            workspace_id=principal.workspace_id,
            name=email,
            role="admin" if role == "admin" else role,
            key_hash=hash_key(raw, pepper=runtime.settings.secret_key.get_secret_value()),
            actor_id=actor.id,
        )
    return await _team_page(
        request, principal, issued={"for": f"{email} ({role})", "key": raw, "person": True}
    )


@router.post("/console/team/agent-keys")
async def add_agent_key(request: Request, name: str = Form(...)) -> Response:
    principal = _signed_in_person(request)
    _require_admin(principal)
    name = name.strip()[:80]
    if not name:
        return await _team_page(request, principal, error="Name the agent this key is for.")
    runtime = get_runtime(request)
    raw = generate_key()
    async with runtime.database.session(principal.workspace_id) as session:
        await WorkspaceRepo(session).create_api_key(
            workspace_id=principal.workspace_id,
            name=name,
            role="agent",
            key_hash=hash_key(raw, pepper=runtime.settings.secret_key.get_secret_value()),
        )
    return await _team_page(
        request, principal, issued={"for": f"agent: {name}", "key": raw, "person": False}
    )


@router.post("/console/team/keys/{key_id}/revoke")
async def revoke_key(request: Request, key_id: str) -> Response:
    principal = _signed_in_person(request)
    _require_admin(principal)
    runtime = get_runtime(request)
    async with runtime.database.session(principal.workspace_id) as session:
        await WorkspaceRepo(session).revoke_api_key(
            workspace_id=principal.workspace_id, key_id=key_id
        )
    return RedirectResponse(url="/console/team", status_code=303)
