"""The review job domain: both state machines, the job record, the store's dedupe, bounds and expiry."""

import dataclasses
import itertools
from datetime import UTC, datetime, timedelta

import pytest

from pr_evidence_reviewer.domain.claims import ClaimSet
from pr_evidence_reviewer.domain.pull_request import PullRequestRef, parse_pull_request_url
from pr_evidence_reviewer.domain.verdicts import VerdictSet
from pr_evidence_reviewer.errors import (
    GitHubNotFoundError,
    ProviderFailedError,
    ProviderInvalidOutputError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ReviewerError,
    ReviewInProgressError,
    ReviewJobsFullError,
    ReviewNotFoundError,
    UnknownProviderError,
)
from pr_evidence_reviewer.review.jobs import (
    ACTIVE_JOB_STATUSES,
    FAILURE_REASONS,
    INTERNAL_FAILURE,
    JOB_STATUSES,
    JOB_TRANSITIONS,
    STEP_NAMES,
    STEP_STATUSES,
    STEP_TRANSITIONS,
    TERMINAL_JOB_STATUSES,
    InvalidTransitionError,
    Job,
    JobError,
    JobStatus,
    JobStore,
    ReviewJobView,
    ReviewReport,
    StepStatus,
    advance_job,
    advance_step,
    failure_for,
    job_dedupe_key,
)
from tests.review.builders import HEAD_SHA, snapshot

START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
TTL = timedelta(hours=1)
REF = PullRequestRef(owner="acme", repo="shop", number=7)


class FakeClock:
    def __init__(self, now: datetime = START) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


def new_job(job_id: str = "job-1", ref: PullRequestRef = REF, now: datetime = START) -> Job:
    return Job.create(job_id=job_id, pr=ref, mode="standard", provider="claude-cli", now=now)


def ref_for(number: int) -> PullRequestRef:
    return PullRequestRef(owner="acme", repo="shop", number=number)


def finished(job: Job, now: datetime) -> Job:
    job.start(now)
    job.cancel(now)
    return job


def report() -> ReviewReport:
    return ReviewReport(
        snapshot=snapshot(),
        claims=ClaimSet(claims=[]),
        verdicts=VerdictSet(head_sha=HEAD_SHA, verdicts=[]),
    )


# --- State machines (AC4, T3) -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("current", "target"), list(itertools.product((None, *JOB_STATUSES), JOB_STATUSES))
)
def test_a_job_transition_is_allowed_exactly_when_it_is_in_the_table(
    current: JobStatus | None, target: JobStatus
) -> None:
    if (current, target) in JOB_TRANSITIONS:
        assert advance_job(current, target) == target
    else:
        with pytest.raises(InvalidTransitionError):
            advance_job(current, target)


def test_the_job_table_is_the_planned_one() -> None:
    assert (
        frozenset(
            {
                (None, "queued"),
                ("queued", "running"),
                ("queued", "cancelled"),
                ("running", "succeeded"),
                ("running", "failed"),
                ("running", "cancelled"),
            }
        )
        == JOB_TRANSITIONS
    )


@pytest.mark.parametrize(
    ("current", "target"), list(itertools.product(STEP_STATUSES, STEP_STATUSES))
)
def test_a_step_transition_is_allowed_exactly_when_it_is_in_the_table(
    current: StepStatus, target: StepStatus
) -> None:
    if (current, target) in STEP_TRANSITIONS:
        assert advance_step(current, target) == target
    else:
        with pytest.raises(InvalidTransitionError):
            advance_step(current, target)


def test_the_step_table_is_the_planned_one() -> None:
    assert (
        frozenset(
            {
                ("pending", "running"),
                ("pending", "skipped"),
                ("running", "done"),
                ("running", "failed"),
                ("running", "skipped"),
            }
        )
        == STEP_TRANSITIONS
    )


@pytest.mark.parametrize("terminal", sorted(TERMINAL_JOB_STATUSES))
def test_a_terminal_job_status_is_final(terminal: JobStatus) -> None:
    for target in JOB_STATUSES:
        with pytest.raises(InvalidTransitionError):
            advance_job(terminal, target)


def test_active_and_terminal_statuses_split_every_status() -> None:
    assert frozenset(JOB_STATUSES) == ACTIVE_JOB_STATUSES | TERMINAL_JOB_STATUSES
    assert not ACTIVE_JOB_STATUSES & TERMINAL_JOB_STATUSES


# --- The job record --------------------------------------------------------------------------------


def test_a_new_job_is_queued_with_every_step_pending_in_order() -> None:
    job = new_job()

    view = job.to_view(TTL)

    assert view.status == "queued"
    assert [step.name for step in view.steps] == list(STEP_NAMES)
    assert {step.status for step in view.steps} == {"pending"}
    assert view.created_at == START
    assert view.started_at is None
    assert view.finished_at is None
    assert view.expires_at is None


def test_a_successful_job_records_progress_counts_and_the_report() -> None:
    job = new_job()
    job.start(START + timedelta(seconds=1))
    job.start_step("fetch_pr")
    job.head_sha = HEAD_SHA
    job.finish_step("fetch_pr")
    job.start_step("extract_claims")
    job.finish_step("extract_claims")
    job.start_step("gather_evidence")
    job.finish_step("gather_evidence")
    job.start_step("assess_claims", total=3)
    assert job.step("assess_claims").done == 0
    job.succeed(report(), START + timedelta(seconds=5))

    view = job.to_view(TTL)

    assert view.status == "succeeded"
    assert {step.status for step in view.steps} == {"done"}
    assess = view.steps[3]
    assert (assess.done, assess.total) == (3, 3)
    assert view.head_sha == HEAD_SHA
    assert view.report == report()
    assert view.started_at == START + timedelta(seconds=1)
    assert view.expires_at == START + timedelta(seconds=5) + TTL


def test_a_job_with_no_claims_skips_the_last_two_steps_and_succeeds() -> None:
    job = new_job()
    job.start(START)
    for name in ("fetch_pr", "extract_claims"):
        job.start_step(name)
        job.finish_step(name)
    job.skip_step("gather_evidence")
    job.skip_step("assess_claims")
    job.succeed(report(), START)

    statuses = [step.status for step in job.to_view(TTL).steps]

    assert statuses == ["done", "done", "skipped", "skipped"]


def test_a_failing_step_fails_the_job_and_skips_the_later_steps() -> None:
    job = new_job()
    job.start(START)
    job.start_step("fetch_pr")
    job.finish_step("fetch_pr")
    job.start_step("extract_claims")
    error = failure_for("extract_claims", ProviderTimeoutError("detail"))

    job.fail(error, START)

    view = job.to_view(TTL)
    assert view.status == "failed"
    assert [step.status for step in view.steps] == ["done", "failed", "skipped", "skipped"]
    assert view.error is not None
    assert view.error.step == "extract_claims"
    assert view.error.code == "llm_timeout"
    assert view.report is None


def test_cancelling_a_running_job_skips_the_running_and_later_steps() -> None:
    job = new_job()
    job.start(START)
    job.start_step("fetch_pr")

    job.cancel(START)

    view = job.to_view(TTL)
    assert view.status == "cancelled"
    assert {step.status for step in view.steps} == {"skipped"}
    assert view.error is None


def test_cancelling_a_queued_job_never_starts_it() -> None:
    job = new_job()

    job.cancel(START)

    view = job.to_view(TTL)
    assert view.status == "cancelled"
    assert view.started_at is None
    assert view.finished_at == START


def test_a_finished_job_refuses_any_further_change() -> None:
    job = finished(new_job(), START)

    with pytest.raises(InvalidTransitionError):
        job.cancel(START)
    with pytest.raises(InvalidTransitionError):
        job.succeed(report(), START)
    with pytest.raises(InvalidTransitionError):
        job.fail(JobError(step="fetch_pr", code="x", message="y"), START)
    assert job.status == "cancelled"


def test_a_step_cannot_start_twice() -> None:
    job = new_job()
    job.start(START)
    job.start_step("fetch_pr")

    with pytest.raises(InvalidTransitionError):
        job.start_step("fetch_pr")


def test_the_job_and_its_view_hold_no_key_field() -> None:
    record_fields = {field.name for field in dataclasses.fields(Job)}
    view_fields = set(ReviewJobView.model_fields)

    for name in record_fields | view_fields:
        assert "key" not in name.casefold()
        assert "token" not in name.casefold()


# --- Failure reasons (T6) ----------------------------------------------------------------------


@pytest.mark.parametrize("code", sorted(FAILURE_REASONS))
def test_a_known_reviewer_error_gets_its_fixed_reason(code: str) -> None:
    error = ReviewerError("secret detail at C:/Users/someone/repo")
    error.code = code

    failure = failure_for("fetch_pr", error)

    assert (failure.code, failure.message) == (code, FAILURE_REASONS[code])


def test_the_fixed_reasons_cover_the_planned_codes() -> None:
    assert set(FAILURE_REASONS) == {
        "github_auth",
        "github_not_found",
        "github_rate_limited",
        "github_unavailable",
        "checkout_unavailable",
        "repository_too_large",
        "llm_unavailable",
        "llm_timeout",
        "llm_invalid_output",
        "llm_failed",
    }


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("boom at /home/someone/repo with " + "sk-" + "ant-" + "abc123"),
        UnknownProviderError("unmapped"),
        KeyboardInterrupt(),
    ],
)
def test_an_unexpected_error_gets_the_generic_reason(error: BaseException) -> None:
    failure = failure_for("assess_claims", error)

    assert (failure.code, failure.message) == INTERNAL_FAILURE


def test_a_failure_never_copies_the_error_text() -> None:
    leaky = "PR body text at /tmp/checkout/secret.py " + "sk-" + "proj-" + "ABCDEF0123456789"
    error = GitHubNotFoundError(leaky)
    error.__cause__ = RuntimeError(leaky)

    failure = failure_for("fetch_pr", error)

    assert leaky not in failure.model_dump_json()
    assert "sk-" not in failure.message


# --- Dedupe (T7) ---------------------------------------------------------------------------------


def test_owner_and_repo_case_and_host_variants_share_one_key() -> None:
    variants = [
        "https://github.com/acme/shop/pull/7",
        "https://github.com/ACME/Shop/pull/7",
        "https://www.github.com/Acme/SHOP/pull/7/files",
    ]

    keys = {job_dedupe_key(parse_pull_request_url(url)) for url in variants}

    assert keys == {("acme", "shop", 7)}


def test_a_second_active_job_for_the_same_pr_is_refused_with_the_first_id() -> None:
    store = JobStore(clock=FakeClock(), max_stored=5, ttl=TTL)
    store.add(new_job("first", PullRequestRef(owner="Acme", repo="Shop", number=7)))

    with pytest.raises(ReviewInProgressError) as refused:
        store.add(new_job("second", PullRequestRef(owner="acme", repo="SHOP", number=7)))

    assert refused.value.job_id == "first"
    assert "second" not in store


def test_a_different_pr_number_is_a_different_job() -> None:
    store = JobStore(clock=FakeClock(), max_stored=5, ttl=TTL)
    store.add(new_job("a", ref_for(7)))

    store.add(new_job("b", ref_for(8)))

    assert "b" in store


def test_a_finished_job_frees_its_pr_for_a_new_job() -> None:
    store = JobStore(clock=FakeClock(), max_stored=5, ttl=TTL)
    first = store.add(new_job("first"))
    finished(first, START)
    store.release(first)

    store.add(new_job("second"))

    assert store.active_by_key == {("acme", "shop", 7): "second"}


def test_a_finished_job_frees_its_pr_even_before_release() -> None:
    store = JobStore(clock=FakeClock(), max_stored=5, ttl=TTL)
    finished(store.add(new_job("first")), START)

    store.add(new_job("second"))

    assert store.get("second").status == "queued"


def test_release_of_an_active_job_keeps_its_pr_reserved() -> None:
    store = JobStore(clock=FakeClock(), max_stored=5, ttl=TTL)
    job = store.add(new_job("first"))

    store.release(job)

    assert store.active_by_key == {("acme", "shop", 7): "first"}


# --- Bounds and expiry (T4) ------------------------------------------------------------------------


def test_one_more_job_than_the_cap_while_all_are_active_is_refused() -> None:
    store = JobStore(clock=FakeClock(), max_stored=3, ttl=TTL)
    for number in range(3):
        store.add(new_job(f"job-{number}", ref_for(number)))

    with pytest.raises(ReviewJobsFullError):
        store.add(new_job("one-too-many", ref_for(99)))

    assert len(store) == 3
    assert "one-too-many" not in store


def test_at_the_cap_the_oldest_finished_job_is_evicted_never_an_active_one() -> None:
    clock = FakeClock()
    store = JobStore(clock=clock, max_stored=3, ttl=TTL)
    active = store.add(new_job("active", ref_for(1)))
    newer = finished(store.add(new_job("newer-finished", ref_for(2))), START + timedelta(minutes=2))
    older = finished(store.add(new_job("older-finished", ref_for(3))), START + timedelta(minutes=1))

    store.add(new_job("incoming", ref_for(4)))

    assert "older-finished" not in store
    assert {"active", "newer-finished", "incoming"} == {
        job_id for job_id in ("active", "newer-finished", "incoming") if job_id in store
    }
    assert active.status == "queued"
    assert newer.status == older.status == "cancelled"


def test_a_finished_job_is_found_until_its_ttl_then_not_found() -> None:
    clock = FakeClock()
    store = JobStore(clock=clock, max_stored=5, ttl=TTL)
    finished(store.add(new_job("done")), START)

    clock.advance(TTL - timedelta(seconds=1))
    assert store.get("done").status == "cancelled"

    clock.advance(timedelta(seconds=1))
    with pytest.raises(ReviewNotFoundError):
        store.get("done")
    assert len(store) == 0


def test_an_active_job_never_expires() -> None:
    clock = FakeClock()
    store = JobStore(clock=clock, max_stored=5, ttl=TTL)
    store.add(new_job("waiting"))

    clock.advance(TTL * 10)

    assert store.get("waiting").status == "queued"


def test_expired_jobs_are_swept_before_the_cap_is_checked() -> None:
    clock = FakeClock()
    store = JobStore(clock=clock, max_stored=1, ttl=TTL)
    finished(store.add(new_job("old", ref_for(1))), START)
    clock.advance(TTL)

    store.add(new_job("new", ref_for(2)))

    assert len(store) == 1
    assert store.get("new").status == "queued"


@pytest.mark.parametrize("job_id", ["", "unknown", "../etc/passwd", "x" * 5000])
def test_an_unknown_id_is_not_found_with_one_message(job_id: str) -> None:
    store = JobStore(clock=FakeClock(), max_stored=5, ttl=TTL)

    with pytest.raises(ReviewNotFoundError) as missing:
        store.get(job_id)

    assert missing.value.message == ReviewNotFoundError().message


def test_active_jobs_lists_only_queued_and_running_jobs() -> None:
    store = JobStore(clock=FakeClock(), max_stored=5, ttl=TTL)
    queued = store.add(new_job("queued", ref_for(1)))
    running = store.add(new_job("running", ref_for(2)))
    running.start(START)
    finished(store.add(new_job("finished", ref_for(3))), START)

    assert store.active_jobs() == [queued, running]


@pytest.mark.parametrize(("max_stored", "ttl"), [(0, TTL), (5, timedelta(0))])
def test_the_store_refuses_nonsense_bounds(max_stored: int, ttl: timedelta) -> None:
    with pytest.raises(ValueError, match="must be"):
        JobStore(clock=FakeClock(), max_stored=max_stored, ttl=ttl)


# --- api-key-adapters fix round 1, B1: an adapter's own fixed copy reaches the job -------------

ADAPTER_COPY = (
    "Anthropic didn't accept the saved API key. Save a new key from the Anthropic Console, or "
    "restart the reviewer if you've fixed this one."
)


@pytest.mark.parametrize(
    "error_type",
    [
        ProviderUnavailableError,
        ProviderTimeoutError,
        ProviderInvalidOutputError,
        ProviderFailedError,
    ],
)
def test_a_model_error_built_from_fixed_copy_shows_its_own_message(
    error_type: type[ReviewerError],
) -> None:
    failure = failure_for("extract_claims", error_type(ADAPTER_COPY, fixed_copy=True))

    assert (failure.step, failure.code, failure.message) == (
        "extract_claims",
        error_type.code,
        ADAPTER_COPY,
    )


@pytest.mark.parametrize(
    "error_type",
    [
        ProviderUnavailableError,
        ProviderTimeoutError,
        ProviderInvalidOutputError,
        ProviderFailedError,
    ],
)
def test_a_model_error_not_marked_fixed_copy_gets_the_generic_reason(
    error_type: type[ReviewerError],
) -> None:
    leaky = "Incorrect API key " + "sk-" + "ant-" + "abc123 at C:/Users/someone"

    failure = failure_for("extract_claims", error_type(leaky))

    assert failure.message == FAILURE_REASONS[error_type.code]
    assert "sk-" not in failure.model_dump_json()


def test_only_model_errors_pass_their_message_through() -> None:
    failure = failure_for("fetch_pr", GitHubNotFoundError("PR text here", fixed_copy=True))

    assert failure.message == FAILURE_REASONS["github_not_found"]


def test_a_marked_error_with_an_unknown_code_is_still_internal() -> None:
    error = ReviewerError("Some fixed copy.", fixed_copy=True)

    assert (failure_for("fetch_pr", error).code, failure_for("fetch_pr", error).message) == (
        INTERNAL_FAILURE
    )


def test_the_generic_unavailable_reason_fits_api_keys_too() -> None:
    assert FAILURE_REASONS["llm_unavailable"] == (
        "The model provider isn't ready. Check that it's signed in, or that its API key is saved, "
        "then try again."
    )
