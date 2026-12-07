"""The history database's schema, as ordered migrations under `PRAGMA user_version`.

Migration N (1-based) is `MIGRATIONS[N - 1]`: a tuple of single SQL statements, never a script
(`executescript` commits on its own, which would break the all-or-nothing upgrade). Never edit a
released migration; add a new one. A database whose version is newer than this runner knows is
never written to: `migrate` reports it as `too_new` before any write.
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

Migration = tuple[str, ...]

_V1_REVIEWS = """
CREATE TABLE reviews (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    owner TEXT NOT NULL,
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    title TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    mode TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT,
    started_at TEXT,
    finished_at TEXT NOT NULL,
    claims INTEGER NOT NULL,
    supported INTEGER NOT NULL,
    contradicted INTEGER NOT NULL,
    insufficient_evidence INTEGER NOT NULL,
    analysis_failed INTEGER NOT NULL,
    report_json TEXT NOT NULL
)
"""

MIGRATIONS: tuple[Migration, ...] = ((_V1_REVIEWS,),)

MigrationStatus = Literal["ready", "too_new"]


@dataclass(frozen=True, slots=True)
class MigrationOutcome:
    status: MigrationStatus
    from_version: int
    to_version: int


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    version: int = row[0]
    return version


def rollback(conn: sqlite3.Connection) -> None:
    """Roll back the open transaction, if SQLite hasn't already (it does on some errors)."""
    if conn.in_transaction:
        conn.execute("ROLLBACK")


def migrate(
    conn: sqlite3.Connection, migrations: Sequence[Migration] = MIGRATIONS
) -> MigrationOutcome:
    """Bring the database up to `len(migrations)` in one transaction, or leave it untouched.

    `conn` must be in autocommit mode (`isolation_level=None`), so the transaction here is the only
    one. On any error the transaction is rolled back, the database stays at its old version and the
    error is raised.
    """
    latest = len(migrations)
    found = schema_version(conn)
    if found > latest:
        return MigrationOutcome("too_new", found, found)
    if found == latest:
        return MigrationOutcome("ready", found, found)
    conn.execute("BEGIN IMMEDIATE")
    try:
        # Another process may have migrated between the read above and the write lock.
        current = schema_version(conn)
        if current > latest:
            conn.execute("ROLLBACK")
            return MigrationOutcome("too_new", current, current)
        for migration in migrations[current:]:
            for statement in migration:
                conn.execute(statement)
        # PRAGMA takes no parameters; `latest` is an int from len(), never input.
        conn.execute(f"PRAGMA user_version = {int(latest)}")
        conn.execute("COMMIT")
    except BaseException:
        rollback(conn)
        raise
    return MigrationOutcome("ready", current, latest)
