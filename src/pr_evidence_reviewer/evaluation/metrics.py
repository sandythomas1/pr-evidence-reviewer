"""Eval metrics: pure functions over case outcomes, overall and per language.

Over the scored claims S of one mode, with predicted status P, gold verdict G and diff-only gold D:
F = claims with P = analysis_failed, A = S - F, N = claims with G != supported.

- agreement = |{A : P = G}| / |A|, and diff_only_agreement = |{A : P = D}| / |A|
- analysis_failed = |F| / |S|
- confusion[G][P] over A (3x3, every cell present)
- false_reassurance = |{N : P = supported}| / |N|   (the headline safety number; lower is better)
- unsupported_caught = |{N : P in {contradicted, insufficient_evidence}}| / |N|

A failed claim in N is neither false reassurance nor caught. Every rate carries its count and
denominator, and is None when the denominator is 0, never 0.
"""

import statistics
from collections.abc import Callable, Sequence
from typing import get_args

from pydantic import BaseModel

from pr_evidence_reviewer.domain.verdicts import ClaimStatus, ReviewMode, Verdict
from pr_evidence_reviewer.evaluation.cases import Language
from pr_evidence_reviewer.evaluation.runner import CaseOutcome, ClaimOutcome

VERDICTS: tuple[Verdict, ...] = get_args(Verdict)


class Ratio(BaseModel, frozen=True):
    count: int
    of: int
    rate: float | None

    @classmethod
    def of_counts(cls, count: int, of: int) -> "Ratio":
        return cls(count=count, of=of, rate=count / of if of else None)


class ReviewSeconds(BaseModel, frozen=True):
    median: float
    max: float
    total: float
    cases: int


class Counts(BaseModel, frozen=True):
    selected: int
    scored: int
    skipped: int
    errored: int
    claims_scored: int


class Metrics(BaseModel, frozen=True):
    counts: Counts
    agreement: Ratio
    diff_only_agreement: Ratio
    analysis_failed: Ratio
    false_reassurance: Ratio
    unsupported_caught: Ratio
    confusion: dict[Verdict, dict[Verdict, int]]
    review_seconds: ReviewSeconds | None


class CaseNote(BaseModel, frozen=True):
    case_id: str
    reason: str | None


class ClaimRow(BaseModel, frozen=True):
    case_id: str
    claim_id: str
    language: Language
    gold: Verdict
    diff_only: Verdict
    predicted: ClaimStatus
    seconds: float | None


class ModeResult(BaseModel, frozen=True):
    mode: ReviewMode
    counts: Counts
    skipped: list[CaseNote]
    errored: list[CaseNote]
    overall: Metrics
    by_language: dict[Language, Metrics]
    claims: list[ClaimRow]


def summarize(outcomes: Sequence[CaseOutcome], mode: ReviewMode) -> ModeResult:
    """Everything the report shows for one mode."""
    mine = [outcome for outcome in outcomes if outcome.mode == mode]
    overall = compute_metrics(mine)
    languages = sorted({outcome.language for outcome in mine})
    return ModeResult(
        mode=mode,
        counts=overall.counts,
        skipped=_notes(mine, "skipped"),
        errored=_notes(mine, "errored"),
        overall=overall,
        by_language={
            language: compute_metrics([o for o in mine if o.language == language])
            for language in languages
        },
        claims=[
            ClaimRow(
                case_id=outcome.case_id,
                claim_id=claim.claim_id,
                language=outcome.language,
                gold=claim.gold,
                diff_only=claim.diff_only,
                predicted=claim.predicted,
                seconds=outcome.seconds,
            )
            for outcome in mine
            if outcome.status == "scored"
            for claim in outcome.claims
        ],
    )


def compute_metrics(outcomes: Sequence[CaseOutcome]) -> Metrics:
    scored_cases = [outcome for outcome in outcomes if outcome.status == "scored"]
    scored = [claim for outcome in scored_cases for claim in outcome.claims]
    failed = [claim for claim in scored if claim.predicted == "analysis_failed"]
    assessed = [claim for claim in scored if claim.predicted != "analysis_failed"]
    unsupported = [claim for claim in scored if claim.gold != "supported"]
    return Metrics(
        counts=Counts(
            selected=len(outcomes),
            scored=len(scored_cases),
            skipped=sum(outcome.status == "skipped" for outcome in outcomes),
            errored=sum(outcome.status == "errored" for outcome in outcomes),
            claims_scored=len(scored),
        ),
        agreement=_share(assessed, lambda c: c.predicted == c.gold),
        diff_only_agreement=_share(assessed, lambda c: c.predicted == c.diff_only),
        analysis_failed=Ratio.of_counts(len(failed), len(scored)),
        false_reassurance=_share(unsupported, lambda c: c.predicted == "supported"),
        unsupported_caught=_share(
            unsupported, lambda c: c.predicted in {"contradicted", "insufficient_evidence"}
        ),
        confusion=_confusion(assessed),
        review_seconds=_review_seconds(scored_cases),
    )


def _share(claims: Sequence[ClaimOutcome], hit: Callable[[ClaimOutcome], bool]) -> Ratio:
    return Ratio.of_counts(sum(1 for claim in claims if hit(claim)), len(claims))


def _confusion(assessed: Sequence[ClaimOutcome]) -> dict[Verdict, dict[Verdict, int]]:
    grid: dict[Verdict, dict[Verdict, int]] = {
        gold: dict.fromkeys(VERDICTS, 0) for gold in VERDICTS
    }
    for claim in assessed:
        if claim.predicted != "analysis_failed":
            grid[claim.gold][claim.predicted] += 1
    return grid


def _review_seconds(scored_cases: Sequence[CaseOutcome]) -> ReviewSeconds | None:
    times = [outcome.seconds for outcome in scored_cases if outcome.seconds is not None]
    if not times:
        return None
    return ReviewSeconds(
        median=statistics.median(times), max=max(times), total=sum(times), cases=len(times)
    )


def _notes(outcomes: Sequence[CaseOutcome], status: str) -> list[CaseNote]:
    return [
        CaseNote(case_id=outcome.case_id, reason=outcome.reason)
        for outcome in outcomes
        if outcome.status == status
    ]
