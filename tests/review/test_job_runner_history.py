"""The job runner's on_success hook (#27): it gets each succeeded job once, and never a failed or
cancelled one; a failing hook never fails the job, and its log line carries no PR text."""

import asyncio
import itertools
import logging

import pytest

from pr_evidence_reviewer.errors import GitHubNotFoundError
from pr_evidence_reviewer.observability.context import current_review_id
from pr_evidence_reviewer.review.job_runner import JobManager
from pr_evidence_reviewer.review.jobs import ReviewJobView
from tests.review.job_fakes import FakePipeline
from tests.review.test_job_runner import START, TTL, finished, start

pytestmark = pytest.mark.anyio


class Recorder:
    def __init__(self, error: Exception | None = None) -> None:
        self.views: list[ReviewJobView] = []
        self.review_ids: list[str | None] = []
        self.error = error
        self.called = asyncio.Event()

    async def __call__(self, view: ReviewJobView) -> None:
        self.views.append(view)
        self.review_ids.append(current_review_id())
        self.called.set()
        if self.error is not None:
            raise self.error


def make_manager(hook: Recorder) -> JobManager:
    ids = itertools.count(1)
    return JobManager(
        clock=lambda: START,
        new_id=lambda: f"job-{next(ids):08d}",
        max_running=2,
        max_stored=50,
        ttl=TTL,
        cancel_wait=5.0,
        on_success=hook,
    )


async def settled(manager: JobManager) -> None:
    """Let every job task end, hook included."""
    async with asyncio.timeout(5):
        while manager.pending_tasks():
            await asyncio.sleep(0.001)


async def test_the_hook_gets_a_succeeded_job_once_with_its_report() -> None:
    hook = Recorder()
    manager = make_manager(hook)
    pipeline = FakePipeline()

    job = await start(manager, pipeline)
    await settled(manager)

    [saved] = hook.views
    assert saved.id == job.id
    assert saved.status == "succeeded"
    assert saved.report is not None
    assert saved.report.snapshot == pipeline.snapshot
    assert saved == await manager.get(job.id)
    assert hook.review_ids == [job.id]  # Its log lines carry the job's review id.


async def test_a_failed_job_is_not_handed_on() -> None:
    hook = Recorder()
    manager = make_manager(hook)

    job = await start(manager, FakePipeline(raises={"fetch": GitHubNotFoundError("gone")}))
    await settled(manager)

    assert (await manager.get(job.id)).status == "failed"
    assert hook.views == []


async def test_a_cancelled_job_is_not_handed_on() -> None:
    hook = Recorder()
    manager = make_manager(hook)
    pipeline = FakePipeline(gated=("review",))
    job = await start(manager, pipeline)
    await pipeline.entered["review"].wait()

    view = await manager.cancel(job.id)
    await settled(manager)

    assert view.status == "cancelled"
    assert hook.views == []


async def test_a_cancel_that_wins_the_settle_is_not_handed_on() -> None:
    hook = Recorder()
    manager = make_manager(hook)
    pipeline = FakePipeline(gated=("review",))
    job = await start(manager, pipeline)
    await pipeline.entered["review"].wait()

    async with manager._lock:  # The cancel queues first, then the runner reaches its finish.
        cancel = asyncio.create_task(manager.cancel(job.id))
        await asyncio.sleep(0.01)
        pipeline.open("review")
        await asyncio.sleep(0.01)

    view = await cancel
    await settled(manager)

    assert view.status == "cancelled"
    assert hook.views == []


async def test_a_finish_that_wins_the_settle_is_handed_on_once() -> None:
    hook = Recorder()
    manager = make_manager(hook)
    pipeline = FakePipeline(gated=("review",))
    job = await start(manager, pipeline)
    await pipeline.entered["review"].wait()

    async with manager._lock:  # The runner and the cancel both queue for the lock: runner first.
        pipeline.open("review")
        await asyncio.sleep(0.01)
        cancel = asyncio.create_task(manager.cancel(job.id))
        await asyncio.sleep(0.01)

    view = await cancel
    await settled(manager)

    assert view.status == "succeeded"
    assert [saved.id for saved in hook.views] == [job.id]


async def test_a_failing_hook_leaves_the_job_succeeded_and_logs_only_the_error_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pr_text = "Fixes the payroll export for ACME-internal"
    hook = Recorder(error=RuntimeError(pr_text))
    manager = make_manager(hook)
    pipeline = FakePipeline()
    pipeline.snapshot = pipeline.snapshot.model_copy(update={"title": pr_text, "body": pr_text})

    with caplog.at_level(logging.DEBUG):
        job = await start(manager, pipeline)
        await settled(manager)

    view = await finished(manager, job.id)
    assert view.status == "succeeded"
    assert view.report is not None
    assert len(hook.views) == 1
    warnings = [r for r in caplog.records if r.getMessage() == "Review not saved to history"]
    assert len(warnings) == 1
    assert vars(warnings[0])["error"] == "RuntimeError"
    logged = caplog.text + "".join(str(vars(record)) for record in caplog.records)
    assert pr_text not in logged
    assert all(record.exc_info is None for record in caplog.records)


async def test_without_a_hook_a_job_still_succeeds() -> None:
    ids = itertools.count(1)
    manager = JobManager(
        clock=lambda: START,
        new_id=lambda: f"job-{next(ids):08d}",
        max_running=2,
        max_stored=50,
        ttl=TTL,
        cancel_wait=5.0,
    )

    job = await start(manager, FakePipeline())

    assert (await finished(manager, job.id)).status == "succeeded"
