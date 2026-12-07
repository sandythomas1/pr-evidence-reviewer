"""What the history keeps and serves: one row per succeeded review, and its full report.

The API returns these models as they are (see specs/review-history/plan.md, API Contract). The list
cursor (`seq`) is never part of an item; it only appears as a page's `next_before`.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Self

from pydantic import BaseModel, model_validator

from pr_evidence_reviewer.domain.pull_request import (
    PullRequestRef,
    is_commit_sha,
    is_valid_pull_request_ref,
)
from pr_evidence_reviewer.domain.verdicts import ClaimStatus, ReviewMode
from pr_evidence_reviewer.review.jobs import ReviewJobView, ReviewReport


class VerdictTally(BaseModel, frozen=True):
    """How many claims got each status. A claim with no verdict counts as `analysis_failed`."""

    claims: int
    supported: int
    contradicted: int
    insufficient_evidence: int
    analysis_failed: int


class HistoryItem(BaseModel, frozen=True):
    id: str
    pr: PullRequestRef
    title: str
    head_sha: str
    mode: ReviewMode
    provider: str
    model: str | None
    started_at: datetime | None
    finished_at: datetime
    tally: VerdictTally

    @model_validator(mode="after")
    def _ref_and_head_are_well_formed(self) -> Self:
        """A stored row is re-checked on read: its ref feeds a GitHub request (the head check), so a
        tampered owner, repo, number or commit makes the row invalid (skipped, or a 404)."""
        if not is_valid_pull_request_ref(self.pr):
            raise ValueError("pull request reference isn't valid")
        if not is_commit_sha(self.head_sha):
            raise ValueError("head commit isn't a commit id")
        return self


class HistoryPage(BaseModel, frozen=True):
    """Newest first. `next_before` is the cursor for older reviews, or None on the last page."""

    items: list[HistoryItem]
    next_before: int | None


class SavedReview(BaseModel, frozen=True):
    item: HistoryItem
    report: ReviewReport


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """A review ready to store: its list item and its report, serialised once."""

    item: HistoryItem
    report_json: str


class NotSavableError(ValueError):
    """The view isn't a succeeded review with a report. A programming error, never user input."""


def tally_for(report: ReviewReport) -> VerdictTally:
    """Count each claim once, by its verdict's status (the same rule as the page's counts)."""
    status_by_claim = {verdict.claim_id: verdict.status for verdict in report.verdicts.verdicts}
    counts: dict[ClaimStatus, int] = {
        "supported": 0,
        "contradicted": 0,
        "insufficient_evidence": 0,
        "analysis_failed": 0,
    }
    for claim in report.claims.claims:
        counts[status_by_claim.get(claim.id, "analysis_failed")] += 1
    return VerdictTally(claims=len(report.claims.claims), **counts)


def entry_from_view(view: ReviewJobView) -> HistoryEntry:
    """The history entry for a succeeded job's view. Raises `NotSavableError` for any other."""
    report = view.report
    if view.status != "succeeded" or report is None or view.finished_at is None:
        raise NotSavableError("only a succeeded review with a report is saved")
    item = HistoryItem(
        id=view.id,
        pr=view.pr,
        title=report.snapshot.title,
        head_sha=report.snapshot.head.sha,
        mode=view.mode,
        provider=view.provider,
        model=report.verdicts.model or report.claims.model,
        started_at=view.started_at,
        finished_at=view.finished_at,
        tally=tally_for(report),
    )
    return HistoryEntry(item=item, report_json=report.model_dump_json())
