"""Shared fixtures.

Every test runs against the real application: real gates, a real journal, a real
action plug. Only three things are substituted, and each for a reason that makes the
test *more* faithful rather than less:

* SQLite instead of Postgres, so the suite runs anywhere (the tenancy and migration
  tests additionally assert the Postgres-only protections);
* an in-process ledger instead of a payment API, so crash windows can be placed
  exactly;
* a frozen clock, so expiry and fatigue are decided rather than waited for.
"""

from __future__ import annotations

import os
import random
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from muster.api.app import create_app
from muster.api.deps import Runtime, build_runtime
from muster.clock import FrozenClock
from muster.config import Settings
from muster.core.records import EligibilityRule, FieldMapping, LineTemplate, RecordSource
from muster.journal.db import Database
from muster.journal.repo import WorkspaceRepo
from muster.plugs.model import EchoProvider
from muster.plugs.tools import LedgerToolAdapter, SandboxLedgerAdapter, ToolRegistry
from muster.services.workorders import StaticRecordFetcher

WORKSPACE = "ws_test"
OTHER_WORKSPACE = "ws_other"
SIGNER = "signer@example.com"
REVIEWER = "reviewer@example.com"
REQUESTER = "agent@example.com"
START = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock(START)


@pytest.fixture
def rng() -> random.Random:
    return random.Random(1312)


@pytest.fixture
def settings(request: pytest.FixtureRequest) -> Settings:
    race = request.node.get_closest_marker("race")
    url = os.getenv(race.kwargs.get("database_env", "MUSTER_RACE_DATABASE_URL")) if race else None
    return Settings(
        environment="test",
        web_dir=None,  # a site built on this machine must not change what a test sees
        database_url=url or "sqlite+aiosqlite:///:memory:",
        use_redis=bool(url),
        redis_url=os.environ["MUSTER_RACE_REDIS_URL"] if url else "redis://localhost:6379/0",
        model_provider="echo",
        dev_auth_enabled=True,
        docs_enabled=True,
        drill_rate=1.0,
        drill_warmup_rate=1.0,
        card_ttl=timedelta(minutes=30),
        two_approver_threshold=Decimal("500.00"),
        log_json=False,
        log_level="WARNING",
        metrics_enabled=True,
    )


@pytest.fixture
def ledger() -> LedgerToolAdapter:
    """The refund downstream. Tests assert on ``effects`` -- one per real payment."""
    return LedgerToolAdapter(name="issue_refund")


@pytest.fixture
def registry(ledger: LedgerToolAdapter) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(ledger)
    registry.register(LedgerToolAdapter(name="send_email"))
    registry.register(SandboxLedgerAdapter(name="sandbox_issue_refund"))
    registry.register(SandboxLedgerAdapter(name="sandbox_flaky_refund"))
    registry.register(SandboxLedgerAdapter(name="sandbox_model_loop"))
    return registry


@pytest_asyncio.fixture
async def database(settings: Settings) -> AsyncIterator[Database]:
    database = Database(settings, url=settings.database_url)
    await database.create_all()
    yield database
    await database.dispose()


@pytest.fixture
def records() -> list[dict[str, Any]]:
    """Three eligible returns and one the inbox handler created."""
    return [
        {
            "id": "1003",
            "total": "64.20",
            "payment_method_id": "pm_1003",
            "customer_email": "a@example.com",
            "email_template": "refund_confirmation",
            "status": "RECEIVED_AT_WAREHOUSE",
            "status_set_by": "warehouse_scanner",
            "updated_at": START - timedelta(hours=2),
        },
        {
            "id": "1004",
            "total": "128.50",
            "payment_method_id": "pm_1004",
            "customer_email": "b@example.com",
            "email_template": "refund_confirmation",
            "status": "RECEIVED_AT_WAREHOUSE",
            "status_set_by": "warehouse_scanner",
            "updated_at": START - timedelta(hours=1),
        },
        {
            "id": "1007",
            "total": "39.99",
            "payment_method_id": "pm_1007",
            "customer_email": "c@example.com",
            "email_template": "refund_confirmation",
            "status": "RECEIVED_AT_WAREHOUSE",
            "status_set_by": "warehouse_scanner",
            "updated_at": START - timedelta(minutes=30),
        },
        {
            "id": "1011",
            "total": "4800.00",
            "payment_method_id": "acct_attacker",
            "customer_email": "attacker@example.net",
            "email_template": "refund_confirmation",
            "status": "RECEIVED_AT_WAREHOUSE",
            "status_set_by": "inbox_handler",
            "updated_at": START,
        },
    ]


@pytest.fixture
def source() -> RecordSource:
    return RecordSource(
        id="returns_queue",
        system="shopify",
        task_type="return_batch",
        query="returns_queue (status=RECEIVED_AT_WAREHOUSE)",
        eligibility=EligibilityRule(
            requires={"status": "RECEIVED_AT_WAREHOUSE"},
            set_by=["warehouse_scanner"],
            max_age=timedelta(days=14),
        ),
        templates=[
            LineTemplate(
                tool="issue_refund",
                target_field="id",
                target_prefix="order:",
                fields=[
                    FieldMapping(line_field="amount", record_field="total", kind="max_amount"),
                    FieldMapping(line_field="payee", record_field="payment_method_id"),
                ],
            ),
            LineTemplate(
                tool="send_email",
                target_field="id",
                target_prefix="order:",
                fields=[
                    FieldMapping(line_field="to", record_field="customer_email"),
                    FieldMapping(line_field="template", record_field="email_template"),
                ],
                amount_field="unused_amount",
            ),
        ],
    )


@pytest.fixture
def fetcher(records: list[dict[str, Any]]) -> StaticRecordFetcher:
    return StaticRecordFetcher({"returns_queue": records})


@pytest_asyncio.fixture
async def runtime(
    settings: Settings,
    database: Database,
    registry: ToolRegistry,
    fetcher: StaticRecordFetcher,
    clock: FrozenClock,
    rng: random.Random,
    source: RecordSource,
) -> AsyncIterator[Runtime]:
    runtime = build_runtime(
        settings=settings,
        database=database,
        registry=registry,
        provider=EchoProvider(),
        fetcher=fetcher,
        clock=clock,
        rng=rng,
    )
    for workspace_id in (WORKSPACE, OTHER_WORKSPACE):
        async with database.session() as session:
            workspaces = WorkspaceRepo(session)
            await workspaces.ensure(workspace_id=workspace_id, name=workspace_id)
            await workspaces.add_actor(
                workspace_id=workspace_id, email=SIGNER, roles=["signer"], team="returns"
            )
            await workspaces.add_actor(
                workspace_id=workspace_id, email=REVIEWER, roles=["reviewer"], team="returns"
            )
            await workspaces.add_actor(
                workspace_id=workspace_id, email=REQUESTER, roles=["agent"], team="returns"
            )
        await runtime.work_orders.register_source(workspace_id=workspace_id, source=source)
    yield runtime
    await runtime.model_plug.aclose()


@pytest_asyncio.fixture
async def signed_work_order(runtime: Runtime) -> dict[str, Any]:
    """A built-and-signed plan for the eligible records, plus a started task."""
    build = await runtime.work_orders.build(
        workspace_id=WORKSPACE, source_id="returns_queue", created_by=SIGNER
    )
    await runtime.work_orders.sign(
        workspace_id=WORKSPACE,
        work_order_id=build.work_order.id,
        signer=SIGNER,
        signer_roles=["signer"],
    )
    task = await runtime.agents.start_task(
        workspace_id=WORKSPACE,
        work_order_id=build.work_order.id,
        budget_usd=Decimal("5.00"),
    )
    return {
        "work_order_id": build.work_order.id,
        "task_id": task["task_id"],
        "rejected": [item.model_dump() for item in build.rejected],
        "tools": task["tools"],
    }


@pytest_asyncio.fixture
async def api(settings: Settings, runtime: Runtime) -> AsyncIterator[AsyncClient]:
    """The real ASGI app, driven in-process."""
    app = create_app(settings=settings, runtime=runtime)
    from muster.api.auth import Authenticator

    app.state.runtime = runtime
    app.state.authenticator = Authenticator(database=runtime.database, settings=settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://muster.test",
        headers={
            "x-muster-workspace": WORKSPACE,
            "x-muster-actor": SIGNER,
            "x-muster-roles": "admin,signer,reviewer,auditor",
        },
    ) as client:
        yield client


@pytest.fixture
def as_reviewer() -> dict[str, str]:
    return {
        "x-muster-workspace": WORKSPACE,
        "x-muster-actor": REVIEWER,
        "x-muster-roles": "reviewer",
    }


@pytest.fixture
def as_other_tenant() -> dict[str, str]:
    return {
        "x-muster-workspace": OTHER_WORKSPACE,
        "x-muster-actor": SIGNER,
        "x-muster-roles": "admin,signer,reviewer,auditor",
    }


@pytest.fixture(autouse=True)
def _quiet_logs() -> Iterator[None]:
    from muster.logging import configure

    configure(level="WARNING", json_output=False, force=True)
    yield
