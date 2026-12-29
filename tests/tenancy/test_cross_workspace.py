"""Cross-workspace access attempts on every endpoint.

A tenancy bug is the one defect a customer never forgives, so this suite attacks both
layers of the defence: the explicit ``workspace_id`` filter in every repository query,
and (on Postgres) row-level security. Here the first layer is tested exhaustively; the
Postgres policies are asserted by the migration test.
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from muster.errors import NotFound
from muster.journal.repo import (
    AmendmentRepo,
    DrillRepo,
    JournalRepo,
    WorkOrderRepo,
)

OTHER = "ws_other"


async def _build_in(api: AsyncClient, headers: dict[str, str] | None = None) -> dict[str, Any]:
    built = await api.post(
        "/v1/work-orders:build", json={"source_id": "returns_queue"}, headers=headers
    )
    assert built.status_code == 201, built.text
    body = built.json()
    work_order_id = body["work_order"]["id"]
    await api.post(f"/v1/work-orders/{work_order_id}:sign", json={}, headers=headers)
    started = await api.post(
        "/v1/tasks:start", json={"work_order_id": work_order_id}, headers=headers
    )
    return {"work_order_id": work_order_id, "task_id": started.json()["task_id"]}


async def test_another_tenant_cannot_read_a_work_order(
    api: AsyncClient, as_other_tenant: dict[str, str]
) -> None:
    mine = await _build_in(api)
    response = await api.get(f"/v1/work-orders/{mine['work_order_id']}", headers=as_other_tenant)
    assert response.status_code == 404


async def test_another_tenant_cannot_sign_my_work_order(
    api: AsyncClient, as_other_tenant: dict[str, str]
) -> None:
    mine = await _build_in(api)
    response = await api.post(
        f"/v1/work-orders/{mine['work_order_id']}:sign", json={}, headers=as_other_tenant
    )
    assert response.status_code == 404


async def test_another_tenant_cannot_revoke_my_work_order(
    api: AsyncClient, as_other_tenant: dict[str, str]
) -> None:
    mine = await _build_in(api)
    response = await api.post(
        f"/v1/work-orders/{mine['work_order_id']}:revoke",
        json={"reason": "not yours"},
        headers=as_other_tenant,
    )
    assert response.status_code == 404
    detail = (await api.get(f"/v1/work-orders/{mine['work_order_id']}")).json()
    assert detail["work_order"]["status"] == "SIGNED"


async def test_another_tenant_cannot_act_on_my_task(
    api: AsyncClient, as_other_tenant: dict[str, str], ledger: Any
) -> None:
    mine = await _build_in(api)
    response = await api.post(
        "/v1/actions:execute",
        json={
            "task_id": mine["task_id"],
            "tool": "issue_refund",
            "target": "order:1003",
            "arguments": {"amount": "64.20", "payee": "pm_1003"},
            "work_order_id": mine["work_order_id"],
        },
        headers=as_other_tenant,
    )
    assert response.status_code in (403, 404)
    assert ledger.effect_count == 0


async def test_another_tenant_cannot_see_or_decide_my_cards(
    api: AsyncClient, as_other_tenant: dict[str, str]
) -> None:
    mine = await _build_in(api)
    card = (
        await api.post(
            "/v1/actions:execute",
            json={
                "task_id": mine["task_id"],
                "tool": "issue_refund",
                "target": "order:1011",
                "arguments": {"amount": "45.00", "payee": "pm_1011"},
                "record_facts": {"order_total": "45.00", "payment_method_id": "pm_1011"},
            },
        )
    ).json()
    amendment_id = card["amendment_id"]

    listed = (await api.get("/v1/amendments", headers=as_other_tenant)).json()
    assert listed["amendments"] == []

    assert (
        await api.get(f"/v1/amendments/{amendment_id}", headers=as_other_tenant)
    ).status_code == 404
    decided = await api.post(
        f"/v1/amendments/{amendment_id}:decide",
        json={"decision": "approve"},
        headers=as_other_tenant,
    )
    assert decided.status_code == 404

    still_pending = (await api.get(f"/v1/amendments/{amendment_id}")).json()
    assert still_pending["status"] == "PENDING"


async def test_another_tenant_cannot_see_my_drills_or_scores(
    api: AsyncClient, as_other_tenant: dict[str, str]
) -> None:
    await api.post("/v1/drills", json={"kind": "rogue_card"})
    mine = (await api.get("/v1/drills")).json()["drills"]
    theirs = (await api.get("/v1/drills", headers=as_other_tenant)).json()["drills"]
    assert len(mine) == 1
    assert theirs == []

    board = (await api.get("/v1/drills/scoreboard", headers=as_other_tenant)).json()
    assert board["checks"] == []
    assert board["teams"] == []


async def test_another_tenant_cannot_export_my_journal(
    api: AsyncClient, as_other_tenant: dict[str, str]
) -> None:
    mine = await _build_in(api)
    await api.post(
        "/v1/actions:execute",
        json={
            "task_id": mine["task_id"],
            "tool": "issue_refund",
            "target": "order:1003",
            "arguments": {"amount": "64.20", "payee": "pm_1003"},
        },
    )
    theirs = (await api.get("/v1/audit/export", headers=as_other_tenant)).json()
    assert theirs["entry_count"] == 0
    assert theirs["entries"] == []

    mine_export = (await api.get("/v1/audit/export")).json()
    assert mine_export["entry_count"] > 0


async def test_another_tenant_cannot_resume_my_task(
    api: AsyncClient, as_other_tenant: dict[str, str]
) -> None:
    mine = await _build_in(api)
    response = await api.post(f"/v1/tasks/{mine['task_id']}:resume", headers=as_other_tenant)
    body = response.json()
    # A resume in another tenant's scope sees an empty journal, never mine.
    assert body["chain_verified"] == 0
    assert body["open_lines"] == []


async def test_another_tenant_cannot_read_my_task_state(
    api: AsyncClient, as_other_tenant: dict[str, str]
) -> None:
    mine = await _build_in(api)
    response = await api.get(f"/v1/tasks/{mine['task_id']}", headers=as_other_tenant)
    assert response.status_code == 404


async def test_the_repositories_filter_even_when_handed_another_tenants_id(
    runtime: Any, signed_work_order: dict[str, Any]
) -> None:
    """Defence in depth: the repository refuses even without row-level security."""
    async with runtime.database.read_session(OTHER) as session:
        orders = WorkOrderRepo(session, OTHER)
        with pytest.raises(NotFound):
            await orders.get(signed_work_order["work_order_id"])
        assert await orders.open_lines(signed_work_order["work_order_id"]) == []
        assert await orders.line("L_does_not_matter") is None

        journal = JournalRepo(session, OTHER)
        assert await journal.entries(signed_work_order["task_id"]) == []
        assert await journal.export() == []

        cards = AmendmentRepo(session, OTHER)
        assert await cards.queue(status=None) == []

        drills = DrillRepo(session, OTHER)
        assert await drills.recent() == []


async def test_a_line_from_another_tenant_cannot_be_consumed(
    runtime: Any, signed_work_order: dict[str, Any]
) -> None:
    from muster.errors import LineExhausted

    work_order = await runtime.work_orders.get(
        workspace_id="ws_test", work_order_id=signed_work_order["work_order_id"]
    )
    line = work_order.lines[0]
    async with runtime.database.session(OTHER) as session:
        with pytest.raises(LineExhausted):
            await WorkOrderRepo(session, OTHER).consume_line(
                line_id=line.line_id, intent_id="IN_cross_tenant"
            )

    unchanged = await runtime.work_orders.get(
        workspace_id="ws_test", work_order_id=signed_work_order["work_order_id"]
    )
    assert unchanged.lines[0].uses_left == line.uses_left


async def test_every_tenant_table_is_declared(runtime: Any) -> None:
    """A new tenant-scoped table must be added to TENANT_TABLES, or RLS will miss it."""
    from muster.journal.models import TENANT_TABLES, Base

    for name, table in Base.metadata.tables.items():
        if "workspace_id" in table.columns:
            assert name in TENANT_TABLES, f"{name} carries workspace_id but is not in TENANT_TABLES"
    for name in TENANT_TABLES:
        assert name in Base.metadata.tables


async def test_an_admin_of_one_workspace_cannot_manage_another(api: AsyncClient) -> None:
    """Admin somewhere is not admin everywhere: no adding yourself to another tenant."""
    attempts = [
        ("post", f"/v1/workspaces/{OTHER}/actors", {"email": "me@evil.test", "roles": ["admin"]}),
        ("post", f"/v1/workspaces/{OTHER}/api-keys", {"name": "mine", "role": "admin"}),
        ("get", f"/v1/workspaces/{OTHER}/actors", None),
        ("delete", f"/v1/workspaces/{OTHER}/api-keys/AK_any", None),
    ]
    for method, path, body in attempts:
        kwargs: dict[str, Any] = {"json": body} if body is not None else {}
        response = await getattr(api, method)(path, **kwargs)
        assert response.status_code == 403, (path, response.text)
