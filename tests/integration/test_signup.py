"""Self-serve sign-up: a stranger can create a private workspace and run it."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from muster.api.app import create_app
from muster.api.auth import Authenticator
from muster.api.deps import Runtime
from muster.config import Settings
from muster.console import accounts

KEY = re.compile(r"msk_[A-Za-z0-9_\-]+")


async def _client(settings: Settings, runtime: Runtime) -> AsyncClient:
    app = create_app(settings=settings, runtime=runtime)
    app.state.runtime = runtime
    app.state.authenticator = Authenticator(database=runtime.database, settings=settings)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://muster.test")


@pytest_asyncio.fixture
async def site(settings: Settings, runtime: Runtime) -> AsyncIterator[AsyncClient]:
    accounts._recent.clear()
    open_settings = settings.model_copy(update={"signup_enabled": True})
    runtime.settings = open_settings
    async with await _client(open_settings, runtime) as client:
        yield client


async def _sign_up(client: AsyncClient, *, email: str = "meera@shop.in", sample: bool = True):
    data = {"name": "Meera", "email": email, "workspace_name": "Meera's Store"}
    if sample:
        data["sample_data"] = "1"
    return await client.post("/console/signup", data=data)


@pytest.mark.asyncio
async def test_home_page_invites_sign_up(site: AsyncClient) -> None:
    page = await site.get("/")
    assert page.status_code == 200
    assert "/console/signup" in page.text


@pytest.mark.asyncio
async def test_sign_up_creates_a_private_workspace_and_signs_in(site: AsyncClient) -> None:
    page = await _sign_up(site)
    assert page.status_code == 200
    admin_key, agent_key = KEY.findall(page.text)[:2]
    assert page.headers["cache-control"] == "no-store"

    # Signed in already: the console opens, and the Team page is theirs.
    assert (await site.get("/console")).status_code == 200
    team = await site.get("/console/team")
    assert team.status_code == 200 and "meera@shop.in" in team.text

    # The keys work: the owner's signs in again, the agent's does not.
    site.cookies.clear()
    signed = await site.post("/console/login/key", data={"api_key": admin_key})
    assert signed.status_code == 303
    site.cookies.clear()
    refused = await site.post("/console/login/key", data={"api_key": agent_key})
    assert refused.status_code == 401
    # ... and the agent key authenticates against the API, inside its own workspace.
    me = await site.get("/v1/workspaces/me", headers={"authorization": f"Bearer {agent_key}"})
    assert me.status_code == 200
    assert me.json()["workspace_id"].startswith("meera-s-store-")


@pytest.mark.asyncio
async def test_two_sign_ups_never_share_a_workspace(site: AsyncClient) -> None:
    first = KEY.findall((await _sign_up(site, email="a@one.in", sample=False)).text)[0]
    second = KEY.findall((await _sign_up(site, email="b@two.in", sample=False)).text)[0]
    ws = []
    for key in (first, second):
        me = await site.get("/v1/workspaces/me", headers={"authorization": f"Bearer {key}"})
        ws.append(me.json()["workspace_id"])
    assert ws[0] != ws[1]


@pytest.mark.asyncio
async def test_admin_invites_a_person_and_revokes_a_key(
    site: AsyncClient, runtime: Runtime
) -> None:
    await _sign_up(site, sample=False)
    page = await site.post(
        "/console/team/people", data={"email": "ravi@shop.in", "role": "reviewer"}
    )
    assert page.status_code == 200
    ravi_key = KEY.findall(page.text)[0]

    agent = await site.post("/console/team/agent-keys", data={"name": "support-bot"})
    bot_key = KEY.findall(agent.text)[0]

    # The reviewer can sign in but cannot manage the team.
    reviewer = await _client(runtime.settings, runtime)
    async with reviewer:
        assert (
            await reviewer.post("/console/login/key", data={"api_key": ravi_key})
        ).status_code == 303
        assert (await reviewer.get("/console/team")).status_code == 403

    # Revoking a key switches it off at once.
    keys = re.findall(r"/console/team/keys/([^/]+)/revoke", agent.text)
    for found in keys:
        await site.post(f"/console/team/keys/{found}/revoke")
    gone = await site.get("/v1/workspaces/me", headers={"authorization": f"Bearer {bot_key}"})
    assert gone.status_code == 401


@pytest.mark.asyncio
async def test_bad_input_and_flooding_are_refused(site: AsyncClient) -> None:
    bad = await site.post(
        "/console/signup", data={"name": "x", "email": "not-an-email", "workspace_name": "w"}
    )
    assert bad.status_code == 422
    for _ in range(5):
        assert (await _sign_up(site, sample=False)).status_code == 200
    assert (await _sign_up(site, sample=False)).status_code == 422


@pytest.mark.asyncio
async def test_sign_up_is_closed_unless_switched_on(settings: Settings, runtime: Runtime) -> None:
    async with await _client(settings, runtime) as client:
        assert (await client.get("/", follow_redirects=False)).headers["location"] == "/console"
        assert (await client.get("/console/signup", follow_redirects=False)).status_code == 303
        posted = await client.post(
            "/console/signup", data={"name": "M", "email": "m@x.in", "workspace_name": "W"}
        )
        assert posted.status_code == 404
