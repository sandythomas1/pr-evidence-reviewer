"""The history database: synchronous SQLite, one short-lived connection per operation.

Call every method off the event loop (`service.ReviewHistory` does, through `asyncio.to_thread`).
Each operation opens and closes its own connection, so threads never share one.

Safety rules (see specs/review-history/plan.md, Data Model and Security & Privacy):
- The folder is owner-only from birth (`make_owner_only_dir`), so the database and SQLite's journal
  file made beside it are too. The database file is created empty and owner-only by us, and SQLite
  only ever opens it with `mode=rw`, so it never creates a file itself. An existing file is checked
  with `check_owner_only` (no link, one name, owner-only on the handle) before it's used.
- Every value goes through a `?` parameter; table and column names are constants.
- Rows are validated back into the pydantic models on read. A list row that doesn't validate is
  skipped and counted; a report that doesn't validate reads as missing. Raw JSON is never returned.
- Writes run in `BEGIN IMMEDIATE` transactions; the default (DELETE) journal leaves no sidecar file.
- Every connection re-checks the file (`check_owner_only`) and sets `secure_delete`, so a deleted
  review's bytes are overwritten rather than left in free pages.
- A row's owner, repo, number and head commit are re-validated on read (`HistoryItem`), so a tampered
  row can't steer the head check's GitHub request.
"""

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from pr_evidence_reviewer.fs.owner_only import (
    UnsafeFileError,
    check_owner_only,
    create_new_owner_only,
    ensure_owner_only_dir,
    is_link,
    make_owner_only_dir,
)
from pr_evidence_reviewer.history.migrations import (
    MIGRATIONS,
    Migration,
    MigrationOutcome,
    migrate,
    rollback,
)
from pr_evidence_reviewer.history.models import (
    HistoryEntry,
    HistoryItem,
    HistoryPage,
    SavedReview,
)
from pr_evidence_reviewer.review.jobs import ReviewReport

# A bigger report isn't saved: with the default bound that caps the file near 200 x 8 MiB.
MAX_REPORT_BYTES = 8 * 1024 * 1024
BUSY_TIMEOUT_SECONDS = 5.0
# SQLite's INTEGER is 64-bit signed: the largest cursor a query can take.
MAX_CURSOR = 2**63 - 1

_ITEM_COLUMNS = (
    "seq, id, owner, repo, number, title, head_sha, mode, provider, model, started_at, "
    "finished_at, claims, supported, contradicted, insufficient_evidence, analysis_failed"
)
_INSERT = (
    "INSERT INTO reviews (id, owner, repo, number, title, head_sha, mode, provider, model, "
    "started_at, finished_at, claims, supported, contradicted, insufficient_evidence, "
    "analysis_failed, report_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_EVICT = "DELETE FROM reviews WHERE seq NOT IN (SELECT seq FROM reviews ORDER BY seq DESC LIMIT ?)"
_PAGE = f"SELECT {_ITEM_COLUMNS} FROM reviews WHERE seq < ? ORDER BY seq DESC LIMIT ?"  # noqa: S608
_GET = f"SELECT {_ITEM_COLUMNS}, report_json FROM reviews WHERE id = ?"  # noqa: S608
_DELETE = "DELETE FROM reviews WHERE id = ?"


class ReportTooLargeError(ValueError):
    """The report is over `MAX_REPORT_BYTES`, so it isn't saved."""


class InvalidSavedReviewError(ValueError):
    """A stored row doesn't validate. It reads as missing; nothing of it is served."""


@dataclass(frozen=True, slots=True)
class StoredPage:
    page: HistoryPage
    skipped: int


class HistoryStore:
    def __init__(
        self,
        path: Path,
        *,
        max_reviews: int,
        migrations: Sequence[Migration] = MIGRATIONS,
    ) -> None:
        if max_reviews < 1:
            raise ValueError("max_reviews must be at least 1")
        self._path = path
        self._max_reviews = max_reviews
        self._migrations = migrations

    def open(self) -> MigrationOutcome:
        """Create or check the database file, then migrate it. Raises `UnsafeFileError` for a file or
        folder that isn't the user's alone, and `sqlite3.Error` for one that can't be used."""
        self._prepare_file()
        with self._connect() as conn:
            return migrate(conn, self._migrations)

    def save(self, entry: HistoryEntry) -> int:
        """Store a review and drop the oldest beyond the bound, in one transaction. Returns how many
        were dropped. Raises `ReportTooLargeError` over `MAX_REPORT_BYTES`."""
        if len(entry.report_json.encode()) > MAX_REPORT_BYTES:
            raise ReportTooLargeError("report too large to save")
        with self._transaction() as conn:
            conn.execute(_INSERT, _row_values(entry))
            evicted: int = conn.execute(_EVICT, (self._max_reviews,)).rowcount
        return evicted

    def page(self, before: int | None, limit: int) -> StoredPage:
        """Up to `limit` reviews older than the cursor `before` (all, when None), newest first."""
        cursor = MAX_CURSOR if before is None else before
        with self._connect() as conn:
            rows = conn.execute(_PAGE, (cursor, limit)).fetchall()
        items: list[HistoryItem] = []
        skipped = 0
        for row in rows:
            try:
                items.append(_item(row))
            except ValidationError:
                skipped += 1
        next_before = rows[-1]["seq"] if len(rows) == limit else None
        return StoredPage(HistoryPage(items=items, next_before=next_before), skipped)

    def get(self, review_id: str) -> SavedReview | None:
        """The stored review, or None. Raises `InvalidSavedReviewError` for a row that doesn't
        validate."""
        with self._connect() as conn:
            row = conn.execute(_GET, (review_id,)).fetchone()
        if row is None:
            return None
        try:
            return SavedReview(
                item=_item(row), report=ReviewReport.model_validate_json(row["report_json"])
            )
        except ValidationError:
            raise InvalidSavedReviewError("stored review doesn't validate") from None

    def delete(self, review_id: str) -> bool:
        """Delete one review. False when there was none with that id."""
        with self._transaction() as conn:
            deleted: int = conn.execute(_DELETE, (review_id,)).rowcount
        return deleted == 1

    def _prepare_file(self) -> None:
        folder = self._path.parent
        if is_link(folder):
            raise UnsafeFileError("link")
        folder.parent.mkdir(parents=True, exist_ok=True)
        try:
            make_owner_only_dir(folder)
        except FileExistsError:
            ensure_owner_only_dir(folder)
        if check_owner_only(self._path):
            return
        try:
            # An empty file is an empty database to SQLite.
            create_new_owner_only(self._path, b"")
        except FileExistsError:
            # Made in between (or a link planted): judge what's there now.
            if not check_owner_only(self._path):
                raise UnsafeFileError("not_regular") from None

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # Re-checked on every use, not only at startup: a link or wider file swapped in later is
        # refused. A missing file falls through to SQLite, which won't create one (`mode=rw`).
        check_owner_only(self._path)
        # `absolute()`, not `resolve()`: a link anywhere in the name is never followed silently.
        uri = f"{self._path.absolute().as_uri()}?mode=rw"
        with closing(
            sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
        ) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            # Deleted and evicted reviews are overwritten with zeros, not left in free pages: the
            # owner deletes a review to remove its private excerpts (FR6).
            conn.execute("PRAGMA secure_delete = ON")
            yield conn

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                rollback(conn)
                raise


def _row_values(entry: HistoryEntry) -> tuple[Any, ...]:
    item = entry.item
    tally = item.tally
    return (
        item.id,
        item.pr.owner,
        item.pr.repo,
        item.pr.number,
        item.title,
        item.head_sha,
        item.mode,
        item.provider,
        item.model,
        None if item.started_at is None else _utc_text(item.started_at),
        _utc_text(item.finished_at),
        tally.claims,
        tally.supported,
        tally.contradicted,
        tally.insufficient_evidence,
        tally.analysis_failed,
        entry.report_json,
    )


def _utc_text(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def _item(row: sqlite3.Row) -> HistoryItem:
    return HistoryItem.model_validate(
        {
            "id": row["id"],
            "pr": {"owner": row["owner"], "repo": row["repo"], "number": row["number"]},
            "title": row["title"],
            "head_sha": row["head_sha"],
            "mode": row["mode"],
            "provider": row["provider"],
            "model": row["model"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "tally": {
                "claims": row["claims"],
                "supported": row["supported"],
                "contradicted": row["contradicted"],
                "insufficient_evidence": row["insufficient_evidence"],
                "analysis_failed": row["analysis_failed"],
            },
        }
    )
