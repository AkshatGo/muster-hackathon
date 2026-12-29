"""Engine, sessions and tenant scoping.

One rule governs this module: no query runs without a workspace in scope. On Postgres
that is enforced by row-level security driven by ``SET LOCAL muster.workspace_id``; the
repositories additionally filter explicitly, so a mistake in either layer alone cannot
leak across tenants.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool, StaticPool

from muster.config import Settings, get_settings
from muster.journal.models import Base

APP_ROLE_SETTING = "muster.workspace_id"


def _json_default(value: Any) -> Any:
    """Store exact types in JSON columns without losing them.

    Money is a Decimal everywhere in the domain, and JSON has no decimal type, so it is
    stored as its exact string form rather than being turned into a float on the way to
    the database.
    """
    if isinstance(value, Decimal):
        return format(value.normalize(), "f") if value else "0"
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, set | frozenset | tuple):
        return list(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return str(value)


def db_json_serializer(value: Any) -> str:
    return json.dumps(value, default=_json_default, ensure_ascii=False)


class Database:
    """Owns the engine and hands out sessions already scoped to a workspace."""

    def __init__(self, settings: Settings | None = None, *, url: str | None = None) -> None:
        self.settings = settings or get_settings()
        self.url = url or self.settings.database_url
        self.engine: AsyncEngine = self._make_engine()
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self.engine, expire_on_commit=False, autoflush=False
        )

    @property
    def is_sqlite(self) -> bool:
        return self.url.startswith("sqlite")

    def _make_engine(self) -> AsyncEngine:
        if self.is_sqlite:
            # An in-memory SQLite database lives inside its connection, so every session
            # must share one -- otherwise each gets an empty database of its own.
            in_memory = ":memory:" in self.url or "mode=memory" in self.url
            engine = create_async_engine(
                self.url,
                future=True,
                poolclass=StaticPool if in_memory else NullPool,
                connect_args={"check_same_thread": False} if in_memory else {},
                json_serializer=db_json_serializer,
            )
            _enable_sqlite_foreign_keys(engine)
            return engine
        connect_args: dict[str, Any] = {
            "server_settings": {
                "application_name": self.settings.service_name,
                "statement_timeout": str(self.settings.database_statement_timeout_ms),
            }
        }
        return create_async_engine(
            self.url,
            future=True,
            pool_size=self.settings.database_pool_size,
            max_overflow=self.settings.database_pool_size,
            pool_pre_ping=True,
            connect_args=connect_args,
            json_serializer=db_json_serializer,
        )

    async def create_all(self) -> None:
        """Create the schema directly. Used by tests and ``muster migrate --dev``.

        Production uses the SQL in ``migrations/sql``, which also installs row-level
        security and the journal's monthly partitions.
        """
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def drop_all(self) -> None:
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)

    async def dispose(self) -> None:
        await self.engine.dispose()

    @asynccontextmanager
    async def session(self, workspace_id: str | None = None) -> AsyncIterator[AsyncSession]:
        """A transaction scoped to one workspace, committed on clean exit."""
        async with self.session_factory() as session:
            try:
                if workspace_id is not None:
                    await set_workspace(session, workspace_id)
                yield session
                from muster.leases import check_ownership

                await check_ownership()
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    @asynccontextmanager
    async def read_session(self, workspace_id: str | None = None) -> AsyncIterator[AsyncSession]:
        """A read-only scope.

        It closes rather than rolls back on exit: a rollback expires every loaded
        object, so rows read inside the block would become unusable the moment the
        caller left it. Closing releases the connection and leaves the values readable.
        """
        async with self.session_factory() as session:
            if workspace_id is not None:
                await set_workspace(session, workspace_id)
            try:
                yield session
            finally:
                await session.close()


async def set_key_lookup(session: AsyncSession, enabled: bool) -> None:
    """Open or close the read-only window that lets an API key be found by its hash."""
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        await session.execute(
            text("SELECT set_config('muster.key_lookup', :value, true)"),
            {"value": "on" if enabled else ""},
        )


async def set_workspace(session: AsyncSession, workspace_id: str) -> None:
    """Pin the tenant for the rest of this transaction (drives Postgres RLS)."""
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        await session.execute(
            text(f"SELECT set_config('{APP_ROLE_SETTING}', :workspace_id, true)"),
            {"workspace_id": workspace_id},
        )
    session.info["workspace_id"] = workspace_id


def _enable_sqlite_foreign_keys(engine: AsyncEngine) -> None:
    @event.listens_for(engine.sync_engine, "connect")
    def _set_pragma(dbapi_connection: Any, _record: Any) -> None:  # pragma: no cover - driver glue
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()


def _assert_sync_engine(engine: Engine) -> None:  # pragma: no cover - typing helper
    raise AssertionError("Muster uses the async engine only")


_database: Database | None = None


def get_database(settings: Settings | None = None) -> Database:
    """Process-wide database handle."""
    global _database
    if _database is None:
        _database = Database(settings)
    return _database


def set_database(database: Database | None) -> None:
    """Replace the handle (tests, worker processes with their own pool)."""
    global _database
    _database = database


@asynccontextmanager
async def session_scope(workspace_id: str | None = None) -> AsyncIterator[AsyncSession]:
    async with get_database().session(workspace_id) as session:
        yield session
