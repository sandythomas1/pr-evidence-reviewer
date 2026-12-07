"""Runs review jobs in the background: one asyncio task per job, a cap on running jobs, cancellation.

Framework-free. The clock, id factory and pipeline are injected, so tests need no network, CLI or HTTP.

Safety rules this module keeps (see specs/background-jobs/plan.md):
- Every job transition, and start's dedupe check and insert, runs under `_lock` (threats T3, T7).
- A job's task is cancelled at most once, behind `cancel_requested`; callers then wait with
  `asyncio.wait`, which never cancels it again (threat T2).
- Every task is strongly referenced until it ends, and its body catches `BaseException` (threat T5).
- A failed job shows only a fixed reason; logs carry the error's type name, never its text (threat T6).
- Each task runs in a fresh context under `review_context(job.id)`, so a caller's id never leaks in (T8).
- `on_success` (the review history, #27) gets a succeeded job's view only after the job has settled,
  outside the lock, so a cancelled job is never passed on. Its failure is logged and never fails the job.
"""

import asyncio
import contextvars
import functools
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from pr_evidence_reviewer.domain.claims import ClaimSet
from pr_evidence_reviewer.domain.pull_request import PullRequestRef, PullRequestSnapshot
from pr_evidence_reviewer.domain.verdicts import ReviewMode, VerdictSet
from pr_evidence_reviewer.observability.context import review_context
from pr_evidence_reviewer.review.jobs import (
    INTERNAL_FAILURE,
    STEP_NAMES,
    Job,
    JobError,
    JobStore,
    ReviewJobView,
    ReviewReport,
    StepName,
    failure_for,
)
from pr_evidence_reviewer.review.pipeline import ReviewPipeline
from pr_evidence_reviewer.review.verdicts import NO_CLAIMS_NOTE

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]
SuccessHook = Callable[[ReviewJobView], Awaitable[None]]


class JobManager:
    """Starts, reports on, cancels and shuts down review jobs. Build it inside the running loop.

    Accepted: a deep job holds one of the running slots while it waits for the app's deep-review
    slot, so several waiting deep jobs can keep standard jobs queued until they get their turn.
    """

    def __init__(
        self,
        *,
        clock: Clock,
        new_id: Callable[[], str],
        max_running: int,
        max_stored: int,
        ttl: timedelta,
        cancel_wait: float,
        on_success: SuccessHook | None = None,
    ) -> None:
        if max_running < 1:
            raise ValueError("max_running must be at least 1")
        if cancel_wait < 0:
            raise ValueError("cancel_wait must not be negative")
        self._clock = clock
        self._new_id = new_id
        self._store = JobStore(clock=clock, max_stored=max_stored, ttl=ttl)
        self._ttl = ttl
        self._cancel_wait = cancel_wait
        self._lock = asyncio.Lock()
        self._running_slots = asyncio.Semaphore(max_running)
        self._tasks: set[asyncio.Task[None]] = set()
        self._on_success = on_success

    async def start(
        self, ref: PullRequestRef, mode: ReviewMode, provider_id: str, pipeline: ReviewPipeline
    ) -> ReviewJobView:
        """Queue a job and return at once. Raises if the PR already has an active job, or if full."""
        async with self._lock:
            job = Job.create(
                job_id=self._new_id(), pr=ref, mode=mode, provider=provider_id, now=self._clock()
            )
            self._store.add(job)
            # A fresh context: nothing from the request (such as a client's review id) reaches the job.
            task = asyncio.create_task(
                self._run(job, pipeline), name="review-job", context=contextvars.Context()
            )
            job.task = task
            self._tasks.add(task)
            task.add_done_callback(functools.partial(self._on_task_done, job))
            return job.to_view(self._ttl)

    async def get(self, job_id: str) -> ReviewJobView:
        async with self._lock:
            return self._store.get(job_id).to_view(self._ttl)

    async def cancel(self, job_id: str) -> ReviewJobView:
        """Cancel once, then wait (bounded) for the job to end. A finished job comes back unchanged.

        If teardown outlasts `cancel_wait`, the job is still `running` with `cancel_requested` set.
        """
        async with self._lock:
            job = self._store.get(job_id)
            if job.is_finished or job.task is None:
                return job.to_view(self._ttl)
            task = job.task
            self._request_cancel(job)
        await asyncio.wait({task}, timeout=self._cancel_wait)
        return job.to_view(self._ttl)

    async def shutdown(self) -> None:
        """Cancel every active job once and wait (bounded) for their tasks, so process trees and
        working copies are cleaned up before the app exits."""
        async with self._lock:
            for job in self._store.active_jobs():
                self._request_cancel(job)
            tasks = set(self._tasks)
        if not tasks:
            return
        _, still_running = await asyncio.wait(tasks, timeout=self._cancel_wait)
        if still_running:
            logger.warning(
                "Review jobs still stopping at shutdown", extra={"count": len(still_running)}
            )

    def pending_tasks(self) -> int:
        """How many job tasks haven't ended yet."""
        return len(self._tasks)

    def _request_cancel(self, job: Job) -> None:
        if job.cancel_requested or job.task is None:
            return
        job.cancel_requested = True
        job.task.cancel()

    async def _run(self, job: Job, pipeline: ReviewPipeline) -> None:
        with review_context(job.id):
            try:
                report = await self._execute(job, pipeline)
            except asyncio.CancelledError:
                await self._settle(job, job.cancel)
                logger.info("Review job cancelled")
                raise
            except Exception as error:
                await self._fail(job, error)
                return
            except BaseException as error:
                await self._fail(job, error)
                raise
            await self._settle(job, lambda now: _succeed(job, report, now))
            logger.info("Review job finished", extra={"mode": job.mode})
            await self._hand_on(job)

    async def _hand_on(self, job: Job) -> None:
        """Pass a succeeded job's view to `on_success`. A cancel can win the settle, so the status is
        read under the lock; the hook itself runs outside it."""
        if self._on_success is None:
            return
        async with self._lock:
            if job.status != "succeeded":
                return
            view = job.to_view(self._ttl)
        try:
            await self._on_success(view)
        except Exception as error:
            # Type name only: the error's text could quote the report (T6).
            logger.warning("Review not saved to history", extra={"error": type(error).__name__})

    async def _execute(self, job: Job, pipeline: ReviewPipeline) -> ReviewReport:
        async with self._running_slots:
            async with self._lock:
                job.start(self._clock())
                job.start_step("fetch_pr")
            logger.info("Review job started", extra={"mode": job.mode})

            snapshot = await pipeline.fetch()
            async with self._lock:
                job.head_sha = snapshot.head.sha
                job.finish_step("fetch_pr")
                job.start_step("extract_claims")

            claim_set = await pipeline.extract(snapshot)
            total = len(claim_set.claims)
            async with self._lock:
                job.finish_step("extract_claims")
                if total == 0:
                    job.skip_step("gather_evidence")
                    job.skip_step("assess_claims")
                else:
                    job.start_step("gather_evidence")
            if total == 0:
                return _report(snapshot, claim_set, _no_claims(snapshot))

            verdicts = await pipeline.review(
                snapshot, claim_set.claims, lambda: _evidence_ready(job, total)
            )
            return _report(snapshot, claim_set, verdicts)

    async def _settle(self, job: Job, finish: Callable[[datetime], None]) -> None:
        """Apply the job's terminal transition under the lock and free its pull request.

        A cancel can win the lock while the runner waits for it here; the cancel then wins (T3).
        """
        try:
            async with self._lock:
                self._apply(job, finish)
        except asyncio.CancelledError:
            async with self._lock:
                self._apply(job, job.cancel)
            raise

    def _apply(self, job: Job, finish: Callable[[datetime], None]) -> None:
        if not job.is_finished:
            finish(self._clock())
        self._store.release(job)

    async def _fail(self, job: Job, error: BaseException) -> None:
        failure = failure_for(_failing_step(job), error)
        await self._settle(job, lambda now: job.fail(failure, now))
        _log_failure(failure, error)

    def _on_task_done(self, job: Job, task: asyncio.Task[None]) -> None:
        """Drop the task's reference, and make sure its job ended.

        A task cancelled before its first step never enters `_run`, and a failure inside `_settle`
        skips the transition. Either would leave the job active forever, holding its pull request
        (409) and a store slot. Callbacks run on the loop with nothing else interleaving, so the
        fallback transition here is applied synchronously.
        """
        self._tasks.discard(task)
        if not task.cancelled():
            error = task.exception()
            if error is not None:
                logger.error("Review job ended unexpectedly", extra={"error": type(error).__name__})
        if not job.is_finished:
            self._end_abandoned(job)
        self._store.release(job)

    def _end_abandoned(self, job: Job) -> None:
        now = self._clock()
        try:
            if job.status == "queued" or job.cancel_requested:
                job.cancel(now)
            else:
                code, message = INTERNAL_FAILURE
                job.fail(JobError(step=_failing_step(job), code=code, message=message), now)
        except Exception as error:
            logger.error("Review job couldn't be closed", extra={"error": type(error).__name__})
            return
        logger.warning("Review job closed after its task ended", extra={"status": job.status})


def _succeed(job: Job, report: ReviewReport, now: datetime) -> None:
    """Covers reviews that never signalled their evidence (e.g. deep review's "couldn't run" gap):
    every claim still got a verdict, so assessment is done for all of them."""
    _evidence_ready(job, len(report.claims.claims))
    job.succeed(report, now)


def _evidence_ready(job: Job, total: int) -> None:
    """Called by the review once its evidence is built, and again on success. Idempotent.

    The one exception to "every transition under `_lock`": the hook is a plain callback, so it
    can't await the lock. It must stay synchronous: it runs on the loop without yielding, so no
    other coroutine (a cancel included) sees a half update, and it ignores a finished job."""
    if job.is_finished:
        return
    if job.step("gather_evidence").status == "running":
        job.finish_step("gather_evidence")
    if job.step("assess_claims").status == "pending":
        job.start_step("assess_claims", total=total)


def _failing_step(job: Job) -> StepName:
    """The step that was running, else the next one that hadn't started."""
    for wanted in ("running", "pending"):
        for step in job.steps:
            if step.status == wanted:
                return step.name
    return STEP_NAMES[-1]


def _log_failure(failure: JobError, error: BaseException) -> None:
    # Type name only: an error's text can hold paths, provider output or PR text (T6).
    logger.warning(
        "Review job failed",
        extra={"step": failure.step, "reason": failure.code, "error": type(error).__name__},
    )


def _no_claims(snapshot: PullRequestSnapshot) -> VerdictSet:
    return VerdictSet(head_sha=snapshot.head.sha, verdicts=[], notes=[NO_CLAIMS_NOTE])


def _report(snapshot: PullRequestSnapshot, claims: ClaimSet, verdicts: VerdictSet) -> ReviewReport:
    return ReviewReport(snapshot=snapshot, claims=claims, verdicts=verdicts)
