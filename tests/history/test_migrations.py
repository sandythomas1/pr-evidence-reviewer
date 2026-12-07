"""Schema migrations under PRAGMA user_version: fresh, upgrade, rollback and newer-version refusal (AC1)."""

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from pr_evidence_reviewer.history.migrations import (
    MIGRATIONS,
    Migration,
    migrate,
    schema_version,
)
from pr_evidence_reviewer.history.models import entry_from_view
from pr_evidence_reviewer.history.store import HistoryStore
from tests.history.builders import set_user_version, view

SYNTHETIC: tuple[Migration, ...] = (
    ("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL)",),
    (
        "ALTER TABLE notes ADD COLUMN rating INTEGER",
        "CREATE TABLE tags (note_id INTEGER REFERENCES notes(id) ON DELETE CASCADE)",
    ),
)


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        yield conn


def tables(path: Path) -> set[str]:
    with connect(path) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row[0] for row in rows} - {"sqlite_sequence"}


def migrated_to(path: Path, version: int, migrations: Sequence[Migration]) -> None:
    with connect(path) as conn:
        migrate(conn, migrations[:version])


def test_a_fresh_database_lands_at_the_latest_version_with_the_reviews_table(
    tmp_path: Path,
) -> None:
    path = tmp_path / "history.sqlite3"

    with connect(path) as conn:
        outcome = migrate(conn)
        version = schema_version(conn)

    assert (outcome.status, outcome.from_version, outcome.to_version) == (
        "ready",
        0,
        len(MIGRATIONS),
    )
    assert version == len(MIGRATIONS)
    assert tables(path) == {"reviews"}


def test_migrating_an_up_to_date_database_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "history.sqlite3"
    migrated_to(path, len(MIGRATIONS), MIGRATIONS)
    before = path.read_bytes()

    with connect(path) as conn:
        outcome = migrate(conn)

    assert (outcome.status, outcome.from_version, outcome.to_version) == (
        "ready",
        len(MIGRATIONS),
        len(MIGRATIONS),
    )
    assert path.read_bytes() == before


@pytest.mark.parametrize("start", range(len(MIGRATIONS)))
def test_the_real_schema_upgrades_from_each_earlier_version(tmp_path: Path, start: int) -> None:
    path = tmp_path / "history.sqlite3"
    migrated_to(path, start, MIGRATIONS)

    with connect(path) as conn:
        outcome = migrate(conn)

    assert (outcome.from_version, outcome.to_version) == (start, len(MIGRATIONS))
    assert "reviews" in tables(path)


@pytest.mark.parametrize("start", range(len(SYNTHETIC)))
def test_a_two_step_schema_upgrades_from_each_earlier_version_and_keeps_rows(
    tmp_path: Path, start: int
) -> None:
    path = tmp_path / "history.sqlite3"
    migrated_to(path, start, SYNTHETIC)
    if start >= 1:
        with connect(path) as conn:
            conn.execute("INSERT INTO notes (id, body) VALUES (1, 'kept')")

    with connect(path) as conn:
        outcome = migrate(conn, SYNTHETIC)
        version = schema_version(conn)
        rows = conn.execute("SELECT id, body, rating FROM notes").fetchall()

    assert (outcome.status, outcome.from_version, outcome.to_version) == ("ready", start, 2)
    assert version == 2
    assert tables(path) == {"notes", "tags"}
    assert rows == ([(1, "kept", None)] if start >= 1 else [])


def test_a_failing_migration_rolls_back_to_the_old_version(tmp_path: Path) -> None:
    path = tmp_path / "history.sqlite3"
    migrated_to(path, 1, SYNTHETIC)
    broken = (*SYNTHETIC, ("CREATE TABLE later (x INTEGER)", "THIS IS NOT SQL"))

    with connect(path) as conn, pytest.raises(sqlite3.OperationalError):
        migrate(conn, broken)

    with connect(path) as conn:
        assert schema_version(conn) == 1
        assert not conn.in_transaction
    assert tables(path) == {"notes"}


def test_a_newer_database_is_reported_too_new_and_never_written(tmp_path: Path) -> None:
    path = tmp_path / "history.sqlite3"
    migrated_to(path, len(MIGRATIONS), MIGRATIONS)
    set_user_version(path, len(MIGRATIONS) + 1)
    before = path.read_bytes()

    with connect(path) as conn:
        outcome = migrate(conn)

    assert (outcome.status, outcome.from_version) == ("too_new", len(MIGRATIONS) + 1)
    assert path.read_bytes() == before


def test_the_store_refuses_a_newer_database_without_touching_it(tmp_path: Path) -> None:
    path = tmp_path / "history" / "history.sqlite3"
    store = HistoryStore(path, max_reviews=10)
    store.open()
    set_user_version(path, 99)
    before = path.read_bytes()

    outcome = HistoryStore(path, max_reviews=10).open()

    assert outcome.status == "too_new"
    assert path.read_bytes() == before
    assert sorted(child.name for child in path.parent.iterdir()) == ["history.sqlite3"]


def test_a_saved_review_survives_a_reopen(tmp_path: Path) -> None:
    path = tmp_path / "history" / "history.sqlite3"
    first = HistoryStore(path, max_reviews=10)
    first.open()
    first.save(entry_from_view(view(1)))

    second = HistoryStore(path, max_reviews=10)
    outcome = second.open()

    assert (outcome.status, outcome.from_version, outcome.to_version) == ("ready", 1, 1)
    assert [item.id for item in second.page(None, 20).page.items] == [view(1).id]
