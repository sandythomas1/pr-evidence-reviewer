"""The job runner: progress, cancellation, races, bounds, failures and log context, on fakes only."""

import asyncio
import itertools
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from pr_evidence_reviewer.domain.pull_request import PullRequestRef
from pr_evidence_reviewer.errors import (
    GitHubNotFoundError,
    ProviderTimeoutError,
    ReviewInProgressError,
    ReviewNotFoundError,
)
from pr_evidence_reviewer.observability.context import current_review_id, review_context
from pr_evidence_reviewer.review.job_runner import JobManager
from pr_evidence_reviewer.review.jobs import FAILURE_REASONS, INTERNAL_FAILURE, ReviewJobView
from pr_evidence_reviewer.review.verdicts import NO_CLAIMS_NOTE
from tests.review.builders import HEAD_SHA
from tests.review.job_fakes import Concurrency, FakePipeline

pytestmark = pytest.mark.anyio

START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
TTL = timedelta(hours=1)


def ref(number: int = 7, owner: str = "acme", repo: str = "shop") -> PullRequestRef:
    return PullRequestRef(owner=owner, repo=repo, number=number)


def make_manager(*, max_running: int = 2, cancel_wait: float = 5.0) -> JobManager:
    ids = itertools.count(1)
    return JobManager(
        clock=lambda: START,
        new_id=lambda: f"job-{next(ids):08d}",
        max_running=max_running,
        max_stored=50,
        ttl=TTL,
        cancel_wait=cancel_wait,
    )


async def start(manager: JobManager, pipeline: FakePipeline, number: int = 7) -> ReviewJobView:
    return await manager.start(ref(number), "standard", "claude-cli", pipeline)


async def eventually(check: Callable[[], bool], timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.001)


async def finished(manager: JobManager, job_id: str) -> ReviewJobView:
    views: list[ReviewJobView] = []

    async def poll() -> bool:
        views.append(await manager.get(job_id))
        return views[-1].finished_at is not None

    async with asyncio.timeout(5):
        while not await poll():
            await asyncio.sleep(0.001)
    return views[-1]


def statuses(view: ReviewJobView) -> list[str]:
    return [step.status for step in view.steps]


# --- Progress (AC1) ------------------------------------------------------------------------------


async def test_a_job_reports_each_step_as_it_runs_then_the_report() -> None:
    manager = make_manager()
    pipeline = FakePipeline(gated=("fetch", "extract", "review"))

    view = await start(manager, pipeline)
    assert view.status == "queued"
    await pipeline.entered["fetch"].wait()
    view = await manager.get(view.id)
    assert view.status == "running"
    assert statuses(view) == ["running", "pending", "pending", "pending"]

    pipeline.open("fetch")
    await pipeline.entered["extract"].wait()
    view = await manager.get(view.id)
    assert view.head_sha == HEAD_SHA
    assert statuses(view) == ["done", "running", "pending", "pending"]

    pipeline.open("extract")
    await pipeline.entered["review"].wait()
    view = await manager.get(view.id)
    assert statuses(view) == ["done", "done", "done", "running"]
    assert (view.steps[3].done, view.steps[3].total) == (0, 2)

    pipeline.open("review")
    view = await finished(manager, view.id)
    assert view.status == "succeeded"
    assert statuses(view) == ["done"] * 4
    assert (view.steps[3].done, view.steps[3].total) == (2, 2)
    assert view.report is not None
    assert view.report.claims.claims == pipeline.claims
    assert view.report.verdicts == pipeline.verdicts
    assert view.report.snapshot == pipeline.snapshot
    assert pipeline.calls == ["fetch", "extract", "review"]


async def test_a_job_with_no_claims_skips_the_review_and_succeeds() -> None:
    manager = make_manager()
    pipeline = FakePipeline(claim_count=0)

    view = await finished(manager, (await start(manager, pipeline)).id)

    assert view.status == "succeeded"
    assert statuses(view) == ["done", "done", "skipped", "skipped"]
    assert pipeline.calls == ["fetch", "extract"]
    assert view.report is not None
    assert view.report.verdicts.verdicts == []
    assert view.report.verdicts.notes == [NO_CLAIMS_NOTE]
    assert view.report.verdicts.head_sha == HEAD_SHA


async def test_a_review_that_never_signals_evidence_still_finishes_every_step() -> None:
    manager = make_manager()
    pipeline = FakePipeline(call_hook=False)

    view = await finished(manager, (await start(manager, pipeline)).id)

    assert view.status == "succeeded"
    assert statuses(view) == ["done"] * 4
    assert (view.steps[3].done, view.steps[3].total) == (2, 2)


# --- Cancellation (AC2, T2) ----------------------------------------------------------------------


async def test_cancelling_a_running_job_cancels_its_pipeline_once() -> None:
    manager = make_manager()
    pipeline = FakePipeline(gated=("extract",))
    job = await start(manager, pipeline)
    await pipeline.entered["extract"].wait()

    view = await manager.cancel(job.id)

    assert view.status == "cancelled"
    assert view.cancel_requested
    assert statuses(view) == ["done", "skipped", "skipped", "skipped"]
    assert view.error is None
    assert pipeline.cancellations == 1


async def test_cancelling_a_queued_job_never_runs_it() -> None:
    manager = make_manager(max_running=1)
    blocker = FakePipeline(gated=("fetch",))
    waiting = FakePipeline()
    first = await start(manager, blocker, number=1)
    second = await start(manager, waiting, number=2)
    await blocker.entered["fetch"].wait()
    assert (await manager.get(second.id)).status == "queued"

    view = await manager.cancel(second.id)

    assert view.status == "cancelled"
    assert view.started_at is None
    assert waiting.calls == []
    assert (await manager.get(first.id)).status == "running"
    blocker.open("fetch")
    assert (await finished(manager, first.id)).status == "succeeded"


async def test_two_cancels_at_once_reach_the_pipeline_once() -> None:
    manager = make_manager()
    pipeline = FakePipeline(gated=("fetch",), teardown_seconds=0.05)
    job = await start(manager, pipeline)
    await pipeline.entered["fetch"].wait()

    first, second = await asyncio.gather(manager.cancel(job.id), manager.cancel(job.id))

    assert first == second
    assert first.status == "cancelled"
    assert pipeline.cancellations == 1
    assert pipeline.interrupted_teardowns == 0


async def test_a_slow_teardown_reports_running_until_it_ends_and_is_never_cancelled_again() -> None:
    manager = make_manager(cancel_wait=0.01)
    pipeline = FakePipeline(gated=("fetch",), teardown_seconds=0.3)
    job = await start(manager, pipeline)
    await pipeline.entered["fetch"].wait()

    first = await manager.cancel(job.id)
    second = await manager.cancel(job.id)

    assert first.status == second.status == "running"
    assert first.cancel_requested
    assert second.cancel_requested
    final = await finished(manager, job.id)
    assert final.status == "cancelled"
    assert pipeline.cancellations == 1
    assert pipeline.interrupted_teardowns == 0


async def test_cancelling_a_finished_job_returns_its_final_state() -> None:
    manager = make_manager()
    pipeline = FakePipeline()
    done = await finished(manager, (await start(manager, pipeline)).id)

    view = await manager.cancel(done.id)

    assert view == done
    assert not view.cancel_requested


async def test_an_unknown_job_is_not_found() -> None:
    manager = make_manager()

    with pytest.raises(ReviewNotFoundError):
        await manager.get("job-unknown")
    with pytest.raises(ReviewNotFoundError):
        await manager.cancel("job-unknown")


# --- Finish and cancel racing (T3) -----------------------------------------------------------------


async def test_a_cancel_after_the_finish_wins_the_lock_leaves_the_job_succeeded() -> None:
    manager = make_manager()
    pipeline = FakePipeline(gated=("review",))
    job = await start(manager, pipeline)
    await pipeline.entered["review"].wait()

    async with manager._lock:  # The runner and the cancel both queue for the lock: runner first.
        pipeline.open("review")
        await asyncio.sleep(0.01)
        cancel = asyncio.create_task(manager.cancel(job.id))
        await asyncio.sleep(0.01)

    view = await cancel
    assert view.status == "succeeded"
    assert pipeline.cancellations == 0
    assert (await manager.cancel(job.id)) == view


async def test_a_cancel_that_wins_the_lock_before_the_finish_leaves_the_job_cancelled() -> None:
    manager = make_manager()
    pipeline = FakePipeline(gated=("review",))
    job = await start(manager, pipeline)
    await pipeline.entered["review"].wait()

    async with manager._lock:  # The cancel queues first, then the runner reaches its finish.
        cancel = asyncio.create_task(manager.cancel(job.id))
        await asyncio.sleep(0.01)
        pipeline.open("review")
        await asyncio.sleep(0.01)

    view = await cancel
    assert view.status == "cancelled"
    assert view.report is None
    assert statuses(view) == ["done", "done", "done", "skipped"]
    assert (await manager.cancel(job.id)) == view


async def test_a_cancel_in_the_same_turn_as_the_finish_gives_one_terminal_state() -> None:
    manager = make_manager()
    pipeline = FakePipeline(gated=("review",))
    job = await start(manager, pipeline)
    await pipeline.entered["review"].wait()

    pipeline.open("review")
    view = await manager.cancel(job.id)

    assert view.status in {"succeeded", "cancelled"}
    assert (await manager.get(job.id)) == view
    assert (await manager.cancel(job.id)) == view


# --- Bounds (T4) -----------------------------------------------------------------------------------


async def test_no_more_jobs_run_at_once_than_the_cap() -> None:
    manager = make_manager(max_running=2)
    concurrency = Concurrency()
    pipelines = [FakePipeline(gated=("fetch",), concurrency=concurrency) for _ in range(5)]
    jobs = [await start(manager, pipeline, number=n) for n, pipeline in enumerate(pipelines)]
    await eventually(lambda: concurrency.now == 2)
    await asyncio.sleep(0.01)

    assert concurrency.peak == 2
    assert [(await manager.get(job.id)).status for job in jobs].count("queued") == 3

    for pipeline in pipelines:
        pipeline.open("fetch")
    results = [await finished(manager, job.id) for job in jobs]

    assert {view.status for view in results} == {"succeeded"}
    assert concurrency.peak == 2


# --- Failures (AC3, T5, T6) ------------------------------------------------------------------------


async def test_a_failing_step_fails_its_job_while_another_job_succeeds() -> None:
    manager = make_manager()
    broken = FakePipeline(gated=("fetch",), raises={"fetch": GitHubNotFoundError("gone")})
    healthy = FakePipeline(gated=("fetch",))
    bad = await start(manager, broken, number=1)
    good = await start(manager, healthy, number=2)
    await broken.entered["fetch"].wait()
    await healthy.entered["fetch"].wait()

    broken.open("fetch")
    failed = await finished(manager, bad.id)
    healthy.open("fetch")
    succeeded = await finished(manager, good.id)

    assert failed.status == "failed"
    assert statuses(failed) == ["failed", "skipped", "skipped", "skipped"]
    assert failed.error is not None
    assert (failed.error.step, failed.error.code) == ("fetch_pr", "github_not_found")
    assert failed.error.message == FAILURE_REASONS["github_not_found"]
    assert failed.report is None
    assert succeeded.status == "succeeded"


async def test_a_failure_after_the_evidence_is_ready_fails_the_assessment_step() -> None:
    manager = make_manager()
    pipeline = FakePipeline(raises={"review": ProviderTimeoutError("slow")})

    view = await finished(manager, (await start(manager, pipeline)).id)

    assert statuses(view) == ["done", "done", "done", "failed"]
    assert view.error is not None
    assert (view.error.step, view.error.code) == ("assess_claims", "llm_timeout")


async def test_a_failure_before_the_evidence_is_ready_fails_the_evidence_step() -> None:
    manager = make_manager()
    pipeline = FakePipeline(call_hook=False, raises={"review": ProviderTimeoutError("slow")})

    view = await finished(manager, (await start(manager, pipeline)).id)

    assert statuses(view) == ["done", "done", "failed", "skipped"]
    assert view.error is not None
    assert view.error.step == "gather_evidence"


async def test_an_error_text_never_reaches_the_job_or_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = "C:/Users/someone/private-repo/src/secret_module.py"
    pr_text = "Fixes the payroll export for ACME-internal"
    api_key = "sk-" + "ant-" + "x" * 20
    error = RuntimeError(f"{path} {pr_text} {api_key}")
    error.__cause__ = ValueError(api_key)
    manager = make_manager()
    pipeline = FakePipeline(raises={"extract": error})

    with caplog.at_level(logging.DEBUG):
        view = await finished(manager, (await start(manager, pipeline)).id)

    body = view.model_dump_json()
    logged = caplog.text + "".join(str(vars(record)) for record in caplog.records)
    for leak in (path, pr_text, api_key, "sk-"):
        assert leak not in body
        assert leak not in logged
    assert view.error is not None
    assert (view.error.code, view.error.message) == INTERNAL_FAILURE
    failures = [record for record in caplog.records if record.getMessage() == "Review job failed"]
    assert len(failures) == 1
    assert vars(failures[0])["error"] == "RuntimeError"
    assert vars(failures[0])["reason"] == "internal_error"
    assert vars(failures[0])["step"] == "extract_claims"
    assert all(record.exc_info is None for record in caplog.records)


# --- Dedupe (T7) -----------------------------------------------------------------------------------


async def test_two_starts_at_once_for_one_pr_make_one_job() -> None:
    manager = make_manager()
    first, second = FakePipeline(gated=("fetch",)), FakePipeline(gated=("fetch",))

    results = await asyncio.gather(
        manager.start(ref(owner="Acme", repo="Shop"), "standard", "claude-cli", first),
        manager.start(ref(owner="acme", repo="SHOP"), "deep", "claude-cli", second),
        return_exceptions=True,
    )

    views = [result for result in results if isinstance(result, ReviewJobView)]
    refusals = [result for result in results if isinstance(result, ReviewInProgressError)]
    assert len(views) == 1
    assert len(refusals) == 1
    assert refusals[0].job_id == views[0].id
    await manager.shutdown()


async def test_a_new_job_for_the_pr_can_start_once_the_last_one_finished() -> None:
    manager = make_manager()
    first = await finished(manager, (await start(manager, FakePipeline())).id)

    second = await start(manager, FakePipeline())

    assert second.id != first.id
    assert (await finished(manager, second.id)).status == "succeeded"


# --- Log context (T8, FR7) -------------------------------------------------------------------------


class ReviewIdRecorder(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.seen: list[tuple[str, str | None]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.seen.append((record.getMessage(), current_review_id()))


async def test_a_job_logs_under_its_own_id_not_the_callers() -> None:
    recorder = ReviewIdRecorder()
    runner_logger = logging.getLogger("pr_evidence_reviewer.review.job_runner")
    runner_logger.addHandler(recorder)
    previous_level = runner_logger.level
    runner_logger.setLevel(logging.DEBUG)
    try:
        manager = make_manager()
        pipeline = FakePipeline()
        with review_context("client-chosen-id-1234"):
            job = await start(manager, pipeline)
        await finished(manager, job.id)
    finally:
        runner_logger.removeHandler(recorder)
        runner_logger.setLevel(previous_level)

    assert pipeline.review_ids == [job.id] * 3
    assert recorder.seen
    assert {review_id for _, review_id in recorder.seen} == {job.id}


# --- Shutdown (T5) ---------------------------------------------------------------------------------


async def test_shutdown_cancels_every_job_and_leaves_no_task_behind() -> None:
    manager = make_manager(max_running=2)
    pipelines = [FakePipeline(gated=("fetch",)) for _ in range(3)]
    jobs = [await start(manager, pipeline, number=n) for n, pipeline in enumerate(pipelines)]
    await pipelines[0].entered["fetch"].wait()
    await pipelines[1].entered["fetch"].wait()

    await manager.shutdown()

    views = [await manager.get(job.id) for job in jobs]
    assert {view.status for view in views} == {"cancelled"}
    assert [pipeline.cancellations for pipeline in pipelines] == [1, 1, 0]
    assert manager.pending_tasks() == 0
