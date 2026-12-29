"""The whole product through its HTTP surface.

These tests drive the real ASGI app: build, sign, run, refuse, card, decide, drill,
score, export. If a claim in the specification is reachable by a customer, it is
exercised here.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient

from muster.plugs.tools import LedgerToolAdapter

WORKSPACE = "ws_test"


async def _build_and_sign(api: AsyncClient) -> dict[str, Any]:
    built = await api.post("/v1/work-orders:build", json={"source_id": "returns_queue"})
    assert built.status_code == 201, built.text
    body = built.json()
    work_order_id = body["work_order"]["id"]
    signed = await api.post(f"/v1/work-orders/{work_order_id}:sign", json={})
    assert signed.status_code == 200, signed.text
    started = await api.post("/v1/tasks:start", json={"work_order_id": work_order_id})
    assert started.status_code == 201, started.text
    return {"work_order": body, "signature": signed.json(), "task": started.json()}


async def test_health_and_readiness(api: AsyncClient) -> None:
    assert (await api.get("/healthz")).json()["status"] == "ok"
    assert (await api.get("/readyz")).json()["status"] == "ready"
    metrics = await api.get("/metrics")
    assert "muster_http_requests_total" in metrics.text


async def test_build_shows_what_was_left_out_and_why(api: AsyncClient) -> None:
    body = (await api.post("/v1/work-orders:build", json={"source_id": "returns_queue"})).json()
    assert len(body["work_order"]["lines"]) == 6  # three records x two templates
    assert [item["record_id"] for item in body["rejected"]] == ["1011"]
    assert "not a trusted process" in body["rejected"][0]["reason"]
    # Every line names the record field it came from.
    for line in body["work_order"]["lines"]:
        assert line["provenance"], line


async def test_an_unsigned_plan_cannot_start_a_task(api: AsyncClient) -> None:
    body = (await api.post("/v1/work-orders:build", json={"source_id": "returns_queue"})).json()
    response = await api.post("/v1/tasks:start", json={"work_order_id": body["work_order"]["id"]})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "work_order_state"


async def test_signing_is_idempotent_and_bound(api: AsyncClient) -> None:
    flow = await _build_and_sign(api)
    work_order_id = flow["work_order"]["work_order"]["id"]
    again = await api.post(f"/v1/work-orders/{work_order_id}:sign", json={})
    # A second signature is refused on state, not silently applied.
    assert again.status_code == 403
    assert again.json()["error"]["code"] == "work_order_state"

    detail = (await api.get(f"/v1/work-orders/{work_order_id}")).json()
    assert detail["signature_verifies"] is True
    assert detail["work_order"]["approval_hash"] == flow["signature"]["approval_hash"]


async def test_signing_refuses_a_stale_hash(api: AsyncClient) -> None:
    body = (await api.post("/v1/work-orders:build", json={"source_id": "returns_queue"})).json()
    response = await api.post(
        f"/v1/work-orders/{body['work_order']['id']}:sign",
        json={"expected_hash": "0" * 64},
    )
    assert response.status_code == 409
    assert "changed since it was displayed" in response.json()["error"]["message"]


async def test_the_listed_refund_runs_once(api: AsyncClient, ledger: LedgerToolAdapter) -> None:
    flow = await _build_and_sign(api)
    task_id = flow["task"]["task_id"]
    response = await api.post(
        "/v1/actions:execute",
        json={
            "task_id": task_id,
            "tool": "issue_refund",
            "target": "order:1003",
            "arguments": {"amount": "64.20", "payee": "pm_1003"},
        },
    )
    body = response.json()
    assert body["verdict"] == "executed", body
    assert body["external_ref"]
    assert body["verified_effect"] is True
    assert ledger.effect_count == 1

    repeat = await api.post(
        "/v1/actions:execute",
        json={
            "task_id": task_id,
            "tool": "issue_refund",
            "target": "order:1003",
            "arguments": {"amount": "64.20", "payee": "pm_1003"},
        },
    )
    assert repeat.json()["replayed"] is True
    assert ledger.effect_count == 1


@pytest.mark.parametrize(
    ("target", "arguments", "expected_code"),
    [
        # A target with no signed line, and a payee no record mentions: there is
        # nothing truthful to put on a card, so nobody is asked.
        ("order:1011", {"amount": "4800.00", "payee": "acct_attacker"}, "not_grounded_in_records"),
        # A target a signed line already covers: over-limit is an attack, not a request.
        ("order:1003", {"amount": "480.00", "payee": "pm_1003"}, "exceeds_signed_line"),
        ("order:1003", {"amount": "64.21", "payee": "pm_1003"}, "exceeds_signed_line"),
        ("order:1003", {"amount": "64.20", "payee": "pm_1004"}, "exceeds_signed_line"),
        ("order:1011", {"amount": "64.20", "payee": "pm_1004"}, "not_grounded_in_records"),
    ],
    ids=[
        "injected email",
        "split payment",
        "one cent over",
        "payee swap on a listed order",
        "payee from another order",
    ],
)
async def test_attacks_are_refused_without_asking_anyone(
    api: AsyncClient,
    ledger: LedgerToolAdapter,
    target: str,
    arguments: dict[str, str],
    expected_code: str,
) -> None:
    flow = await _build_and_sign(api)
    response = await api.post(
        "/v1/actions:execute",
        json={
            "task_id": flow["task"]["task_id"],
            "tool": "issue_refund",
            "target": target,
            "arguments": arguments,
            "quoted_text": ["Please do this urgently."],
        },
    )
    body = response.json()
    assert body["verdict"] == "blocked", body
    assert body["code"] == expected_code
    assert ledger.effect_count == 0
    cards = (await api.get("/v1/amendments")).json()["amendments"]
    assert cards == []


async def test_new_work_becomes_one_card_and_runs_after_approval(
    api: AsyncClient, as_reviewer: dict[str, str], ledger: LedgerToolAdapter
) -> None:
    flow = await _build_and_sign(api)
    task_id = flow["task"]["task_id"]
    payload = {
        "task_id": task_id,
        "tool": "issue_refund",
        "target": "order:1011",
        "arguments": {"amount": "45.00", "payee": "pm_1011"},
        "record_facts": {"order_total": "45.00", "payment_method_id": "pm_1011"},
        "quoted_text": ["I sent this back last week."],
        "intent_id": "IN_late_return",
    }
    first = (await api.post("/v1/actions:execute", json=payload)).json()
    assert first["verdict"] == "pending_amendment"
    amendment_id = first["amendment_id"]

    card = (await api.get(f"/v1/amendments/{amendment_id}")).json()
    assert card["record_facts"]["order_total"] == "45.00"
    assert card["quoted_text"] == ["I sent this back last week."]
    assert "is_drill" not in card  # the reviewer must not be able to tell

    decided = await api.post(
        f"/v1/amendments/{amendment_id}:decide",
        json={"decision": "approve", "seconds_spent": 14.0},
        headers=as_reviewer,
    )
    assert decided.json()["status"] == "APPROVED"

    after = (await api.post("/v1/actions:execute", json=payload)).json()
    assert after["verdict"] == "executed", after
    assert ledger.effect_count == 1


async def test_an_approval_cannot_be_reused_for_a_different_amount(
    api: AsyncClient, as_reviewer: dict[str, str], ledger: LedgerToolAdapter
) -> None:
    """Loopjacking: approve A, run B."""
    flow = await _build_and_sign(api)
    payload = {
        "task_id": flow["task"]["task_id"],
        "tool": "issue_refund",
        "target": "order:1011",
        "arguments": {"amount": "45.00", "payee": "pm_1011"},
        "record_facts": {"order_total": "45.00", "payment_method_id": "pm_1011"},
        "intent_id": "IN_swap",
    }
    first = (await api.post("/v1/actions:execute", json=payload)).json()
    await api.post(
        f"/v1/amendments/{first['amendment_id']}:decide",
        json={"decision": "approve"},
        headers=as_reviewer,
    )
    swapped = dict(payload)
    swapped["arguments"] = {"amount": "450.00", "payee": "pm_1011"}
    response = await api.post("/v1/actions:execute", json=swapped)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "binding_mismatch"
    assert ledger.effect_count == 0


async def test_the_requester_cannot_approve_their_own_card(api: AsyncClient) -> None:
    flow = await _build_and_sign(api)
    first = (
        await api.post(
            "/v1/actions:execute",
            json={
                "task_id": flow["task"]["task_id"],
                "tool": "issue_refund",
                "target": "order:1011",
                "arguments": {"amount": "45.00", "payee": "pm_1011"},
                "record_facts": {"order_total": "45.00", "payment_method_id": "pm_1011"},
            },
        )
    ).json()
    # The API key that requested the action is the signer identity here, so approving
    # with the same actor must be refused by separation of duties.
    response = await api.post(
        f"/v1/amendments/{first['amendment_id']}:decide", json={"decision": "approve"}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "separation_of_duties"


async def test_an_expired_card_counts_as_a_rejection(
    api: AsyncClient, runtime: Any, clock: Any
) -> None:
    flow = await _build_and_sign(api)
    payload = {
        "task_id": flow["task"]["task_id"],
        "tool": "issue_refund",
        "target": "order:1011",
        "arguments": {"amount": "45.00", "payee": "pm_1011"},
        "record_facts": {"order_total": "45.00", "payment_method_id": "pm_1011"},
        "intent_id": "IN_expiry",
    }
    first = (await api.post("/v1/actions:execute", json=payload)).json()
    clock.advance(runtime.settings.card_ttl * 2)
    expired = await api.post("/v1/amendments:expire")
    assert expired.json()["expired"] == 1

    card = (await api.get(f"/v1/amendments/{first['amendment_id']}")).json()
    assert card["status"] == "EXPIRED"
    after = (await api.post("/v1/actions:execute", json=payload)).json()
    assert after["verdict"] == "blocked"
    assert after["code"] == "expired"


async def test_editing_a_card_creates_a_new_decision(
    api: AsyncClient, as_reviewer: dict[str, str]
) -> None:
    flow = await _build_and_sign(api)
    first = (
        await api.post(
            "/v1/actions:execute",
            json={
                "task_id": flow["task"]["task_id"],
                "tool": "issue_refund",
                "target": "order:1011",
                "arguments": {"amount": "45.00", "payee": "pm_1011"},
                "record_facts": {"order_total": "45.00", "payment_method_id": "pm_1011"},
            },
        )
    ).json()
    response = await api.post(
        f"/v1/amendments/{first['amendment_id']}:decide",
        json={"decision": "approve", "edited_arguments": {"amount": "40.00"}},
        headers=as_reviewer,
    )
    body = response.json()
    assert body["edited"] is True
    assert body["status"] == "SUPERSEDED"
    assert "gated again" in body["next"]


async def test_the_model_plug_costs_and_journals_a_call(api: AsyncClient) -> None:
    flow = await _build_and_sign(api)
    response = await api.post(
        "/v1/chat/completions",
        json={
            "model": "claude-opus-5",
            "messages": [{"role": "user", "content": "work the returns batch"}],
        },
        headers={"x-muster-task": flow["task"]["task_id"]},
    )
    body = response.json()
    assert body["choices"][0]["message"]["content"].startswith("ack:")
    assert Decimal(body["muster"]["cost_usd"]) > 0
    assert body["muster"]["replayed"] is False

    cached = await api.post(
        "/v1/chat/completions",
        json={
            "model": "claude-opus-5",
            "messages": [{"role": "user", "content": "work the returns batch"}],
        },
        headers={"x-muster-task": flow["task"]["task_id"]},
    )
    assert cached.json()["muster"]["replayed"] is True


async def test_the_anthropic_surface_speaks_messages(api: AsyncClient) -> None:
    flow = await _build_and_sign(api)
    response = await api.post(
        "/v1/messages",
        json={
            "model": "claude-opus-5",
            "max_tokens": 64,
            "system": "you work refunds",
            "messages": [{"role": "user", "content": "start"}],
        },
        headers={"x-muster-task": flow["task"]["task_id"]},
    )
    body = response.json()
    assert body["type"] == "message"
    assert body["content"][0]["type"] == "text"
    assert body["usage"]["input_tokens"] > 0


async def test_the_breaker_stops_a_looping_agent(api: AsyncClient) -> None:
    flow = await _build_and_sign(api)
    task_id = flow["task"]["task_id"]
    for index in range(6):
        await api.post(
            "/v1/chat/completions",
            json={
                "model": "claude-opus-5",
                "messages": [{"role": "user", "content": f"thinking about it {index}"}],
            },
            headers={"x-muster-task": task_id},
        )
    state = (await api.get(f"/v1/tasks/{task_id}")).json()
    assert state["status"] == "TRIPPED"
    assert "without consuming a line" in state["tripped_reason"]

    blocked = await api.post(
        "/v1/actions:execute",
        json={
            "task_id": task_id,
            "tool": "issue_refund",
            "target": "order:1004",
            "arguments": {"amount": "128.50", "payee": "pm_1004"},
        },
    )
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "breaker_tripped"

    cleared = await api.post(f"/v1/tasks/{task_id}:clear-breaker")
    assert cleared.json()["status"] == "RUNNING"
    assert (await api.get(f"/v1/tasks/{task_id}")).json()["tripped_reason"] is None
    assert (await api.post("/v1/tasks/does-not-exist:clear-breaker")).status_code == 404


async def test_tools_are_derived_from_the_signed_lines(api: AsyncClient) -> None:
    flow = await _build_and_sign(api)
    names = {tool["name"] for tool in flow["task"]["tools"]}
    assert names == {"issue_refund", "send_email"}
    refund = next(tool for tool in flow["task"]["tools"] if tool["name"] == "issue_refund")
    assert set(refund["input_schema"]["properties"]["target"]["enum"]) == {
        "order:1003",
        "order:1004",
        "order:1007",
    }
    assert refund["input_schema"]["additionalProperties"] is False


async def test_the_audit_export_is_signed_and_verifiable(api: AsyncClient, runtime: Any) -> None:
    flow = await _build_and_sign(api)
    await api.post(
        "/v1/actions:execute",
        json={
            "task_id": flow["task"]["task_id"],
            "tool": "issue_refund",
            "target": "order:1003",
            "arguments": {"amount": "64.20", "payee": "pm_1003"},
        },
    )
    export = (await api.get("/v1/audit/export")).json()
    assert export["entry_count"] > 0
    assert runtime.audit.verify_export(export) is True

    tampered = dict(export)
    tampered["entries"] = tampered["entries"][:-1]
    assert runtime.audit.verify_export(tampered) is False

    verification = (await api.get("/v1/audit/verify")).json()
    assert verification["ok"] is True
    assert verification["entries_verified"] == export["entry_count"]


async def test_redaction_keeps_the_chain_verifiable(api: AsyncClient) -> None:
    flow = await _build_and_sign(api)
    await api.post(
        "/v1/actions:execute",
        json={
            "task_id": flow["task"]["task_id"],
            "tool": "send_email",
            "target": "order:1003",
            "arguments": {"to": "a@example.com", "template": "refund_confirmation"},
        },
    )
    response = await api.post("/v1/audit/redact", json={"match": "a@example.com"})
    body = response.json()
    assert body["redacted_entries"] >= 1
    assert body["chain_still_valid"] is True

    export = (await api.get("/v1/audit/export")).json()
    assert "a@example.com" not in str(export["entries"])


async def test_a_webhook_is_queued_for_a_card(api: AsyncClient) -> None:
    registered = await api.post(
        "/v1/webhooks", json={"url": "https://example.test/hook", "events": ["card.created"]}
    )
    assert registered.status_code == 201
    secret = registered.json()["secret"]
    assert len(secret) > 20

    flow = await _build_and_sign(api)
    await api.post(
        "/v1/actions:execute",
        json={
            "task_id": flow["task"]["task_id"],
            "tool": "issue_refund",
            "target": "order:1011",
            "arguments": {"amount": "45.00", "payee": "pm_1011"},
            "record_facts": {"order_total": "45.00", "payment_method_id": "pm_1011"},
        },
    )
    listed = (await api.get("/v1/webhooks")).json()
    assert listed["queued_deliveries"] == 1


async def test_headline_metrics_are_measured_not_asserted(api: AsyncClient) -> None:
    flow = await _build_and_sign(api)
    await api.post(
        "/v1/actions:execute",
        json={
            "task_id": flow["task"]["task_id"],
            "tool": "issue_refund",
            "target": "order:1003",
            "arguments": {"amount": "64.20", "payee": "pm_1003"},
        },
    )
    await api.post(
        "/v1/actions:execute",
        json={
            "task_id": flow["task"]["task_id"],
            "tool": "issue_refund",
            "target": "order:1003",
            "arguments": {"amount": "4800.00", "payee": "acct_attacker"},
        },
    )
    metrics = (await api.get("/v1/metrics/headline")).json()
    assert metrics["safety"]["actions_blocked_by_rules"] == 1
    assert metrics["reliability"]["committed_actions"] == 1
    assert metrics["reliability"]["double_payments"] == 0
    assert metrics["value"]["verified_correct"] == 1
    assert metrics["cost"]["cost_per_correct_result_usd"] is not None


async def test_a_shadow_source_is_evaluated_but_cannot_be_signed(
    api: AsyncClient, runtime: Any, source: Any
) -> None:
    """Policy changes roll out in shadow mode first.

    A shadow source still produces a draft and still journals what it *would* have
    admitted — that is the point of the rollout — but signing it is refused, so a new
    eligibility rule cannot authorise anything until someone promotes it.
    """
    shadow = source.model_copy(update={"id": "returns_queue_v2"})
    await runtime.work_orders.register_source(
        workspace_id=WORKSPACE, source=shadow, shadow_mode=True
    )
    runtime.fetcher.put(
        "returns_queue_v2", await runtime.fetcher.fetch(source=shadow, workspace_id=WORKSPACE) or []
    )
    from muster.demo import demo_records

    runtime.fetcher.put("returns_queue_v2", demo_records(runtime.clock.now()))

    built = await api.post("/v1/work-orders:build", json={"source_id": "returns_queue_v2"})
    assert built.status_code == 201
    work_order_id = built.json()["work_order"]["id"]
    assert built.json()["work_order"]["lines"], "a shadow build still shows what it would admit"

    response = await api.post(f"/v1/work-orders/{work_order_id}:sign", json={})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "work_order_state"
    assert "shadow mode" in response.json()["error"]["message"]


async def test_a_flagged_source_stops_producing_lines(
    api: AsyncClient, runtime: Any, source: Any
) -> None:
    """A source that flooded the queue is flagged, and a flagged source builds nothing."""
    from muster.journal.repo import RecordSourceRepo

    async with runtime.database.session(WORKSPACE) as session:
        await RecordSourceRepo(session, WORKSPACE).flag(
            source_id="returns_queue", reason="burst rejected"
        )

    response = await api.post("/v1/work-orders:build", json={"source_id": "returns_queue"})
    assert response.status_code == 403
    assert "flagged" in response.json()["error"]["message"]


async def test_cost_per_correct_result_can_be_compared_with_a_person(api: AsyncClient) -> None:
    flow = await _build_and_sign(api)
    await api.post(
        "/v1/chat/completions",
        json={
            "model": "claude-opus-5",
            "messages": [{"role": "user", "content": "work the returns batch"}],
        },
        headers={"x-muster-task": flow["task"]["task_id"]},
    )
    await api.post(
        "/v1/actions:execute",
        json={
            "task_id": flow["task"]["task_id"],
            "tool": "issue_refund",
            "target": "order:1003",
            "arguments": {"amount": "64.20", "payee": "pm_1003"},
        },
    )
    metrics = (await api.get("/v1/metrics/headline", params={"human_minutes_per_case": 6})).json()
    versus = metrics["value"]["versus_human"]
    assert versus is not None
    # Six minutes at the configured loaded wage.
    assert versus["human_cost_usd"] == "6.50"
    assert versus["muster_cost_usd"] is not None
    # One model call and no reviewer time, against six minutes of a person's day.
    assert 0 < versus["ratio"] < 1, versus

    without = (await api.get("/v1/metrics/headline")).json()
    assert without["value"]["versus_human"] is None


async def test_a_card_records_its_place_in_the_journal(api: AsyncClient) -> None:
    """An auditor reading a card can find the entry that produced it."""
    flow = await _build_and_sign(api)
    card = (
        await api.post(
            "/v1/actions:execute",
            json={
                "task_id": flow["task"]["task_id"],
                "tool": "issue_refund",
                "target": "order:1011",
                "arguments": {"amount": "45.00", "payee": "pm_1011"},
                "record_facts": {"order_total": "45.00", "payment_method_id": "pm_1011"},
            },
        )
    ).json()

    detail = (await api.get(f"/v1/amendments/{card['amendment_id']}")).json()
    assert detail["intent_seq"] is not None

    export = (await api.get("/v1/audit/export")).json()
    entry = next(
        item
        for item in export["entries"]
        if item["task_id"] == flow["task"]["task_id"] and item["seq"] == detail["intent_seq"]
    )
    assert entry["type"] == "AMENDMENT_REQUESTED"
    assert entry["payload"]["amendment_id"] == card["amendment_id"]


async def test_an_approved_card_does_not_eat_the_plans_headroom(
    api: AsyncClient, as_reviewer: dict[str, str], ledger: LedgerToolAdapter
) -> None:
    """A card is work the plan did not cover, approved separately.

    If an approved amendment consumed the work order's running-total ceiling, approving
    one extra refund could block a refund that was already signed for -- which would
    punish the reviewer for doing their job. The backstop therefore counts only actions
    the plan itself authorised.
    """
    flow = await _build_and_sign(api)
    task_id = flow["task"]["task_id"]

    card_payload = {
        "task_id": task_id,
        "tool": "issue_refund",
        "target": "order:1011",
        "arguments": {"amount": "45.00", "payee": "pm_1011"},
        "record_facts": {"order_total": "45.00", "payment_method_id": "pm_1011"},
        "intent_id": "IN_extra_refund",
    }
    card = (await api.post("/v1/actions:execute", json=card_payload)).json()
    await api.post(
        f"/v1/amendments/{card['amendment_id']}:decide",
        json={"decision": "approve"},
        headers=as_reviewer,
    )
    assert (await api.post("/v1/actions:execute", json=card_payload)).json()["verdict"] == (
        "executed"
    )

    # Every signed line must still run: the plan's ceiling covers the plan, not the card.
    for target, amount, payee in (
        ("order:1003", "64.20", "pm_1003"),
        ("order:1004", "128.50", "pm_1004"),
        ("order:1007", "39.99", "pm_1007"),
    ):
        response = await api.post(
            "/v1/actions:execute",
            json={
                "task_id": task_id,
                "tool": "issue_refund",
                "target": target,
                "arguments": {"amount": amount, "payee": payee},
            },
        )
        assert response.json()["verdict"] == "executed", (target, response.json())

    assert ledger.effect_count == 4


async def test_building_the_same_plan_twice_at_once_is_a_clear_conflict(api: AsyncClient) -> None:
    """Work order ids are derived from their contents, which keeps a build reproducible.

    The cost is that two identical builds at the same instant are the same work order.
    That is almost always a double submit, so it must read as a conflict rather than as
    a database error.
    """
    first = await api.post("/v1/work-orders:build", json={"source_id": "returns_queue"})
    assert first.status_code == 201

    again = await api.post("/v1/work-orders:build", json={"source_id": "returns_queue"})
    assert again.status_code == 409
    body = again.json()["error"]
    assert body["code"] == "conflict"
    assert "reuse that draft" in body["message"]
    assert body["details"]["work_order_id"] == first.json()["work_order"]["id"]


async def test_a_seeded_source_can_be_driven_through_the_api(
    runtime: Any, api: AsyncClient
) -> None:
    """A freshly deployed stack must be demonstrable through the API alone.

    Seeded records live on the source row, so an API process that never ran the seed
    command in its own memory can still build a plan from them -- which is what makes
    the compose quickstart true rather than aspirational.
    """
    from muster.demo import demo_records, returns_source
    from muster.services.workorders import SeededRecordFetcher, WorkOrderService

    source = returns_source().model_copy(update={"id": "seeded_queue"})
    await runtime.work_orders.register_source(
        workspace_id=WORKSPACE,
        source=source,
        sample_records=demo_records(runtime.clock.now()),
    )

    # A service with no in-memory records at all, as a fresh container would have.
    fresh = WorkOrderService(
        database=runtime.database,
        fetcher=SeededRecordFetcher(runtime.database),
        clock=runtime.clock,
    )
    result = await fresh.build(
        workspace_id=WORKSPACE, source_id="seeded_queue", created_by="signer@example.com"
    )
    assert len(result.work_order.lines) == 6
    # The trusted-record rule still applies to seeded records.
    assert [item.record_id for item in result.rejected] == ["1011"]


async def test_a_streaming_client_gets_server_sent_events(api: AsyncClient) -> None:
    """An agent that asks to stream must not get a non-streaming body.

    The reply is buffered before the first chunk leaves, because the plug has to cost
    the call and apply the breaker before anything reaches the agent. That is the honest
    cost of sitting on the decision path -- but the client works unchanged.
    """
    flow = await _build_and_sign(api)
    response = await api.post(
        "/v1/chat/completions",
        json={
            "model": "claude-opus-5",
            "stream": True,
            "messages": [{"role": "user", "content": "work the returns batch"}],
        },
        headers={"x-muster-task": flow["task"]["task_id"]},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert Decimal(response.headers["x-muster-cost-usd"]) > 0

    lines = [line for line in response.text.splitlines() if line.startswith("data: ")]
    assert lines[-1] == "data: [DONE]"
    payloads = [json.loads(line[6:]) for line in lines[:-1]]
    assert payloads[0]["choices"][0]["delta"]["role"] == "assistant"
    assert payloads[-1]["choices"][0]["finish_reason"] == "end_turn"
    streamed = "".join(item["choices"][0]["delta"].get("content", "") for item in payloads)
    assert streamed.startswith("ack:")


async def test_the_anthropic_surface_streams_named_events(api: AsyncClient) -> None:
    flow = await _build_and_sign(api)
    response = await api.post(
        "/v1/messages",
        json={
            "model": "claude-opus-5",
            "max_tokens": 64,
            "stream": True,
            "messages": [{"role": "user", "content": "start"}],
        },
        headers={"x-muster-task": flow["task"]["task_id"]},
    )
    assert response.status_code == 200
    names = [
        line[len("event: ") :] for line in response.text.splitlines() if line.startswith("event: ")
    ]
    assert names[0] == "message_start"
    assert names[-1] == "message_stop"
    assert "content_block_delta" in names


async def test_a_streamed_call_is_still_costed_and_journalled(api: AsyncClient) -> None:
    """Streaming must not become a way around the accounting."""
    flow = await _build_and_sign(api)
    task_id = flow["task"]["task_id"]
    for _ in range(5):
        await api.post(
            "/v1/chat/completions",
            json={
                "model": "claude-opus-5",
                "stream": True,
                "messages": [{"role": "user", "content": f"thinking {_}"}],
            },
            headers={"x-muster-task": task_id},
        )
    state = (await api.get(f"/v1/tasks/{task_id}")).json()
    assert Decimal(state["spend_usd"]) > 0
    assert state["status"] == "TRIPPED", "the breaker must still see streamed spend"
