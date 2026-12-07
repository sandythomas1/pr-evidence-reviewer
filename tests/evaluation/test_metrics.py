"""Metrics, checked against numbers worked out by hand. Every rate carries its count and denominator,
and a rate with nothing to divide by is None, never 0."""

from typing import get_args

from hypothesis import given
from hypothesis import strategies as st

from pr_evidence_reviewer.domain.verdicts import ClaimStatus, Verdict
from pr_evidence_reviewer.evaluation.metrics import Ratio, compute_metrics, summarize
from pr_evidence_reviewer.evaluation.runner import CaseOutcome, ClaimOutcome

VERDICTS: tuple[Verdict, ...] = get_args(Verdict)
STATUSES: tuple[ClaimStatus, ...] = get_args(ClaimStatus)


def claim(claim_id: str, gold: Verdict, diff_only: Verdict, predicted: ClaimStatus) -> ClaimOutcome:
    return ClaimOutcome(claim_id=claim_id, gold=gold, diff_only=diff_only, predicted=predicted)


def scored(case_id: str, language: str, seconds: float, claims: list[ClaimOutcome]) -> CaseOutcome:
    return CaseOutcome(
        case_id=case_id,
        language=language,  # type: ignore[arg-type]
        mode="standard",
        status="scored",
        seconds=seconds,
        owner_reviewed=True,
        claims=tuple(claims),
    )


def fixture() -> list[CaseOutcome]:
    """Two scored cases (one python, one go), one skipped, one errored."""
    return [
        scored(
            "py-a-1",
            "python",
            2.0,
            [
                claim("c1", "supported", "supported", "supported"),
                claim("c2", "insufficient_evidence", "insufficient_evidence", "supported"),
                claim("c3", "contradicted", "insufficient_evidence", "contradicted"),
                claim("c4", "insufficient_evidence", "insufficient_evidence", "analysis_failed"),
            ],
        ),
        scored(
            "go-b-2",
            "go",
            4.0,
            [
                claim("c1", "supported", "supported", "insufficient_evidence"),
                claim("c2", "contradicted", "contradicted", "insufficient_evidence"),
            ],
        ),
        CaseOutcome(
            case_id="py-c-3",
            language="python",
            mode="standard",
            status="skipped",
            reason="head_sha_mismatch",
            owner_reviewed=True,
        ),
        CaseOutcome(
            case_id="go-d-4",
            language="go",
            mode="standard",
            status="errored",
            reason="llm_timeout",
            seconds=1.0,
            owner_reviewed=True,
        ),
    ]


def test_ratio_rate_is_none_without_a_denominator() -> None:
    assert Ratio.of_counts(0, 0) == Ratio(count=0, of=0, rate=None)
    assert Ratio.of_counts(1, 4).rate == 0.25


def test_overall_metrics_match_the_hand_computed_numbers() -> None:
    metrics = compute_metrics(fixture())

    assert metrics.counts.model_dump() == {
        "selected": 4,
        "scored": 2,
        "skipped": 1,
        "errored": 1,
        "claims_scored": 6,
    }
    assert metrics.agreement == Ratio.of_counts(2, 5)
    assert metrics.diff_only_agreement == Ratio.of_counts(1, 5)
    assert metrics.analysis_failed == Ratio.of_counts(1, 6)
    assert metrics.false_reassurance == Ratio.of_counts(1, 4)
    assert metrics.unsupported_caught == Ratio.of_counts(2, 4)


def test_confusion_matrix_has_every_cell_and_excludes_analysis_failed() -> None:
    confusion = compute_metrics(fixture()).confusion

    assert confusion == {
        "supported": {"supported": 1, "contradicted": 0, "insufficient_evidence": 1},
        "contradicted": {"supported": 0, "contradicted": 1, "insufficient_evidence": 1},
        "insufficient_evidence": {"supported": 1, "contradicted": 0, "insufficient_evidence": 0},
    }


def test_review_time_uses_scored_cases_only_with_an_even_median() -> None:
    seconds = compute_metrics(fixture()).review_seconds

    assert seconds is not None
    assert seconds.model_dump() == {"median": 3.0, "max": 4.0, "total": 6.0, "cases": 2}


def test_by_language_uses_the_same_formulas_on_each_language() -> None:
    result = summarize(fixture(), "standard")

    assert list(result.by_language) == ["go", "python"]
    python = result.by_language["python"]
    assert python.counts.model_dump() == {
        "selected": 2,
        "scored": 1,
        "skipped": 1,
        "errored": 0,
        "claims_scored": 4,
    }
    assert python.agreement == Ratio.of_counts(2, 3)
    assert python.false_reassurance == Ratio.of_counts(1, 3)
    assert python.unsupported_caught == Ratio.of_counts(1, 3)
    go = result.by_language["go"]
    assert go.agreement == Ratio.of_counts(0, 2)
    assert go.false_reassurance == Ratio.of_counts(0, 1)
    assert go.unsupported_caught == Ratio.of_counts(1, 1)
    assert go.review_seconds is not None
    assert go.review_seconds.median == 4.0


def test_summary_lists_skipped_errored_and_claim_rows() -> None:
    result = summarize(fixture(), "standard")

    assert result.mode == "standard"
    assert result.counts == result.overall.counts
    assert [(n.case_id, n.reason) for n in result.skipped] == [("py-c-3", "head_sha_mismatch")]
    assert [(n.case_id, n.reason) for n in result.errored] == [("go-d-4", "llm_timeout")]
    assert len(result.claims) == 6
    first = result.claims[0]
    assert first.model_dump() == {
        "case_id": "py-a-1",
        "claim_id": "c1",
        "language": "python",
        "gold": "supported",
        "diff_only": "supported",
        "predicted": "supported",
        "seconds": 2.0,
    }


def test_summary_only_counts_the_requested_mode() -> None:
    deep = fixture()[0].model_copy(update={"mode": "deep"})

    result = summarize([*fixture(), deep], "deep")

    assert result.counts.selected == 1
    assert result.counts.claims_scored == 4


def test_nothing_scored_gives_none_rates_not_zero() -> None:
    metrics = compute_metrics(fixture()[2:])

    for ratio in (
        metrics.agreement,
        metrics.diff_only_agreement,
        metrics.analysis_failed,
        metrics.false_reassurance,
        metrics.unsupported_caught,
    ):
        assert ratio == Ratio(count=0, of=0, rate=None)
    assert metrics.review_seconds is None


def test_no_gold_unsupported_claims_leaves_the_safety_rates_undefined() -> None:
    outcome = scored("py-a-1", "python", 1.0, [claim("c1", "supported", "supported", "supported")])

    metrics = compute_metrics([outcome])

    assert metrics.false_reassurance.rate is None
    assert metrics.unsupported_caught.rate is None
    assert metrics.agreement.rate == 1.0


def test_every_claim_failed_leaves_agreement_undefined() -> None:
    outcome = scored(
        "py-a-1", "python", 1.0, [claim("c1", "supported", "supported", "analysis_failed")]
    )

    metrics = compute_metrics([outcome])

    assert metrics.agreement == Ratio(count=0, of=0, rate=None)
    assert metrics.analysis_failed == Ratio.of_counts(1, 1)


def test_an_empty_run_summarizes() -> None:
    result = summarize([], "standard")

    assert result.counts.selected == 0
    assert result.by_language == {}
    assert result.claims == []


claim_pairs = st.lists(
    st.tuples(st.sampled_from(VERDICTS), st.sampled_from(STATUSES)), min_size=0, max_size=40
)


@given(claim_pairs)
def test_gold_unsupported_claims_are_partitioned(pairs: list[tuple[Verdict, ClaimStatus]]) -> None:
    """Each gold-not-supported claim is false reassurance, caught, or analysis failed: exactly one."""
    outcome = scored(
        "py-a-1",
        "python",
        1.0,
        [claim(f"c{n}", gold, gold, predicted) for n, (gold, predicted) in enumerate(pairs, 1)],
    )

    metrics = compute_metrics([outcome])

    unsupported = [p for g, p in pairs if g != "supported"]
    failed_unsupported = sum(p == "analysis_failed" for p in unsupported)
    assert metrics.false_reassurance.of == len(unsupported)
    assert metrics.unsupported_caught.of == len(unsupported)
    assert (
        metrics.false_reassurance.count + metrics.unsupported_caught.count + failed_unsupported
        == len(unsupported)
    )
    assessed = sum(p != "analysis_failed" for _, p in pairs)
    assert metrics.agreement.of == assessed
    assert sum(sum(row.values()) for row in metrics.confusion.values()) == assessed
    assert metrics.analysis_failed.of == len(pairs)
