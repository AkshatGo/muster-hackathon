"""The journal and everything stored beside it.

The journal is the single source of truth: append-only, hash-chained per task, written
synchronously *before* anything is called. Recovery, audit and the exactly-once
guarantee all read from it rather than from any in-memory state.
"""

from muster.journal.chain import EntryType, chain_hash, verify_chain
from muster.journal.db import Database, get_database, session_scope

__all__ = [
    "Database",
    "EntryType",
    "chain_hash",
    "get_database",
    "session_scope",
    "verify_chain",
]
