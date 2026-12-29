"""The live approval: a person decides the card, then any other amount is refused."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from muster.api.app import create_app
from muster.api.auth import Authenticator
from muster.api.deps import Runtime
from muster.config import Settings

HEADERS = {"x-muster-workspace": "shield", "x-muster-actor": "judge@example.com"}
APPROVALS = "/v1/shield/approvals"


def _app(settings: Settings, runtime: Runtime):
    app = create_app(settings=settings, runtime=runtime)
    app.state.runtime = runtime
    app.state.authenticator = Authenticator(database=runtime.database, settings=settings)
    return app


@pytest_asyncio.fixture
async def client(settings: Settings, runtime: Runtime) -> AsyncIterator[AsyncClient]:
    app = _app(settings, runtime)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://muster.test", headers=HEADERS
    ) as http:
        yield http
    await app.state.approval_desk.aclose()


async def _try(client: AsyncClient, approval: str, amount: str) -> dict:
    response = await client.post(f"{APPROVALS}/{approval}:try", json={"amount": amount})
    assert response.status_code == 200, response.text
    return response.json()


async def test_only_the_approved_amount_runs_and_only_once(client: AsyncClient) -> None:
    opened = (await client.post(APPROVALS)).json()
    assert opened["status"] == "PENDING"
    assert opened["payments"] == []

    approved = await client.post(f"{APPROVALS}/{opened['id']}/approve")
    assert approved.json()["status"] == "APPROVED"

    for amount in ("450", "45.01", "1"):
        tried = await _try(client, opened["id"], amount)
        assert tried["attempt"]["verdict"] == "blocked"
        assert tried["attempt"]["code"] == "binding_mismatch"
        assert tried["payments"] == []

    first = await _try(client, opened["id"], "45")
    assert first["attempt"]["verdict"] == "executed"
    assert first["attempt"]["paid_now"] is True
    again = await _try(client, opened["id"], "45")
    assert again["attempt"]["paid_now"] is False
    assert again["decision"] == "approve"
    assert again["payments"] == [{"target": "order:1009", "amount": "45.00"}]


@pytest.mark.parametrize("decision", [None, "reject"])
async def test_nothing_is_paid_without_an_approval(
    client: AsyncClient, decision: str | None
) -> None:
    opened = (await client.post(APPROVALS)).json()
    if decision:
        await client.post(f"{APPROVALS}/{opened['id']}/{decision}")
    tried = await _try(client, opened["id"], "45")
    assert tried["attempt"]["verdict"] != "executed"
    assert tried["payments"] == []


async def test_another_workspace_cannot_touch_it(client: AsyncClient) -> None:
    opened = (await client.post(APPROVALS)).json()
    other = await client.post(
        f"{APPROVALS}/{opened['id']}/approve", headers={"x-muster-workspace": "other"}
    )
    assert other.status_code == 404


async def test_the_card_is_in_hindi_when_asked(client: AsyncClient) -> None:
    opened = (await client.post(APPROVALS, params={"lang": "hi"})).json()
    assert opened["card"]["language"] == "hi"
    shown = (await client.get(f"{APPROVALS}/{opened['id']}")).json()
    assert shown["card"]["language"] == "en"
