"""Applying migrations, once each.

A migration runner that is not idempotent is a production defect, not an inconvenience:
the Helm chart runs this as a pre-upgrade hook on *every* upgrade, so a second deploy
would fail the release. So applied files are recorded in a ledger table, with their
checksum.

Three rules, each of which exists because the alternative bites someone later:

* a file already applied is skipped, so running the runner twice is a no-op;
* a file whose checksum changed since it was applied is **refused** -- editing applied
  history silently diverges environments, and the error says which file;
* each file is applied in its own transaction and recorded in the same one, so a partial
  run leaves a truthful ledger rather than a lie.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from muster.errors import ConfigError
from muster.logging import get_logger

logger = get_logger(__name__)

LEDGER_TABLE = "schema_migrations"


def create_ledger_sql(dialect: str) -> str:
    """DDL for the ledger, in the one place the two databases genuinely differ.

    Postgres wants a timezone-aware timestamp; SQLite has no such type and no ``now()``.
    Spelling it per dialect is less clever than a type decorator and far easier to read
    in a migration runner that must work before the ORM is involved.
    """
    stamp = (
        "TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()"
        if dialect == "postgresql"
        else "TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
    )
    return (
        f"CREATE TABLE IF NOT EXISTS {LEDGER_TABLE} ("
        "filename TEXT PRIMARY KEY, "
        "checksum TEXT NOT NULL, "
        f"applied_at {stamp}, "
        "statements INTEGER NOT NULL)"
    )


@dataclass
class MigrationReport:
    applied: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    baselined: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, list[str]]:
        return {
            "applied": self.applied,
            "skipped": self.skipped,
            "baselined": self.baselined,
        }


def _looks_already_applied(error: BaseException) -> bool:
    """Whether a failure reads as "this object is already here"."""
    message = str(getattr(error, "orig", error)).lower()
    return "already exists" in message or "duplicate" in message


def checksum(text_body: str) -> str:
    """Hash the file's bytes, so an edit to applied history is detectable."""
    return hashlib.sha256(text_body.encode()).hexdigest()


def split_sql(body: str) -> list[str]:
    """Split a migration file into statements.

    Postgres migrations define functions, whose bodies are dollar-quoted and full of
    semicolons, so the split tracks whether it is inside a ``$$ ... $$`` body and only
    ends a statement on a semicolon outside one.
    """
    statements: list[str] = []
    buffer: list[str] = []
    in_dollar = False

    for line in body.splitlines():
        stripped = line.strip()
        if not buffer and (not stripped or stripped.startswith("--")):
            continue
        if line.count("$$") % 2 == 1:
            in_dollar = not in_dollar
        buffer.append(line)
        if stripped.endswith(";") and not in_dollar:
            statement = "\n".join(buffer).strip().rstrip(";").strip()
            if statement:
                statements.append(statement)
            buffer = []

    remainder = "\n".join(buffer).strip().rstrip(";").strip()
    if remainder:
        statements.append(remainder)
    return statements


async def applied_migrations(engine: AsyncEngine) -> dict[str, str]:
    """Filename to checksum for everything already applied."""
    async with engine.begin() as connection:
        await connection.execute(text(create_ledger_sql(engine.dialect.name)))
        # The table name is a module constant, never caller input.
        rows = await connection.execute(
            text(f"SELECT filename, checksum FROM {LEDGER_TABLE}")  # noqa: S608
        )
        return {str(row[0]): str(row[1]) for row in rows}


def load_pending(sql_dir: Path, only: Sequence[str] | None = None) -> list[tuple[Path, str, str]]:
    """Read the migration files and hash them. Synchronous on purpose: it is file I/O
    done once, before any database work, and threading it would buy nothing."""
    files = sorted(sql_dir.glob("*.sql"))
    if only:
        wanted = set(only)
        files = [item for item in files if item.name in wanted]
    if not files:
        raise ConfigError(f"no .sql files found in {sql_dir}")
    loaded: list[tuple[Path, str, str]] = []
    for path in files:
        body = path.read_text()
        loaded.append((path, body, checksum(body)))
    return loaded


async def baseline(
    engine: AsyncEngine, *, sql_dir: Path, only: Sequence[str] | None = None
) -> MigrationReport:
    """Record files as applied without running them.

    For a database that was migrated before this ledger existed. Nothing is executed, so
    it is the operator asserting "this schema is already at these files" -- which is why
    it is a separate, explicit command rather than something the runner guesses.
    """
    pending = load_pending(sql_dir, only)
    already = await applied_migrations(engine)
    report = MigrationReport()

    async with engine.begin() as connection:
        for path, body, digest in pending:
            if path.name in already:
                report.skipped.append(path.name)
                continue
            await connection.execute(
                text(
                    f"INSERT INTO {LEDGER_TABLE} (filename, checksum, statements) "  # noqa: S608
                    "VALUES (:filename, :checksum, :statements)"
                ),
                {"filename": path.name, "checksum": digest, "statements": len(split_sql(body))},
            )
            report.baselined.append(path.name)
            logger.info("migration baselined", filename=path.name)
    return report


async def apply_migrations(
    engine: AsyncEngine,
    *,
    sql_dir: Path,
    only: Sequence[str] | None = None,
    rerun: Sequence[str] | None = None,
) -> MigrationReport:
    """Apply every pending file in filename order.

    ``rerun`` names files to apply again even though the ledger has them, updating the
    recorded checksum. That is for one situation: a migration shipped broken and was
    corrected, so the recorded checksum no longer matches the file. The operator is
    asserting the corrected file is safe to apply over the old one -- which is why it
    has to be named explicitly rather than inferred.
    """
    pending = load_pending(sql_dir, only)
    already = await applied_migrations(engine)
    forced = set(rerun or ())
    report = MigrationReport()

    for path, body, digest in pending:
        recorded = None if path.name in forced else already.get(path.name)

        if recorded == digest:
            report.skipped.append(path.name)
            continue
        if recorded is not None:
            raise ConfigError(
                f"{path.name} was already applied with a different checksum. "
                "An applied migration must not be edited: add a new numbered file "
                "instead, or restore this one to the version that was applied. If the "
                "file was corrected because it shipped broken, and the corrected "
                f"version is safe to apply again, say so explicitly with `muster "
                f"migrate --rerun {path.name}`.",
            )

        statements = split_sql(body)
        try:
            async with engine.begin() as connection:
                for statement in statements:
                    await connection.execute(text(statement))
                await connection.execute(
                    text(f"DELETE FROM {LEDGER_TABLE} WHERE filename = :filename"),  # noqa: S608
                    {"filename": path.name},
                )
                await connection.execute(
                    text(
                        f"INSERT INTO {LEDGER_TABLE} "  # noqa: S608
                        "(filename, checksum, statements) "
                        "VALUES (:filename, :checksum, :statements)"
                    ),
                    {"filename": path.name, "checksum": digest, "statements": len(statements)},
                )
        except DBAPIError as exc:
            if not already and _looks_already_applied(exc):
                # The schema is there but the ledger is empty: this database was
                # migrated before the ledger existed. Guessing which files are already
                # in place would be reckless, so say what to run instead.
                raise ConfigError(
                    f"{path.name} could not be applied because the schema already exists, "
                    "and no migration ledger was found. This database predates the "
                    "ledger: record the files it already has with `muster migrate "
                    "--baseline`, then run `muster migrate` again for the rest.",
                ) from exc
            raise
        report.applied.append(path.name)
        logger.info("migration applied", filename=path.name, statements=len(statements))

    return report
