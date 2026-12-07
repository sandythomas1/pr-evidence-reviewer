"""/api/history: list saved reviews, open one, check whether its pull request has moved, delete one.

HTTP only: guard, parse, and map to responses. The history itself is `history.service.ReviewHistory`,
opened in the app's lifespan. Reads use the local peer guard and delete the local write guard, each
with the saved-reviews refusal message; the guards run as route dependencies, so a refused request
never reaches the database. Malformed, unknown and unreadable ids all get the same 404, checked
before the store is touched (threat T9). While history is unavailable every route is a 503. Every
response under /api/history is `no-store` (installed by the app).
"""

import re
from typing import Annotated, Protocol, cast

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel

from pr_evidence_reviewer.api.errors import ErrorResponse
from pr_evidence_reviewer.api.guards import require_history_peer, require_history_write
from pr_evidence_reviewer.api.snapshots import SnapshotSource
from pr_evidence_reviewer.domain.pull_request import PullRequestRef
from pr_evidence_reviewer.errors import SavedReviewNotFoundError
from pr_evidence_reviewer.history.models import HistoryPage, SavedReview
from pr_evidence_reviewer.history.service import ReviewHistory
from pr_evidence_reviewer.history.store import MAX_CURSOR

HISTORY_PATH = "/api/history"
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 50
# Saved reviews keep their job's id (`secrets.token_hex(16)`). Anything else is the same 404.
_HISTORY_ID = re.compile(r"[0-9a-f]{32}")

router = APIRouter(prefix=HISTORY_PATH)


class HeadSource(Protocol):
    async def fetch_head_sha(self, ref: PullRequestRef) -> str: ...


class SnapshotHeadSource:
    """A head source for a snapshot source with no `fetch_head_sha` of its own (test fakes)."""

    def __init__(self, source: SnapshotSource) -> None:
        self._source = source

    async def fetch_head_sha(self, ref: PullRequestRef) -> str:
        return (await self._source.fetch_snapshot(ref)).head.sha


def head_source_for(source: SnapshotSource) -> HeadSource:
    """The snapshot source itself when it can read just the head (the GitHub client), else an
    adapter that reads a whole snapshot."""
    if callable(getattr(source, "fetch_head_sha", None)):
        return cast(HeadSource, source)
    return SnapshotHeadSource(source)


class HeadCheck(BaseModel):
    stored_head: str
    current_head: str
    moved: bool


def _errors(*statuses: int) -> dict[int | str, dict[str, object]]:
    return {status: {"model": ErrorResponse} for status in statuses}


def _checked_id(review_id: str) -> str:
    if _HISTORY_ID.fullmatch(review_id) is None:
        raise SavedReviewNotFoundError()
    return review_id


def _history(request: Request) -> ReviewHistory:
    history: ReviewHistory = request.app.state.history
    return history


async def _saved(request: Request, review_id: str) -> SavedReview:
    saved = await _history(request).get(_checked_id(review_id))
    if saved is None:
        raise SavedReviewNotFoundError()
    return saved


@router.get(
    "",
    response_model=HistoryPage,
    responses=_errors(403, 422, 503),
    dependencies=[Depends(require_history_peer)],
)
async def list_saved_reviews(
    request: Request,
    before: Annotated[int | None, Query(ge=1, le=MAX_CURSOR)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> HistoryPage:
    """Saved reviews, newest first. Pass a page's `next_before` as `before` for older ones."""
    return await _history(request).page(before, limit)


@router.get(
    "/{review_id}",
    response_model=SavedReview,
    responses=_errors(403, 404, 503),
    dependencies=[Depends(require_history_peer)],
)
async def get_saved_review(review_id: str, request: Request) -> SavedReview:
    """One saved review with its full report."""
    return await _saved(request, review_id)


@router.get(
    "/{review_id}/head",
    response_model=HeadCheck,
    responses=_errors(401, 403, 404, 429, 502, 503),
    dependencies=[Depends(require_history_peer)],
)
async def check_head(review_id: str, request: Request) -> HeadCheck:
    """Whether the pull request has new commits since this review: one read from GitHub."""
    saved = await _saved(request, review_id)
    head_source: HeadSource = request.app.state.head_source
    current = await head_source.fetch_head_sha(saved.item.pr)
    stored = saved.item.head_sha
    return HeadCheck(stored_head=stored, current_head=current, moved=current != stored)


@router.delete(
    "/{review_id}",
    status_code=204,
    response_class=Response,
    responses=_errors(403, 404, 503),
    dependencies=[Depends(require_history_write)],
)
async def delete_saved_review(review_id: str, request: Request) -> Response:
    """Delete one saved review for good. Send `X-Requested-With: prev`."""
    if not await _history(request).delete(_checked_id(review_id)):
        raise SavedReviewNotFoundError()
    return Response(status_code=204)
