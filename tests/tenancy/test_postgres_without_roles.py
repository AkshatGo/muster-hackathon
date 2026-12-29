"""Hosted Postgres: the owner cannot create roles, and the protections must still hold.

Render, Heroku and many managed tiers give the database owner no CREATEROLE. There the
migrations skip the roles, and two things carry the guarantees instead: FORCE ROW LEVEL
SECURITY (which binds the owner too) and the journal's append-only trigger.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from muster.migrate import apply_migrations

ADMIN_URL = os.environ.get("MUSTER_TEST_POSTGRES_URL", "")
DATABASE = "muster_owner_test"
OWNER = "muster_owner_test"
PASSWORD = "owner-test-password"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not ADMIN_URL, reason="MUSTER_TEST_POSTGRES_URL is not set"),
]


def _owner_url() -> str:
    scheme, _, rest = ADMIN_URL.partition("://")
    host_and_db = rest.partition("@")[2].rsplit("/", 1)[0]
    return f"{scheme}://{OWNER}:{PASSWORD}@{host_and_db}/{DATABASE}"


@pytest_asyncio.fixture
async def owner() -> AsyncIterator[AsyncEngine]:
    admin = create_async_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    async with admin.connect() as connection:
        await connection.execute(text(f'DROP DATABASE IF EXISTS "{DATABASE}" WITH (FORCE)'))
        await connection.execute(text(f"DROP ROLE IF EXISTS {OWNER}"))
        await connection.execute(
            text(f"CREATE ROLE {OWNER} LOGIN NOSUPERUSER NOCREATEROLE PASSWORD '{PASSWORD}'")
        )
        await connection.execute(text(f'CREATE DATABASE "{DATABASE}" OWNER {OWNER}'))
    await admin.dispose()
    engine = create_async_engine(_owner_url())
    yield engine
    await engine.dispose()


async def test_migrations_apply_twice_without_createrole(owner: AsyncEngine) -> None:
    first = await apply_migrations(owner, sql_dir=Path("migrations/sql"))
    second = await apply_migrations(owner, sql_dir=Path("migrations/sql"))
    assert len(first.as_dict()["applied"]) >= 6
    assert second.as_dict()["applied"] == []


async def test_the_owner_is_still_bound_by_tenancy_and_append_only(owner: AsyncEngine) -> None:
    await apply_migrations(owner, sql_dir=Path("migrations/sql"))
    async with owner.connect() as connection:
        await connection.execute(
            text(
                "INSERT INTO workspaces (id, name, settings, data_region, deployment, created_at)"
                " VALUES ('ws_a', 'A', '{}', 'eu', 'saas', now())"
            )
        )
        await connection.execute(text("SELECT set_config('muster.workspace_id', 'ws_a', false)"))
        await connection.execute(
            text(
                "INSERT INTO journal (workspace_id, task_id, seq, type, payload, payload_hash,"
                " prev_hash, entry_hash, cost_usd, is_drill, created_at)"
                " VALUES ('ws_a', 't', 1, 'INTENT', '{}', 'h', '0', 'e', 0, false, now())"
            )
        )
        await connection.commit()

        # Another tenant's scope sees nothing, and cannot write into ws_a.
        await connection.execute(text("SELECT set_config('muster.workspace_id', 'ws_b', false)"))
        assert (await connection.execute(text("SELECT count(*) FROM journal"))).scalar() == 0
        with pytest.raises(DBAPIError):
            await connection.execute(
                text(
                    "INSERT INTO journal (workspace_id, task_id, seq, type, payload,"
                    " payload_hash, prev_hash, entry_hash, cost_usd, is_drill, created_at)"
                    " VALUES ('ws_a', 't', 2, 'INTENT', '{}', 'h', 'e', 'e2', 0, false, now())"
                )
            )
        await connection.rollback()

        await connection.execute(text("SELECT set_config('muster.workspace_id', 'ws_a', false)"))
        for statement in (
            "UPDATE journal SET type = 'TAMPERED'",
            "DELETE FROM journal",
            "TRUNCATE journal",
        ):
            with pytest.raises(DBAPIError, match="append-only"):
                await connection.execute(text(statement))
            await connection.rollback()
            await connection.execute(
                text("SELECT set_config('muster.workspace_id', 'ws_a', false)")
            )

        # A one-time redaction is the single change allowed.
        await connection.execute(
            text("UPDATE journal SET payload = '{\"redacted\": true}', redacted_at = now()")
        )
        await connection.commit()
