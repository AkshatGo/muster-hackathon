"""The SDK against the real application.

The specification's sketch is the contract: build a work order, wait for a signature,
hand the agent instructions, tools and a client. These tests drive exactly that, with
the SDK's HTTP client wired to the in-process app.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages/muster-sdk/src"))

from muster_sdk import AmendmentPending, Muster, Refused

WORKSPACE = "ws_test"


class _Bridge(httpx.BaseTransport):
    """Bridges the SDK's synchronous client onto the async ASGI app.

    The SDK is synchronous because agent frameworks mostly are; the app is async. One
    background loop per call keeps the test honest -- it is the published SDK code path,
    not a reimplementation.
    """

    def __init__(self, async_client: httpx.AsyncClient) -> None:
        self._client = async_client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        import asyncio

        result: dict[str, Any] = {}

        def run() -> None:
            async def send() -> None:
                response = await self._client.request(
                    request.method,
                    str(request.url),
                    content=request.content,
                    headers=[
                        (key, value)
                        for key, value in request.headers.items()
                        if key.lower() not in {"host", "content-length"}
                    ],
                )
                result["response"] = response

            asyncio.run(send())

        thread = threading.Thread(target=run)
        thread.start()
        thread.join()
        response = result["response"]
        return httpx.Response(
            status_code=response.status_code,
            content=response.content,
            headers=response.headers,
        )


@pytest.fixture
def sdk(api: httpx.AsyncClient) -> Muster:
    client = httpx.Client(
        transport=_Bridge(api),
        base_url="http://muster.test",
        headers=dict(api.headers),
    )
    return Muster(api_key="msk_test", base_url="http://muster.test", client=client)


def test_the_specification_sketch_works(sdk: Muster, ledger: Any) -> None:
    with sdk.work_order(task_type="return_batch", source="returns_queue") as wo:
        assert wo.status == "DRAFT"
        assert len(wo.lines) == 6
        assert [item["record_id"] for item in wo.rejected] == ["1011"]

        # A person signs; here the test does it through the same API the console uses.
        sdk.sign_work_order(wo.work_order_id)
        wo.wait_for_signature(timeout=1, poll=0)

        assert wo.instructions
        tools = wo.tools()
        assert {tool["name"] for tool in tools} == {"issue_refund", "send_email"}
        assert sdk.model_base_url().endswith("/v1")

        result = wo.call("issue_refund", "order:1003", amount="64.20", payee="pm_1003")
        assert result.ok is True
        assert result.external_ref
        assert ledger.effect_count == 1


def test_an_unsigned_plan_refuses_to_start(sdk: Muster) -> None:
    with (
        sdk.work_order(task_type="return_batch", source="returns_queue") as wo,
        pytest.raises(Refused),
    ):
        wo.tools()


def test_a_refusal_is_readable_and_optionally_raised(sdk: Muster, ledger: Any) -> None:
    with sdk.work_order(task_type="return_batch", source="returns_queue") as wo:
        sdk.sign_work_order(wo.work_order_id)
        wo.wait_for_signature(timeout=1, poll=0)

        quiet = wo.call("issue_refund", "order:1003", amount="4800.00", payee="acct_attacker")
        assert quiet.ok is False
        assert quiet.code == "exceeds_signed_line"
        assert ledger.effect_count == 0

    with pytest.raises(Refused):
        wo.call(
            "issue_refund",
            "order:1003",
            raise_on_refusal=True,
            amount="4800.00",
            payee="acct_attacker",
        )


def test_a_card_can_be_waited_for_and_decided(sdk: Muster, ledger: Any) -> None:
    with sdk.work_order(task_type="return_batch", source="returns_queue") as wo:
        sdk.sign_work_order(wo.work_order_id)
        wo.wait_for_signature(timeout=1, poll=0)

        pending = sdk.call_tool(
            task_id=wo.task_id or "",
            tool="issue_refund",
            target="order:1011",
            arguments={"amount": "45.00", "payee": "pm_1011"},
            record_facts={"order_total": "45.00", "payment_method_id": "pm_1011"},
            intent_id="IN_sdk_card",
        )
        assert pending.verdict == "pending_amendment"
        assert sdk.amendments()[0]["id"] == pending.amendment_id

        with pytest.raises(AmendmentPending):
            sdk.call_tool(
                task_id=wo.task_id or "",
                tool="issue_refund",
                target="order:1011",
                arguments={"amount": "45.00", "payee": "pm_1011"},
                record_facts={"order_total": "45.00", "payment_method_id": "pm_1011"},
                intent_id="IN_sdk_card",
                raise_on_refusal=True,
            )

        decided = sdk.decide(pending.amendment_id or "", decision="reject", note="not this one")
        assert decided["status"] == "REJECTED"
        assert ledger.effect_count == 0


def test_task_state_and_resume_are_available(sdk: Muster) -> None:
    with sdk.work_order(task_type="return_batch", source="returns_queue") as wo:
        sdk.sign_work_order(wo.work_order_id)
        wo.wait_for_signature(timeout=1, poll=0)
        wo.call("issue_refund", "order:1003", amount="64.20", payee="pm_1003")

        state = wo.state()
        assert state["status"] == "RUNNING"
        assert len(state["open_lines"]) == 5

        report = wo.resume()
        assert report["open_intents"] == 0
        assert report["chain_verified"] > 0


def test_the_work_order_is_closed_on_exit(sdk: Muster) -> None:
    with sdk.work_order(task_type="return_batch", source="returns_queue") as wo:
        sdk.sign_work_order(wo.work_order_id)
        wo.wait_for_signature(timeout=1, poll=0)
        work_order_id = wo.work_order_id
    detail = sdk.get_work_order(work_order_id)
    assert detail["work_order"]["status"] == "CLOSED"


def test_the_scoreboard_and_metrics_are_reachable(sdk: Muster) -> None:
    sdk.plant_drill(kind="rogue_card")
    board = sdk.scoreboard()
    assert "checks" in board
    metrics = sdk.metrics(days=7)
    assert metrics["window_days"] == 7
