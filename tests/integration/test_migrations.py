"""The migration runner.

A runner that is not idempotent fails the second Helm upgrade, so these tests cover
exactly that: applying twice, and what happens when applied history is edited. They run
against SQLite, which is enough to exercise the ledger logic; the Postgres suite covers
the SQL itself.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from muster.errors import ConfigError
from muster.migrate import LEDGER_TABLE, apply_migrations, checksum, split_sql


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    yield engine
    await engine.dispose()


@pytest.fixture
def sql_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "sql"
    directory.mkdir()
    (directory / "0001_first.sql").write_text(
        "-- a comment that is not a statement\nCREATE TABLE widgets (id TEXT PRIMARY KEY);\n"
    )
    (directory / "0002_second.sql").write_text(
        "CREATE TABLE gadgets (id TEXT PRIMARY KEY);\nCREATE INDEX ix_gadgets_id ON gadgets (id);\n"
    )
    return directory


async def test_applying_twice_is_a_no_op(engine: AsyncEngine, sql_dir: Path) -> None:
    first = await apply_migrations(engine, sql_dir=sql_dir)
    assert first.applied == ["0001_first.sql", "0002_second.sql"]
    assert first.skipped == []

    second = await apply_migrations(engine, sql_dir=sql_dir)
    assert second.applied == []
    assert second.skipped == ["0001_first.sql", "0002_second.sql"]


async def test_a_new_file_is_applied_without_touching_the_old_ones(
    engine: AsyncEngine, sql_dir: Path
) -> None:
    await apply_migrations(engine, sql_dir=sql_dir)
    (sql_dir / "0003_third.sql").write_text("CREATE TABLE doohickeys (id TEXT PRIMARY KEY);\n")

    report = await apply_migrations(engine, sql_dir=sql_dir)
    assert report.applied == ["0003_third.sql"]
    assert len(report.skipped) == 2


async def test_editing_an_applied_migration_is_refused(engine: AsyncEngine, sql_dir: Path) -> None:
    """Silently diverging environments is worse than a loud failure."""
    await apply_migrations(engine, sql_dir=sql_dir)
    (sql_dir / "0001_first.sql").write_text(
        "CREATE TABLE widgets (id TEXT PRIMARY KEY, extra TEXT);\n"
    )

    with pytest.raises(ConfigError, match="already applied with a different checksum"):
        await apply_migrations(engine, sql_dir=sql_dir)


async def test_the_ledger_records_what_was_applied(engine: AsyncEngine, sql_dir: Path) -> None:
    await apply_migrations(engine, sql_dir=sql_dir)
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                text(f"SELECT filename, checksum, statements FROM {LEDGER_TABLE} ORDER BY filename")
            )
        ).all()
    assert [row[0] for row in rows] == ["0001_first.sql", "0002_second.sql"]
    assert rows[0][1] == checksum((sql_dir / "0001_first.sql").read_text())
    assert rows[1][2] == 2  # two statements in the second file


async def test_an_empty_directory_is_refused(engine: AsyncEngine, tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"no \.sql files"):
        await apply_migrations(engine, sql_dir=tmp_path)


def test_dollar_quoted_bodies_are_not_split() -> None:
    """A Postgres function body is full of semicolons and must stay in one piece."""
    body = """
    CREATE OR REPLACE FUNCTION f() RETURNS void LANGUAGE plpgsql AS $$
    BEGIN
        PERFORM 1;
        PERFORM 2;
    END
    $$;

    SELECT f();
    """
    statements = split_sql(body)
    assert len(statements) == 2
    assert statements[0].count("PERFORM") == 2
    assert statements[1].strip() == "SELECT f()"


def test_the_real_migrations_split_into_whole_statements() -> None:
    for path in sorted(Path("migrations/sql").glob("*.sql")):
        statements = split_sql(path.read_text())
        assert statements, path.name
        for statement in statements:
            assert statement.count("$$") % 2 == 0, (path.name, statement[:60])


async def test_baseline_records_without_running(engine: AsyncEngine, sql_dir: Path) -> None:
    """For a database migrated before the ledger existed."""
    from muster.migrate import baseline

    report = await baseline(engine, sql_dir=sql_dir)
    assert report.baselined == ["0001_first.sql", "0002_second.sql"]

    # Nothing was executed: the tables the files would have created do not exist.
    async with engine.connect() as connection:
        tables = (
            (await connection.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")))
            .scalars()
            .all()
        )
    assert "widgets" not in tables
    assert LEDGER_TABLE in tables

    # And a later run treats them as done.
    after = await apply_migrations(engine, sql_dir=sql_dir)
    assert after.applied == []
    assert len(after.skipped) == 2


async def test_baseline_is_idempotent(engine: AsyncEngine, sql_dir: Path) -> None:
    from muster.migrate import baseline

    await baseline(engine, sql_dir=sql_dir)
    again = await baseline(engine, sql_dir=sql_dir)
    assert again.baselined == []
    assert len(again.skipped) == 2


async def test_a_schema_that_predates_the_ledger_is_told_what_to_run(
    engine: AsyncEngine, sql_dir: Path
) -> None:
    """The one upgrade path that cannot be guessed, so it must be explained."""
    async with engine.begin() as connection:
        # Simulate a database migrated before the ledger existed: the object is there,
        # the ledger is not.
        await connection.execute(text("CREATE TABLE widgets (id TEXT PRIMARY KEY)"))

    (sql_dir / "0001_first.sql").write_text(
        "CREATE TABLE widgets (id TEXT PRIMARY KEY);\n"  # no IF NOT EXISTS, as in a real
    )

    with pytest.raises(ConfigError, match="migrate --baseline"):
        await apply_migrations(engine, sql_dir=sql_dir)


async def test_the_real_schema_file_is_safe_to_re_run(engine: AsyncEngine) -> None:
    """0001 uses IF NOT EXISTS throughout, so a half-applied run can simply be retried."""
    from muster.migrate import split_sql

    body = Path("migrations/sql/0001_schema.sql").read_text()
    statements = split_sql(body)
    assert statements
    for statement in statements:
        assert "IF NOT EXISTS" in statement, statement[:80]


async def test_a_corrected_migration_can_be_rerun_when_named(
    engine: AsyncEngine, sql_dir: Path
) -> None:
    """The remedy for a migration that shipped broken and was then fixed.

    It has to be named explicitly: re-applying on a checksum mismatch by default would
    silently re-run whatever someone edited.
    """
    await apply_migrations(engine, sql_dir=sql_dir)
    (sql_dir / "0002_second.sql").write_text(
        "CREATE TABLE IF NOT EXISTS gadgets (id TEXT PRIMARY KEY);\n"
        "CREATE INDEX IF NOT EXISTS ix_gadgets_id ON gadgets (id);\n"
        "CREATE TABLE IF NOT EXISTS gizmos (id TEXT PRIMARY KEY);\n"
    )

    with pytest.raises(ConfigError, match=r"--rerun 0002_second\.sql"):
        await apply_migrations(engine, sql_dir=sql_dir)

    report = await apply_migrations(engine, sql_dir=sql_dir, rerun=["0002_second.sql"])
    assert report.applied == ["0002_second.sql"]

    async with engine.connect() as connection:
        tables = (
            (await connection.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")))
            .scalars()
            .all()
        )
        rows = (
            await connection.execute(
                text(f"SELECT filename, checksum FROM {LEDGER_TABLE} ORDER BY filename")
            )
        ).all()
    assert "gizmos" in tables
    # Recorded once, with the corrected checksum.
    assert [row[0] for row in rows] == ["0001_first.sql", "0002_second.sql"]
    assert rows[1][1] == checksum((sql_dir / "0002_second.sql").read_text())
