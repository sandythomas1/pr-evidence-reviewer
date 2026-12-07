"""The async face of the review history, used by the app's lifespan, the job runner and the API.

Every SQLite call runs in a worker thread (`asyncio.to_thread`), never on the event loop. `open()`
never raises: if the database can't be used, `status` says why, a warning is logged once with a
reason code, and the rest of the runner works. While history isn't ready, `save()` does nothing and
every read or delete raises `HistoryUnavailableError` (503).

Logs carry ids, counts, reason codes and error type names only: never PR text, titles or repo names.
"""

import asyncio
import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pr_evidence_reviewer.errors import HistoryUnavailableError
from pr_evidence_reviewer.fs.owner_only import PermissionsNotKeptError, UnsafeFileError
from pr_evidence_reviewer.history.models import (
    HistoryPage,
    SavedReview,
    entry_from_view,
)
from pr_evidence_reviewer.history.store import (
    HistoryStore,
    InvalidSavedReviewError,
    ReportTooLargeError,
)
from pr_evidence_reviewer.review.jobs import ReviewJobView

logger = logging.getLogger(__name__)

HistoryStatus = Literal["ready", "too_new", "unavailable"]
UnavailableReason = Literal["too_new", "unsafe_file", "db_error"]


class ReviewHistory:
    def __init__(self, path: Path, *, max_reviews: int) -> None:
        self._store = HistoryStore(path, max_reviews=max_reviews)
        self._status: HistoryStatus = "unavailable"

    @property
    def status(self) -> HistoryStatus:
        return self._status

    async def open(self) -> None:
        """Create or check the database and migrate it. Never raises."""
        try:
            outcome = await asyncio.to_thread(self._store.open)
        except (UnsafeFileError, PermissionsNotKeptError) as error:
            self._unavailable("unsafe_file", error)
            return
        except Exception as error:
            self._unavailable("db_error", error)
            return
        if outcome.status == "too_new":
            self._status = "too_new"
            logger.warning("History unavailable", extra={"reason": "too_new"})
            return
        self._status = "ready"
        if outcome.from_version != outcome.to_version:
            logger.info(
                "History migrated",
                extra={"from": outcome.from_version, "to": outcome.to_version},
            )

    async def save(self, view: ReviewJobView) -> None:
        """Keep a succeeded review. A database error is raised for the caller to log; a review that
        can't be kept for a known reason is logged here and skipped."""
        if self._status != "ready":
            logger.warning("Review not saved to history", extra={"reason": "unavailable"})
            return
        try:
            evicted = await asyncio.to_thread(self._save, view)
        except ReportTooLargeError:
            logger.warning("Review not saved to history", extra={"reason": "too_large"})
            return
        except UnsafeFileError as error:
            self._unavailable("unsafe_file", error)
            logger.warning("Review not saved to history", extra={"reason": "unavailable"})
            return
        logger.info("Review saved to history", extra={"evicted": evicted})

    async def page(self, before: int | None, limit: int) -> HistoryPage:
        self._require_ready()
        stored = await self._read(self._store.page, before, limit)
        if stored.skipped:
            logger.warning("Saved reviews skipped", extra={"count": stored.skipped})
        return stored.page

    async def get(self, review_id: str) -> SavedReview | None:
        """The saved review, or None when there's none with that id or its row doesn't validate."""
        self._require_ready()
        try:
            return await self._read(self._store.get, review_id)
        except InvalidSavedReviewError:
            logger.warning("Saved reviews skipped", extra={"count": 1})
            return None

    async def delete(self, review_id: str) -> bool:
        self._require_ready()
        return await self._read(self._store.delete, review_id)

    def _save(self, view: ReviewJobView) -> int:
        # Serialising the report is CPU work, so it runs in the worker thread too.
        return self._store.save(entry_from_view(view))

    async def _read[**P, T](
        self, operation: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        try:
            return await asyncio.to_thread(operation, *args, **kwargs)
        except UnsafeFileError as error:
            # The file was swapped or widened after startup: stop using it until a restart.
            self._unavailable("unsafe_file", error)
            raise HistoryUnavailableError() from None
        except sqlite3.Error as error:
            logger.warning("Saved reviews couldn't be read", extra={"error": type(error).__name__})
            raise HistoryUnavailableError() from None

    def _require_ready(self) -> None:
        if self._status != "ready":
            raise HistoryUnavailableError(too_new=self._status == "too_new")

    def _unavailable(self, reason: UnavailableReason, error: BaseException) -> None:
        self._status = "unavailable"
        logger.warning(
            "History unavailable", extra={"reason": reason, "error": type(error).__name__}
        )
