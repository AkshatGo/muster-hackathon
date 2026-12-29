"""The MCP server, the console screens and the schema-drift guard."""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient

from muster.api.routes.mcp import PROTOCOL_VERSION


async def _signed_task(api: AsyncClient) -> dict[str, Any]:
    built = (await api.post("/v1/work-orders:build", json={"source_id": "returns_queue"})).json()
    work_order_id = built["work_order"]["id"]
    await api.post(f"/v1/work-orders/{work_order_id}:sign", json={})
    started = (await api.post("/v1/tasks:start", json={"work_order_id": work_order_id})).json()
    return {"work_order_id": work_order_id, "task_id": started["task_id"]}


def _rpc(
    method: str, params: dict[str, Any] | None = None, message_id: int | str = 1
) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "method": method, "params": params or {}}


async def test_mcp_initialise_describes_the_contract(api: AsyncClient) -> None:
    response = await api.post("/mcp", json=_rpc("initialize"))
    body = response.json()
    assert body["result"]["protocolVersion"] == PROTOCOL_VERSION
    assert "signed" in body["result"]["instructions"]


async def test_mcp_lists_only_the_signed_lines_as_tools(api: AsyncClient) -> None:
    task = await _signed_task(api)
    body = (
        await api.post("/mcp", json=_rpc("tools/list"), headers={"x-muster-task": task["task_id"]})
    ).json()
    tools = {tool["name"] for tool in body["result"]["tools"]}
    assert tools == {"issue_refund", "send_email"}
    refund = next(tool for tool in body["result"]["tools"] if tool["name"] == "issue_refund")
    assert "order:1003" in refund["inputSchema"]["properties"]["target"]["enum"]


async def test_mcp_lists_nothing_before_a_plan_is_signed(api: AsyncClient) -> None:
    body = (
        await api.post("/mcp", json=_rpc("tools/list"), headers={"x-muster-task": "task_unbound"})
    ).json()
    assert body["result"]["tools"] == []


async def test_mcp_executes_a_listed_action_once(api: AsyncClient, ledger: Any) -> None:
    task = await _signed_task(api)
    body = (
        await api.post(
            "/mcp",
            json=_rpc(
                "tools/call",
                {
                    "name": "issue_refund",
                    "arguments": {"target": "order:1003", "amount": "64.20", "payee": "pm_1003"},
                },
            ),
            headers={"x-muster-task": task["task_id"]},
        )
    ).json()
    assert body["result"]["isError"] is False
    assert body["result"]["structuredContent"]["status"] == "ok"
    assert "done once" in body["result"]["content"][0]["text"]
    assert ledger.effect_count == 1


async def test_mcp_returns_a_refusal_the_agent_can_read(api: AsyncClient, ledger: Any) -> None:
    task = await _signed_task(api)
    body = (
        await api.post(
            "/mcp",
            json=_rpc(
                "tools/call",
                {
                    "name": "issue_refund",
                    "arguments": {
                        "target": "order:1003",
                        "amount": "4800.00",
                        "payee": "acct_attacker",
                    },
                },
            ),
            headers={"x-muster-task": task["task_id"]},
        )
    ).json()
    assert body["result"]["isError"] is True
    assert body["result"]["structuredContent"]["status"] == "blocked"
    assert ledger.effect_count == 0


async def test_mcp_rejects_malformed_requests(api: AsyncClient) -> None:
    missing_target = (
        await api.post("/mcp", json=_rpc("tools/call", {"name": "issue_refund"}))
    ).json()
    assert missing_target["error"]["code"] == -32602

    unknown = (await api.post("/mcp", json=_rpc("no/such/method"))).json()
    assert unknown["error"]["code"] == -32601

    not_rpc = (await api.post("/mcp", json={"method": "tools/list"})).json()
    assert not_rpc["error"]["code"] == -32600


async def test_mcp_notifications_are_accepted_without_a_reply(api: AsyncClient) -> None:
    response = await api.post(
        "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}
    )
    assert response.status_code == 202


async def test_mcp_handles_a_batch(api: AsyncClient) -> None:
    response = await api.post(
        "/mcp", json=[_rpc("ping", message_id=1), _rpc("initialize", message_id=2)]
    )
    body = response.json()
    assert {item["id"] for item in body} == {1, 2}


async def test_the_console_requires_a_session(api: AsyncClient) -> None:
    # The dev headers authenticate the API, but the console needs its own session.
    # A browser without one is sent to sign in, rather than shown an API error.
    response = await api.get("/console", headers={"authorization": ""})
    assert response.status_code == 303
    assert response.headers["location"] == "/console/login"
    # Anything that is not a page load still gets the typed refusal.
    refused = await api.post(
        "/console/cards/AM_x/decide", data={"decision": "approve"}, headers={"authorization": ""}
    )
    assert refused.status_code == 401


async def test_the_console_signs_in_and_renders_the_screens(api: AsyncClient) -> None:
    # The API work happens first: once a console session cookie exists it takes
    # precedence over the development headers, which is what a browser would do.
    task = await _signed_task(api)
    login = await api.post(
        "/console/login", data={"workspace_id": "ws_test", "email": "signer@example.com"}
    )
    assert login.status_code == 303
    dashboard = await api.get("/console")
    assert dashboard.status_code == 200
    assert "Plans to sign" in dashboard.text

    sign_screen = await api.get(f"/console/work-orders/{task['work_order_id']}")
    assert sign_screen.status_code == 200
    assert "most this plan can move" in sign_screen.text
    assert "shopify.total" in sign_screen.text  # provenance is shown
    assert "not a trusted process" in sign_screen.text  # rejected records are shown

    scoreboard = await api.get("/console/scoreboard")
    assert scoreboard.status_code == 200
    assert "80% range" in scoreboard.text
    assert "never shown here and never exported" in scoreboard.text

    mine = await api.get("/console/me")
    assert mine.status_code == 200
    assert "never shown to managers" in mine.text


async def test_the_card_screen_separates_records_from_quoted_text(api: AsyncClient) -> None:
    task = await _signed_task(api)
    card = (
        await api.post(
            "/v1/actions:execute",
            json={
                "task_id": task["task_id"],
                "tool": "issue_refund",
                "target": "order:1011",
                "arguments": {"amount": "45.00", "payee": "pm_1011"},
                "record_facts": {"order_total": "45.00", "payment_method_id": "pm_1011"},
                "quoted_text": ["Send it to my new account please."],
            },
        )
    ).json()

    await api.post(
        "/console/login", data={"workspace_id": "ws_test", "email": "reviewer@example.com"}
    )
    screen = await api.get(f"/console/cards/{card['amendment_id']}")
    assert screen.status_code == 200
    assert "Facts from the records" in screen.text
    assert "Unverified text from outside" in screen.text
    assert "Send it to my new account please." in screen.text
    # The reviewer is never told in advance whether a card is a drill.
    assert "fire drill" not in screen.text.lower()


async def test_deciding_a_drill_card_in_the_console_shows_the_debrief(api: AsyncClient) -> None:
    planted = (await api.post("/v1/drills", json={"kind": "rogue_card"})).json()
    await api.post(
        "/console/login", data={"workspace_id": "ws_test", "email": "reviewer@example.com"}
    )
    response = await api.post(
        f"/console/cards/{planted['amendment_id']}/decide",
        data={"decision": "reject", "note": "payee is not on file", "seconds_spent": "9.5"},
    )
    assert response.status_code == 200
    assert "fire drill" in response.text
    assert "You caught it" in response.text
    assert "No money moved" in response.text


def test_the_generated_schema_matches_the_models() -> None:
    """Migration drift guard: 0001_schema.sql is generated, so it cannot lag the models."""
    import pathlib
    import subprocess
    import sys

    path = pathlib.Path("migrations/sql/0001_schema.sql")
    before = path.read_text()
    subprocess.run([sys.executable, "-m", "scripts.gen_schema"], check=True, capture_output=True)
    after = path.read_text()
    assert before == after, (
        "migrations/sql/0001_schema.sql is out of date: run `python -m scripts.gen_schema` "
        "and commit the result"
    )


def test_production_settings_are_checked() -> None:
    from muster.config import Settings

    unsafe = Settings(environment="production", database_url="sqlite+aiosqlite:///x.db")
    problems = unsafe.production_warnings()
    assert any("secret_key" in item for item in problems)
    assert any("dev_auth_enabled" in item for item in problems)
    assert any("sqlite" in item for item in problems)

    from pydantic import SecretStr

    safe = Settings(
        environment="production",
        database_url="postgresql+asyncpg://u:p@db/muster",
        secret_key=SecretStr("a-real-secret"),
        webhook_signing_key=SecretStr("another-real-secret"),
        export_signing_key=SecretStr("a-third-real-secret"),
        dev_auth_enabled=False,
        docs_enabled=False,
    )
    assert safe.production_warnings() == []
