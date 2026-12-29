"""Console routes."""

from __future__ import annotations

import hmac
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from muster.api.auth import SESSION_COOKIE, Principal, read_session, sign_session
from muster.api.deps import Runtime, get_runtime
from muster.console import oidc
from muster.core.models import Role
from muster.core.money import DEFAULT_CURRENCY, format_money
from muster.errors import MusterError, Unauthenticated
from muster.journal.repo import WorkspaceRepo

router = APIRouter(prefix="/console", tags=["console"], include_in_schema=False)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["money"] = format_money


def _principal(request: Request) -> Principal:
    runtime = get_runtime(request)
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie:
        found = read_session(cookie, secret=runtime.settings.secret_key.get_secret_value())
        if found is not None:
            return found
    raise Unauthenticated("sign in to the console")


def _can(principal: Principal, *roles: str) -> bool:
    return Role.ADMIN.value in principal.roles or any(role in principal.roles for role in roles)


@router.get("/login")
async def login_form(request: Request) -> HTMLResponse:
    runtime = get_runtime(request)
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "oidc": bool(runtime.settings.oidc_issuer),
            "dev": runtime.settings.dev_auth_enabled and not runtime.settings.is_production,
            "workspace": request.query_params.get("workspace", "demo"),
            "error": request.query_params.get("error", "")[:200],
            "issuer": runtime.settings.oidc_issuer,
            "signup": runtime.settings.signup_enabled,
        },
    )


@router.post("/login")
async def login(
    request: Request,
    workspace_id: str = Form(...),
    email: str = Form(...),
) -> RedirectResponse:
    """Development sign-in.

    In a real deployment the console sits behind SSO: the OIDC/SAML callback issues the
    same signed session. This form is refused outright in production.
    """
    runtime = get_runtime(request)
    if not runtime.settings.dev_auth_enabled or runtime.settings.is_production:
        raise Unauthenticated("password-less sign-in is disabled; use SSO")
    async with runtime.database.session(workspace_id) as session:
        repo = WorkspaceRepo(session)
        actor = await repo.actor_by_email(workspace_id=workspace_id, email=email)
        roles = list((actor.roles or {}).get("roles", [])) if actor else ["reviewer"]
    return _signed_in(runtime, workspace_id=workspace_id, actor_id=email, roles=roles)


def _signed_in(
    runtime: Runtime, *, workspace_id: str, actor_id: str, roles: list[str]
) -> RedirectResponse:
    settings = runtime.settings
    value = sign_session(
        workspace_id=workspace_id,
        actor_id=actor_id,
        roles=roles,
        secret=settings.secret_key.get_secret_value(),
        ttl_seconds=int(settings.session_ttl.total_seconds()),
    )
    response = RedirectResponse(url="/console", status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        value,
        httponly=True,
        samesite="lax",
        secure=settings.is_production or bool((settings.public_url or "").startswith("https")),
        max_age=int(settings.session_ttl.total_seconds()),
    )
    return response


@router.post("/login/key")
async def login_with_key(request: Request, api_key: str = Form(...)) -> RedirectResponse:
    """Exchange a person's own API key for a console session.

    Allowed in production: the key is already a credential for exactly this person and
    these roles, and it is checked the same way an API call's would be. Agent keys are
    refused, because the console is where people decide, not where agents do.
    """
    runtime = get_runtime(request)
    authenticator = request.app.state.authenticator
    principal = await authenticator.from_api_key(api_key.strip())
    if principal is None:
        raise Unauthenticated("that API key is not recognised or has been revoked")
    if principal.roles == [Role.AGENT.value] or principal.actor_id.startswith("key:"):
        raise Unauthenticated("agent keys cannot sign in to the console")
    return _signed_in(
        runtime,
        workspace_id=principal.workspace_id,
        actor_id=principal.actor_id,
        roles=list(principal.roles),
    )


@router.get("/oidc/start")
async def oidc_start(request: Request, workspace: str = "demo") -> RedirectResponse:
    runtime = get_runtime(request)
    settings = runtime.settings
    async with httpx.AsyncClient() as client:
        config = await oidc.discover(settings, client)
    url, pending = oidc.start(settings, config, workspace_id=workspace.strip())
    response = RedirectResponse(url=url, status_code=303)
    response.set_cookie(
        oidc.STATE_COOKIE,
        oidc.pack(pending, secret=settings.secret_key.get_secret_value()),
        httponly=True,
        samesite="lax",
        secure=settings.is_production or bool((settings.public_url or "").startswith("https")),
        max_age=oidc.STATE_TTL_SECONDS,
        path="/console/oidc",
    )
    return response


@router.get("/oidc/callback")
async def oidc_callback(
    request: Request, code: str = "", state: str = "", error: str = ""
) -> RedirectResponse:
    runtime = get_runtime(request)
    settings = runtime.settings
    if error:
        raise Unauthenticated(f"the identity provider declined the sign-in: {error[:100]}")
    cookie = request.cookies.get(oidc.STATE_COOKIE, "")
    pending = oidc.unpack(cookie, secret=settings.secret_key.get_secret_value())
    if not code or not hmac.compare_digest(state, pending.state):
        raise Unauthenticated("the sign-in response does not match this browser; start again")
    async with httpx.AsyncClient() as client:
        config = await oidc.discover(settings, client)
        email = await oidc.finish(settings, config, client, code=code, pending=pending)
    async with runtime.database.session(pending.workspace_id) as session:
        actor = await WorkspaceRepo(session).actor_by_email(
            workspace_id=pending.workspace_id, email=email
        )
    if actor is None:
        raise Unauthenticated(
            f"{email} is not a member of workspace {pending.workspace_id}; ask an admin"
        )
    response = _signed_in(
        runtime,
        workspace_id=pending.workspace_id,
        actor_id=actor.email,
        roles=list((actor.roles or {}).get("roles", [])),
    )
    response.delete_cookie(oidc.STATE_COOKIE, path="/console/oidc")
    return response


@router.post("/logout")
async def logout() -> RedirectResponse:
    response = RedirectResponse(url="/console/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response


@router.get("")
async def dashboard(request: Request) -> HTMLResponse:
    principal = _principal(request)
    runtime = get_runtime(request)
    cards = await runtime.review.queue(
        workspace_id=principal.workspace_id, reviewer_id=principal.actor_id, limit=20
    )
    drafts = await runtime.work_orders.recent(
        workspace_id=principal.workspace_id, status="DRAFT", limit=10
    )
    signed = await runtime.work_orders.recent(
        workspace_id=principal.workspace_id, status="SIGNED", limit=10
    )
    board = await runtime.scoreboard.scoreboard(workspace_id=principal.workspace_id)
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "principal": principal,
            "cards": [card for card in cards if not card.get("capped")],
            "capped": next((card for card in cards if card.get("capped")), None),
            "drafts": drafts,
            "signed": signed,
            "board": board,
            "can_sign": _can(principal, Role.SIGNER.value),
        },
    )


@router.get("/work-orders/{work_order_id}")
async def sign_screen(request: Request, work_order_id: str) -> HTMLResponse:
    """The sign screen: the whole plan, once, with every line's provenance."""
    principal = _principal(request)
    runtime = get_runtime(request)
    detail = await runtime.work_orders.detail(
        workspace_id=principal.workspace_id, work_order_id=work_order_id
    )
    lines = detail["work_order"]["lines"]
    total = sum(float(line["limits"]["max_amount"] or 0) * line["uses"] for line in lines)
    return templates.TemplateResponse(
        request=request,
        name="sign.html",
        context={
            "principal": principal,
            "wo": detail["work_order"],
            "rejected": detail["rejected_records"],
            "verifies": detail["signature_verifies"],
            "ceiling": total,
            "currency": lines[0]["limits"]["currency"] if lines else DEFAULT_CURRENCY,
            "can_sign": _can(principal, Role.SIGNER.value),
        },
    )


@router.post("/work-orders/{work_order_id}/sign")
async def do_sign(
    request: Request, work_order_id: str, expected_hash: str = Form(default="")
) -> RedirectResponse:
    principal = _principal(request)
    runtime = get_runtime(request)
    await runtime.work_orders.sign(
        workspace_id=principal.workspace_id,
        work_order_id=work_order_id,
        signer=principal.actor_id,
        signer_roles=principal.roles,
        expected_hash=expected_hash or None,
    )
    return RedirectResponse(url=f"/console/work-orders/{work_order_id}", status_code=303)


@router.get("/cards")
async def cards(request: Request) -> HTMLResponse:
    principal = _principal(request)
    runtime = get_runtime(request)
    queue = await runtime.review.queue(
        workspace_id=principal.workspace_id, reviewer_id=principal.actor_id, limit=50
    )
    return templates.TemplateResponse(
        request=request,
        name="cards.html",
        context={
            "principal": principal,
            "cards": [card for card in queue if not card.get("capped")],
            "capped": next((card for card in queue if card.get("capped")), None),
        },
    )


@router.get("/cards/{amendment_id}")
async def card(request: Request, amendment_id: str) -> HTMLResponse:
    """One card: the difference, the record facts first, untrusted text as a quote."""
    principal = _principal(request)
    runtime = get_runtime(request)
    detail = await runtime.review.get(
        workspace_id=principal.workspace_id, amendment_id=amendment_id
    )
    return templates.TemplateResponse(
        request=request,
        name="card.html",
        context={
            "principal": principal,
            "card": detail,
            "can_decide": _can(principal, Role.REVIEWER.value, Role.SIGNER.value),
            "is_requester": detail.get("requested_by") == principal.actor_id,
        },
    )


@router.post("/cards/{amendment_id}/decide")
async def decide(
    request: Request,
    amendment_id: str,
    decision: str = Form(...),
    note: str = Form(default=""),
    seconds_spent: float = Form(default=0.0),
) -> HTMLResponse:
    principal = _principal(request)
    runtime = get_runtime(request)
    try:
        result = await runtime.review.decide(
            workspace_id=principal.workspace_id,
            amendment_id=amendment_id,
            actor=principal.actor_id,
            actor_roles=principal.roles,
            decision=decision,
            note=note or None,
            seconds_spent=seconds_spent or None,
        )
        error = None
    except MusterError as exc:
        result = {}
        error = exc.message
    detail = await runtime.review.get(
        workspace_id=principal.workspace_id, amendment_id=amendment_id
    )
    return templates.TemplateResponse(
        request=request,
        name="decided.html",
        context={
            "principal": principal,
            "card": detail,
            "result": result,
            "error": error,
            # Only after the decision is the reviewer told it was a drill, and why.
            "debrief": result.get("drill_debrief"),
        },
    )


@router.get("/scoreboard")
async def scoreboard(request: Request) -> HTMLResponse:
    principal = _principal(request)
    runtime = get_runtime(request)
    board = await runtime.scoreboard.scoreboard(workspace_id=principal.workspace_id)
    metrics = await runtime.scoreboard.metrics(workspace_id=principal.workspace_id)
    return templates.TemplateResponse(
        request=request,
        name="scoreboard.html",
        context={"principal": principal, "board": board, "metrics": metrics},
    )


@router.get("/me")
async def me(request: Request) -> HTMLResponse:
    """A reviewer's own drill score and history. Nobody else sees this page's numbers."""
    principal = _principal(request)
    runtime = get_runtime(request)
    score = await runtime.scoreboard.reviewer_view(
        workspace_id=principal.workspace_id, reviewer_id=principal.actor_id
    )
    drills = await runtime.drills.drills_for_reviewer(
        workspace_id=principal.workspace_id, reviewer_id=principal.actor_id
    )
    return templates.TemplateResponse(
        request=request,
        name="me.html",
        context={"principal": principal, "score": score, "drills": drills},
    )


def context_defaults(runtime: Runtime) -> dict[str, Any]:
    return {"environment": runtime.settings.environment}
