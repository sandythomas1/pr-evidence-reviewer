"""The eval runner: gold claims through the app's review path, one case at a time, with fakes only."""

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.domain.verdicts import AssessmentOutput, ClaimVerdict, VerdictSet
from pr_evidence_reviewer.errors import (
    DeepReviewUnsupportedError,
    GitHubNotFoundError,
    GitHubRateLimitedError,
    ProviderTimeoutError,
    UnknownProviderError,
)
from pr_evidence_reviewer.evaluation.cases import EvalCase
from pr_evidence_reviewer.evaluation.runner import (
    EvalEnvironment,
    EvalRun,
    EvalRunner,
    predicted_statuses,
    skipped_outcome,
)
from tests.checkout.fakes import FakeArchiveSource
from tests.evaluation.builders import case_dict, claim_dict
from tests.evaluation.fakes import (
    FakePullRequests,
    ManualClock,
    ScriptedReviewer,
    StandardOnly,
)
from tests.review.builders import head_files, snapshot

pytestmark = pytest.mark.anyio

SECRET = "zqx-secret-error-text"


def make_case(name: str = "demo", number: int = 7, **overrides: Any) -> EvalCase:
    claims = [
        claim_dict("c1", quote=f"{name} retries uploads.", verdict="supported"),
        claim_dict(
            "c2",
            quote=f"{name} is ten times faster.",
            verdict="insufficient_evidence",
            kind="performance",
        ),
        claim_dict("c3", quote=f"{name} adds tests.", verdict="contradicted", kind="test"),
    ]
    return EvalCase.model_validate(case_dict(name, number, claims=claims, **overrides))


def runner_for(
    tmp_path: Path,
    source: FakePullRequests,
    providers: Sequence[Any],
    *,
    clock: ManualClock | None = None,
    log_ids: bool = True,
) -> EvalRunner:
    env = EvalEnvironment(
        snapshot_source=source,
        providers=list(providers),
        archive_source=FakeArchiveSource(head_files(snapshot())),
    )
    settings = Settings(
        cache_dir=tmp_path / "cache", data_dir=tmp_path / "data", evals_dir=tmp_path / "evals"
    )
    return EvalRunner(env, settings, log_ids=log_ids, clock=clock or ManualClock())


async def run(
    tmp_path: Path,
    cases: list[EvalCase],
    reviewer: ScriptedReviewer,
    *,
    source: FakePullRequests | None = None,
    modes: tuple[Any, ...] = ("standard",),
    provider_id: str | None = None,
    providers: Sequence[Any] | None = None,
    **runner: Any,
) -> EvalRun:
    return await runner_for(
        tmp_path, source or FakePullRequests(), providers or [reviewer], **runner
    ).run(cases, modes, provider_id)


def all_right(case: EvalCase) -> dict[str, str]:
    return {claim.quote: claim.verdict for claim in case.claims}


async def test_gold_claims_go_straight_to_the_assessor(tmp_path: Path) -> None:
    case = make_case()
    reviewer = ScriptedReviewer(all_right(case))

    result = await run(tmp_path, [case], reviewer)

    [request] = reviewer.sent
    assert request.output_type is AssessmentOutput
    assert request.claims == [
        {"id": c.id, "kind": c.kind, "statement": c.statement, "quote": c.quote}
        for c in case.claims
    ]
    [outcome] = result.outcomes
    assert outcome.status == "scored"
    assert [(c.claim_id, c.gold, c.predicted) for c in outcome.claims] == [
        ("c1", "supported", "supported"),
        ("c2", "insufficient_evidence", "insufficient_evidence"),
        ("c3", "contradicted", "contradicted"),
    ]
    assert result.provider == "claude_code"
    assert result.model == "scripted-1"


async def test_diff_only_gold_is_carried_into_the_outcome(tmp_path: Path) -> None:
    claims = [
        claim_dict("c1", verdict="supported", diff_only_verdict="insufficient_evidence"),
        claim_dict("c2", verdict="insufficient_evidence"),
    ]
    case = EvalCase.model_validate(case_dict(claims=claims))

    result = await run(tmp_path, [case], ScriptedReviewer())

    assert [c.diff_only for c in result.outcomes[0].claims] == [
        "insufficient_evidence",
        "insufficient_evidence",
    ]


async def test_a_different_head_commit_is_skipped_and_never_reviewed(tmp_path: Path) -> None:
    reviewer = ScriptedReviewer()

    result = await run(
        tmp_path, [make_case()], reviewer, source=FakePullRequests(heads={7: "c" * 40})
    )

    [outcome] = result.outcomes
    assert (outcome.status, outcome.reason) == ("skipped", "head_sha_mismatch")
    assert outcome.claims == ()
    assert reviewer.sent == []


async def test_a_failing_case_does_not_stop_the_run(tmp_path: Path) -> None:
    first, second = make_case("alpha", 1), make_case("beta", 2)
    source = FakePullRequests(errors={1: GitHubNotFoundError("gone")})

    result = await run(
        tmp_path, [first, second], ScriptedReviewer(all_right(second)), source=source
    )

    assert [(o.case_id, o.status, o.reason) for o in result.outcomes] == [
        ("py-alpha-1", "errored", "github_not_found"),
        ("py-beta-2", "scored", None),
    ]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (GitHubRateLimitedError(SECRET), "github_rate_limited"),
        (TimeoutError(SECRET), "timeout"),
        (RuntimeError(SECRET), "unexpected_error"),
    ],
)
async def test_fetch_errors_keep_the_reason_class_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, error: Exception, reason: str
) -> None:
    caplog.set_level(logging.DEBUG)

    result = await run(
        tmp_path, [make_case()], ScriptedReviewer(), source=FakePullRequests(errors={7: error})
    )

    [outcome] = result.outcomes
    assert (outcome.status, outcome.reason) == ("errored", reason)
    assert SECRET not in result.model_dump_json()
    assert SECRET not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


async def test_an_unexpected_review_error_is_recorded_without_its_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    case = make_case()
    reviewer = ScriptedReviewer(failures={("standard", case.claims[0].quote): RuntimeError(SECRET)})

    result = await run(tmp_path, [case], reviewer)

    [outcome] = result.outcomes
    assert (outcome.status, outcome.reason) == ("errored", "unexpected_error")
    assert SECRET not in result.model_dump_json()
    assert SECRET not in caplog.text


async def test_a_provider_failure_on_every_claim_is_an_error_not_a_score(tmp_path: Path) -> None:
    case = make_case()
    failure = ProviderTimeoutError("The model took too long.")
    reviewer = ScriptedReviewer(failures={("standard", case.claims[0].quote): failure})

    result = await run(tmp_path, [case], reviewer)

    [outcome] = result.outcomes
    assert (outcome.status, outcome.reason) == ("errored", "all_claims_failed")
    assert outcome.claims == ()


async def test_a_partly_failed_case_is_still_scored(tmp_path: Path) -> None:
    case = make_case()
    reviewer = ScriptedReviewer(all_right(case), skip=frozenset({case.claims[1].quote}))

    result = await run(tmp_path, [case], reviewer)

    [outcome] = result.outcomes
    assert outcome.status == "scored"
    assert [c.predicted for c in outcome.claims] == [
        "supported",
        "analysis_failed",
        "contradicted",
    ]


def test_a_missing_verdict_counts_as_analysis_failed() -> None:
    verdicts = VerdictSet(
        head_sha="a" * 40,
        verdicts=[
            ClaimVerdict(claim_id="c1", status="supported", explanation="", citations=[]),
            ClaimVerdict(claim_id="c9", status="supported", explanation="", citations=[]),
        ],
    )

    assert predicted_statuses(verdicts, ["c1", "c2"]) == {
        "c1": "supported",
        "c2": "analysis_failed",
    }


async def test_review_time_covers_the_review_and_not_the_fetch(tmp_path: Path) -> None:
    clock = ManualClock()
    reviewer = ScriptedReviewer(clock=clock, review_seconds=2.5)
    source = FakePullRequests(clock=clock, fetch_seconds=100.0)

    result = await run(tmp_path, [make_case()], reviewer, source=source, clock=clock)

    assert result.outcomes[0].seconds == 2.5


async def test_both_modes_share_one_snapshot_and_report_in_order(tmp_path: Path) -> None:
    case = make_case()
    reviewer = ScriptedReviewer(all_right(case))
    source = FakePullRequests()

    result = await run(tmp_path, [case], reviewer, source=source, modes=("standard", "deep"))

    assert len(source.refs) == 1
    assert [(o.mode, o.status) for o in result.outcomes] == [
        ("standard", "scored"),
        ("deep", "scored"),
    ]
    assert [request.mode for request in reviewer.sent] == ["standard", "deep"]


@pytest.mark.parametrize(("failing", "other"), [("deep", "standard"), ("standard", "deep")])
async def test_with_both_modes_a_case_is_scored_in_both_or_neither(
    tmp_path: Path, failing: str, other: str
) -> None:
    case = make_case()
    reviewer = ScriptedReviewer(
        all_right(case), failures={(failing, case.claims[0].quote): RuntimeError(SECRET)}
    )

    result = await run(tmp_path, [case], reviewer, modes=("standard", "deep"))

    by_mode = {o.mode: o for o in result.outcomes}
    assert (by_mode[failing].status, by_mode[failing].reason) == ("errored", "unexpected_error")
    assert (by_mode[other].status, by_mode[other].reason) == ("errored", "paired_mode_errored")
    assert by_mode[other].claims == ()


async def test_both_modes_pin_the_deep_provider_for_standard(tmp_path: Path) -> None:
    case = make_case()
    first_ready = StandardOnly()
    reviewer = ScriptedReviewer(all_right(case))

    result = await run(
        tmp_path,
        [case],
        reviewer,
        modes=("standard", "deep"),
        providers=[first_ready, reviewer],
    )

    assert first_ready.calls == 0
    assert [request.mode for request in reviewer.sent] == ["standard", "deep"]
    assert result.provider == "claude_code"


async def test_an_unknown_provider_fails_before_any_case(tmp_path: Path) -> None:
    source = FakePullRequests()

    with pytest.raises(UnknownProviderError):
        await run(tmp_path, [make_case()], ScriptedReviewer(), source=source, provider_id="nope")

    assert source.refs == []


async def test_deep_without_a_deep_provider_fails_before_any_case(tmp_path: Path) -> None:
    source = FakePullRequests()

    with pytest.raises(DeepReviewUnsupportedError):
        await run(
            tmp_path,
            [make_case()],
            ScriptedReviewer(),
            source=source,
            modes=("deep",),
            providers=[StandardOnly()],
        )

    assert source.refs == []


async def test_case_ids_are_logged_only_when_allowed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    case = make_case()

    await run(tmp_path / "private", [case], ScriptedReviewer(), log_ids=False)
    private_records = list(caplog.records)
    caplog.clear()
    await run(tmp_path / "public", [case], ScriptedReviewer(), log_ids=True)
    public_records = list(caplog.records)

    assert all(not hasattr(record, "case_id") for record in private_records)
    assert case.case_id not in "\n".join(r.getMessage() for r in private_records)
    finished = [r for r in public_records if r.getMessage() == "Eval case finished"]
    assert [getattr(r, "case_id", None) for r in finished] == [case.case_id]
    assert [(getattr(r, "mode", None), getattr(r, "status", None)) for r in finished] == [
        ("standard", "scored")
    ]


def test_a_held_back_case_becomes_a_skipped_outcome() -> None:
    case = make_case()

    outcome = skipped_outcome(case, "deep", "not_owner_reviewed")

    assert (outcome.case_id, outcome.mode, outcome.status, outcome.reason) == (
        case.case_id,
        "deep",
        "skipped",
        "not_owner_reviewed",
    )
