"""Row-level security, verified against real Postgres.

The SQLite suite proves the repositories filter correctly. It cannot prove the second
layer, because SQLite has no row-level security -- so these tests run the actual
migrations against Postgres, connect as the restricted application role, and check the
three properties the product claims:

* a tenant's rows are invisible without that tenant in scope;
* a write that would land in another tenant is refused;
* the journal is insert-only for the application role.

Set ``MUSTER_TEST_POSTGRES_URL`` to run them (CI does; ``docker compose up -d postgres``
locally). They are skipped, not silently passed, when it is absent.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from muster.migrate import split_sql

ADMIN_URL = os.environ.get("MUSTER_TEST_POSTGRES_URL", "")
APP_PASSWORD = "app-role-test-password"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not ADMIN_URL, reason="MUSTER_TEST_POSTGRES_URL is not set"),
]

MIGRATIONS = Path("migrations/sql")


@pytest_asyncio.fixture
async def pg() -> AsyncIterator[tuple[AsyncConnection, AsyncConnection]]:
    """An admin connection (migrations) and an application-role connection (queries).

    The migrations run in a dedicated database rather than a schema overlay. That is
    not fussiness: ``CREATE OR REPLACE FUNCTION`` without a schema replaces whichever
    copy the search path finds first, so an overlay silently rebinds the partition
    helper to another schema -- exactly the kind of surprise this suite exists to catch.
    """
    database_name = "muster_rls_test"
    bootstrap = create_async_engine(ADMIN_URL, future=True, isolation_level="AUTOCOMMIT")
    async with bootstrap.connect() as connection:
        await connection.execute(text(f'DROP DATABASE IF EXISTS "{database_name}" WITH (FORCE)'))
        await connection.execute(text(f'CREATE DATABASE "{database_name}"'))
        await connection.execute(
            text(
                f"""
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'muster_app_login')
                    THEN
                        CREATE ROLE muster_app_login LOGIN PASSWORD '{APP_PASSWORD}';
                    END IF;
                END
                $$;
                """
            )
        )
    await bootstrap.dispose()

    admin_engine = create_async_engine(_with_database(ADMIN_URL, database_name), future=True)
    async with admin_engine.begin() as connection:
        for name in sorted(MIGRATIONS.glob("*.sql")):
            for statement in split_sql(name.read_text()):
                await connection.execute(text(statement))
        await connection.execute(text("GRANT muster_app TO muster_app_login"))
        await connection.execute(text("GRANT USAGE ON SCHEMA public TO muster_app"))

    app_engine = create_async_engine(
        _as_app_role(_with_database(ADMIN_URL, database_name)), future=True
    )
    async with admin_engine.connect() as admin, app_engine.connect() as app:
        yield admin, app

    await app_engine.dispose()
    await admin_engine.dispose()
    bootstrap = create_async_engine(ADMIN_URL, future=True, isolation_level="AUTOCOMMIT")
    async with bootstrap.connect() as connection:
        await connection.execute(text(f'DROP DATABASE IF EXISTS "{database_name}" WITH (FORCE)'))
    await bootstrap.dispose()


def _with_database(url: str, name: str) -> str:
    head, _, _ = url.rpartition("/")
    return f"{head}/{name}"


def _as_app_role(url: str) -> str:
    scheme, _, rest = url.partition("://")
    _, _, host_and_db = rest.partition("@")
    return f"{scheme}://muster_app_login:{APP_PASSWORD}@{host_and_db}"


async def _seed(admin: AsyncConnection) -> None:
    await admin.execute(
        text(
            """
            INSERT INTO workspaces (id, name, settings, data_region, deployment, created_at)
            VALUES ('ws_a', 'A', '{}', 'eu-west-1', 'saas', now()),
                   ('ws_b', 'B', '{}', 'eu-west-1', 'saas', now())
            ON CONFLICT (id) DO NOTHING
            """
        )
    )
    for workspace in ("ws_a", "ws_b"):
        await admin.execute(
            text(
                """
                INSERT INTO work_orders
                    (id, workspace_id, task_type, source_query, status, instructions,
                     backstop, rejected_records, is_drill, auto_signed, created_at)
                VALUES
                    (:id, :ws, 'return_batch', 'q', 'SIGNED', '', '{}', '{}',
                     false, false, now())
                """
            ),
            {"id": f"WO_{workspace}", "ws": workspace},
        )
        await admin.execute(
            text(
                """
                INSERT INTO journal
                    (workspace_id, task_id, seq, type, payload, payload_hash, prev_hash,
                     entry_hash, cost_usd, is_drill, created_at)
                VALUES (:ws, 'task_1', 1, 'INTENT', '{}', 'h', '0', 'e', 0, false, now())
                """
            ),
            {"ws": workspace},
        )
    await admin.commit()


async def test_a_tenant_sees_only_its_own_rows(
    pg: tuple[AsyncConnection, AsyncConnection],
) -> None:
    admin, app = pg
    await _seed(admin)

    await app.execute(text("SELECT set_config('muster.workspace_id', 'ws_a', false)"))
    rows = (await app.execute(text("SELECT workspace_id FROM work_orders"))).scalars().all()
    assert set(rows) == {"ws_a"}

    await app.execute(text("SELECT set_config('muster.workspace_id', 'ws_b', false)"))
    rows = (await app.execute(text("SELECT workspace_id FROM work_orders"))).scalars().all()
    assert set(rows) == {"ws_b"}


async def test_with_no_tenant_in_scope_nothing_is_visible(
    pg: tuple[AsyncConnection, AsyncConnection],
) -> None:
    """Fail closed: a forgotten scope returns nothing rather than everything."""
    admin, app = pg
    await _seed(admin)
    rows = (await app.execute(text("SELECT workspace_id FROM work_orders"))).scalars().all()
    assert rows == []
    rows = (await app.execute(text("SELECT workspace_id FROM journal"))).scalars().all()
    assert rows == []


async def test_a_write_into_another_tenant_is_refused(
    pg: tuple[AsyncConnection, AsyncConnection],
) -> None:
    admin, app = pg
    await _seed(admin)
    await app.execute(text("SELECT set_config('muster.workspace_id', 'ws_a', false)"))
    with pytest.raises(DBAPIError):
        await app.execute(
            text(
                """
                INSERT INTO journal
                    (workspace_id, task_id, seq, type, payload, payload_hash, prev_hash,
                     entry_hash, cost_usd, is_drill, created_at)
                VALUES ('ws_b', 'task_x', 1, 'INTENT', '{}', 'h', '0', 'e2', 0, false, now())
                """
            )
        )
    await app.rollback()


async def test_the_journal_is_insert_only_for_the_application_role(
    pg: tuple[AsyncConnection, AsyncConnection],
) -> None:
    """Append-only is a grant, not a convention."""
    admin, app = pg
    await _seed(admin)
    await app.execute(text("SELECT set_config('muster.workspace_id', 'ws_a', false)"))

    with pytest.raises((ProgrammingError, DBAPIError)):
        await app.execute(text("UPDATE journal SET type = 'TAMPERED' WHERE workspace_id = 'ws_a'"))
    await app.rollback()

    await app.execute(text("SELECT set_config('muster.workspace_id', 'ws_a', false)"))
    with pytest.raises((ProgrammingError, DBAPIError)):
        await app.execute(text("DELETE FROM journal WHERE workspace_id = 'ws_a'"))
    await app.rollback()


async def test_the_application_role_cannot_bypass_row_level_security(
    pg: tuple[AsyncConnection, AsyncConnection],
) -> None:
    admin, _ = pg
    result = await admin.execute(text("SELECT muster_assert_rls_intact()"))
    assert result.scalar() is None  # the assertion raises if a role has BYPASSRLS


async def test_a_partition_is_created_for_a_future_month(
    pg: tuple[AsyncConnection, AsyncConnection],
) -> None:
    admin, _ = pg
    name = (
        await admin.execute(
            text("SELECT muster_ensure_journal_partition(now() + interval '2 months')")
        )
    ).scalar()
    assert name and name.startswith("journal_")
    exists = (
        await admin.execute(
            text("SELECT count(*) FROM pg_class WHERE relname = :name"), {"name": name}
        )
    ).scalar()
    assert exists == 1


async def test_the_full_application_runs_against_postgres(
    pg: tuple[AsyncConnection, AsyncConnection],
) -> None:
    """A smoke test that the real stack works on the real database, not only SQLite."""
    from decimal import Decimal

    from muster.api.deps import build_runtime
    from muster.config import Settings
    from muster.demo import WORKSPACE, seed
    from muster.journal.db import Database
    from muster.plugs.model import EchoProvider
    from muster.plugs.tools import default_registry
    from muster.services.workorders import StaticRecordFetcher

    settings = Settings(
        environment="test",
        database_url=_with_database(ADMIN_URL, "muster_rls_test"),
        use_redis=False,
        model_provider="echo",
        log_level="WARNING",
    )
    database = Database(settings, url=_with_database(ADMIN_URL, "muster_rls_test"))
    await database.create_all()
    runtime = build_runtime(
        settings=settings,
        database=database,
        registry=default_registry(),
        provider=EchoProvider(),
        fetcher=StaticRecordFetcher(),
    )
    try:
        await seed(runtime, workspace_id=WORKSPACE)
        build = await runtime.work_orders.build(
            workspace_id=WORKSPACE, source_id="returns_queue", created_by="ops@example.com"
        )
        await runtime.work_orders.sign(
            workspace_id=WORKSPACE,
            work_order_id=build.work_order.id,
            signer="ops@example.com",
            signer_roles=["signer"],
        )
        task = await runtime.agents.start_task(
            workspace_id=WORKSPACE, work_order_id=build.work_order.id
        )
        result = await runtime.agents.call_tool(
            workspace_id=WORKSPACE,
            task_id=task["task_id"],
            tool="issue_refund",
            target="order:1003",
            arguments={"amount": Decimal("64.20"), "payee": "pm_1003_card"},
        )
        assert result.verdict == "executed"
        # A session can cache a task before another worker advances its journal.
        # Lock acquisition must refresh the cached head before appending.
        from muster.journal.chain import EntryType
        from muster.journal.repo import JournalRepo, TaskRepo

        async with database.session(WORKSPACE) as first:
            cached = await TaskRepo(first, WORKSPACE).get(task["task_id"])
            before = cached.seq
            async with database.session(WORKSPACE) as second:
                await JournalRepo(second, WORKSPACE).append(
                    task_id=cached.id, entry_type=EntryType.CHECKPOINT, payload={"writer": 1}
                )
            entry = await JournalRepo(first, WORKSPACE).append(
                task_id=cached.id, entry_type=EntryType.CHECKPOINT, payload={"writer": 2}
            )
            assert entry.seq == before + 2
        import asyncio

        async def append_first(index: int) -> None:
            async with database.session(WORKSPACE) as session:
                await JournalRepo(session, WORKSPACE).append(
                    task_id="cold-task", entry_type=EntryType.CHECKPOINT, payload={"writer": index}
                )

        await asyncio.gather(*(append_first(n) for n in range(10)))
        async with database.read_session(WORKSPACE) as session:
            assert await JournalRepo(session, WORKSPACE).verify_task("cold-task") == 10
        verification = await runtime.audit.verify_workspace(workspace_id=WORKSPACE)
        assert verification["ok"] is True
    finally:
        await runtime.model_plug.aclose()
        await database.dispose()
