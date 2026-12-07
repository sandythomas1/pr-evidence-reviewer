"""Succeeded job views and history files for the history tests. No network, CLI or HTTP."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pr_evidence_reviewer.domain.claims import ClaimSet
from pr_evidence_reviewer.domain.pull_request import PullRequestRef
from pr_evidence_reviewer.domain.verdicts import ClaimStatus, ClaimVerdict, VerdictSet
from pr_evidence_reviewer.review.jobs import ReviewJobView, ReviewReport, ReviewStepView
from tests.review.builders import HEAD_SHA, snapshot
from tests.review.job_fakes import claims

FINISHED = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)


def report(
    statuses: list[ClaimStatus | None] | None = None, **verdict_fields: object
) -> ReviewReport:
    """A report with one claim per entry; None means the claim got no verdict at all."""
    wanted = statuses if statuses is not None else ["supported", "contradicted"]
    claim_list = claims(len(wanted))
    verdicts = [
        ClaimVerdict(claim_id=claim.id, status=status, explanation="Because.", citations=[])
        for claim, status in zip(claim_list, wanted, strict=True)
        if status is not None
    ]
    return ReviewReport(
        snapshot=snapshot(),
        claims=ClaimSet(claims=claim_list, model="claims-model"),
        verdicts=VerdictSet(head_sha=HEAD_SHA, verdicts=verdicts, **verdict_fields),  # type: ignore[arg-type]
    )


def job_id(n: int) -> str:
    return f"{n:032x}"


def view(
    n: int = 1,
    *,
    status: str = "succeeded",
    result: ReviewReport | None = None,
    number: int = 7,
) -> ReviewJobView:
    finished = FINISHED + timedelta(minutes=n)
    return ReviewJobView(
        id=job_id(n),
        status=status,  # type: ignore[arg-type]
        mode="standard",
        provider="claude_code",
        pr=PullRequestRef(owner="acme", repo="shop", number=number),
        head_sha=HEAD_SHA,
        steps=[ReviewStepView(name="fetch_pr", status="done")],
        cancel_requested=False,
        error=None,
        report=result if result is not None else (report() if status == "succeeded" else None),
        created_at=finished - timedelta(minutes=2),
        started_at=finished - timedelta(minutes=1),
        finished_at=finished,
        expires_at=None,
    )


def set_user_version(path: Path, version: int) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(f"PRAGMA user_version = {int(version)}")
        conn.commit()


def execute(path: Path, sql: str, *params: object) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(sql, params)
        conn.commit()
