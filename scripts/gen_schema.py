"""Generate migrations/sql/0001_schema.sql from the SQLAlchemy metadata."""

from __future__ import annotations

import pathlib

from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable, MetaData, sort_tables

from muster.journal.models import Base

HEADER = """\
-- 0001_schema.sql
--
-- Generated from the SQLAlchemy metadata in muster.journal.models by
-- `python -m scripts.gen_schema`, so the models and this file cannot drift; a CI test
-- regenerates it and fails if the two disagree.
--
-- Row-level security, the append-only journal role and the monthly partitions are in
-- the migrations that follow this one.
--
-- Every statement uses IF NOT EXISTS, so this file is safe to re-run.
"""


def main() -> None:
    dialect = postgresql.dialect()
    statements: list[str] = []
    metadata: MetaData = Base.metadata
    for table in sort_tables(metadata.tables.values()):
        # IF NOT EXISTS throughout: a schema file that is safe to re-run turns a
        # half-applied migration into a retry rather than an incident.
        statements.append(
            str(CreateTable(table, if_not_exists=True).compile(dialect=dialect)).strip() + ";"
        )
        for index in sorted(table.indexes, key=lambda item: item.name or ""):
            statements.append(
                str(CreateIndex(index, if_not_exists=True).compile(dialect=dialect)).strip() + ";"
            )
    body = "\n\n".join(statements)
    out = pathlib.Path("migrations/sql/0001_schema.sql")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"{HEADER}\n{body}\n")
    print(f"wrote {out} ({len(statements)} statements)")


if __name__ == "__main__":
    main()
