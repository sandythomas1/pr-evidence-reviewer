"""Background review jobs: the two state machines, the mutable job record, and the in-memory store.

Framework-free. Time comes from an injected clock, so expiry is testable without waiting. The runner
(`review/job_runner.py`) calls every transition here under its lock (threat T3); this module only
guarantees that a transition outside the tables is refused and that terminal states are final.
"""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Literal, Self, get_args

from pydantic import BaseModel

from pr_evidence_reviewer.domain.claims import ClaimSet
from pr_evidence_reviewer.domain.pull_request import PullRequestRef, PullRequestSnapshot
from pr_evidence_reviewer.domain.verdicts import ReviewMode, VerdictSet
from pr_evidence_reviewer.errors import (
    ReviewerError,
    ReviewInProgressError,
    ReviewJobsFullError,
    ReviewNotFoundError,
)

JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]
StepName = Literal["fetch_pr", "extract_claims", "gather_evidence", "assess_claims"]
StepStatus = Literal["pending", "running", "done", "failed", "skipped"]

JOB_STATUSES: tuple[JobStatus, ...] = get_args(JobStatus)
STEP_NAMES: tuple[StepName, ...] = get_args(StepName)
STEP_STATUSES: tuple[StepStatus, ...] = get_args(StepStatus)

ACTIVE_JOB_STATUSES: frozenset[JobStatus] = frozenset({"queued", "running"})
TERMINAL_JOB_STATUSES: frozenset[JobStatus] = frozenset({"succeeded", "failed", "cancelled"})

# `None` is "no job yet": creating a job is the (None, "queued") transition.
JOB_TRANSITIONS: frozenset[tuple[JobStatus | None, JobStatus]] = frozenset(
    {
        (None, "queued"),
        ("queued", "running"),
        ("queued", "cancelled"),
        ("running", "succeeded"),
        ("running", "failed"),
        ("running", "cancelled"),
    }
)
STEP_TRANSITIONS: frozenset[tuple[StepStatus, StepStatus]] = frozenset(
    {
        ("pending", "running"),
        ("pending", "skipped"),
        ("running", "done"),
        ("running", "failed"),
        ("running", "skipped"),
    }
)

# The text a failed job shows, keyed by `ReviewerError.code` (threat T6). An error's own message,
# args and cause are never copied (some carry provider output, paths or PR text), with one
# exception: a model error marked `fixed_copy`, which an adapter built entirely from its own fixed
# copy tables (`PASSTHROUGH_CODES`).
FAILURE_REASONS: dict[str, str] = {
    "github_auth": "GitHub didn't accept your sign-in. Sign in to GitHub again, then retry.",
    "github_not_found": "That pull request wasn't found, or your GitHub account can't see it.",
    "github_rate_limited": "GitHub is limiting requests right now. Wait a few minutes, then retry.",
    "github_unavailable": "GitHub couldn't be reached. Try again in a moment.",
    "checkout_unavailable": "The repository at this commit couldn't be read. Try again in a moment.",
    "repository_too_large": "This repository is too large to review in full.",
    "llm_unavailable": (
        "The model provider isn't ready. Check that it's signed in, or that its API key is saved, "
        "then try again."
    ),
    "llm_timeout": "The model took too long to answer. Try again.",
    "llm_invalid_output": "The model's answer couldn't be read. Try again.",
    "llm_failed": "The model provider couldn't finish the review. Try again.",
}
PASSTHROUGH_CODES: frozenset[str] = frozenset(
    {"llm_unavailable", "llm_timeout", "llm_invalid_output", "llm_failed"}
)
INTERNAL_FAILURE: tuple[str, str] = (
    "internal_error",
    "Something went wrong in the reviewer. Try again.",
)

DedupeKey = tuple[str, str, int]
Clock = Callable[[], datetime]


class InvalidTransitionError(Exception):
    """A state change outside the tables. A programming error in the runner, never shown to a user."""


def advance_job(current: JobStatus | None, target: JobStatus) -> JobStatus:
    """Return `target` if the job may move there from `current`; otherwise raise."""
    if (current, target) not in JOB_TRANSITIONS:
        raise InvalidTransitionError(f"job {current} -> {target}")
    return target


def advance_step(current: StepStatus, target: StepStatus) -> StepStatus:
    """Return `target` if the step may move there from `current`; otherwise raise."""
    if (current, target) not in STEP_TRANSITIONS:
        raise InvalidTransitionError(f"step {current} -> {target}")
    return target


def job_dedupe_key(ref: PullRequestRef) -> DedupeKey:
    """One key per pull request, whatever the case of its owner and repo (threat T7)."""
    return (ref.owner.casefold(), ref.repo.casefold(), ref.number)


class ReviewStepView(BaseModel, frozen=True):
    name: StepName
    status: StepStatus
    done: int | None = None
    total: int | None = None


class ReviewJobError(BaseModel, frozen=True):
    step: StepName
    code: str
    message: str


JobError = ReviewJobError


class ReviewReport(BaseModel, frozen=True):
    """The final result of a successful job: what `/api/claims` and `/api/verdicts` return, together."""

    snapshot: PullRequestSnapshot
    claims: ClaimSet
    verdicts: VerdictSet


class ReviewJobView(BaseModel, frozen=True):
    id: str
    status: JobStatus
    mode: ReviewMode
    provider: str
    pr: PullRequestRef
    head_sha: str | None
    steps: list[ReviewStepView]
    cancel_requested: bool
    error: ReviewJobError | None
    report: ReviewReport | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    expires_at: datetime | None


def failure_for(step: StepName, error: BaseException) -> JobError:
    """The fixed reason shown for `error`. Unknown codes and non-reviewer errors read as internal.

    A model error marked `fixed_copy` keeps its own message (for example "Anthropic didn't accept
    the saved API key…"), which says more than the generic reason and holds nothing from a reply.
    """
    code = error.code if isinstance(error, ReviewerError) else None
    if isinstance(error, ReviewerError) and code in FAILURE_REASONS:
        passthrough = error.fixed_copy and code in PASSTHROUGH_CODES
        message = error.message if passthrough else FAILURE_REASONS[code]
        return JobError(step=step, code=code, message=message)
    internal_code, internal_message = INTERNAL_FAILURE
    return JobError(step=step, code=internal_code, message=internal_message)


@dataclass(slots=True)
class JobStep:
    name: StepName
    status: StepStatus = "pending"
    done: int | None = None
    total: int | None = None

    def move(self, target: StepStatus) -> None:
        self.status = advance_step(self.status, target)


def _new_steps() -> list[JobStep]:
    return [JobStep(name=name) for name in STEP_NAMES]


@dataclass(slots=True)
class Job:
    """One review job. Mutable, owned by the runner, read by clients only through `to_view`.

    It never holds an API key or token: providers read keys at call time (threat T8).
    """

    id: str
    pr: PullRequestRef
    mode: ReviewMode
    provider: str
    created_at: datetime
    status: JobStatus = "queued"
    steps: list[JobStep] = field(default_factory=_new_steps)
    head_sha: str | None = None
    cancel_requested: bool = False
    error: JobError | None = None
    report: ReviewReport | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    # A strong reference so the event loop can't drop a running job (threat T5).
    task: asyncio.Task[None] | None = field(default=None, repr=False, compare=False)

    @classmethod
    def create(
        cls, *, job_id: str, pr: PullRequestRef, mode: ReviewMode, provider: str, now: datetime
    ) -> Self:
        return cls(
            id=job_id,
            pr=pr,
            mode=mode,
            provider=provider,
            created_at=now,
            status=advance_job(None, "queued"),
        )

    @property
    def is_finished(self) -> bool:
        return self.status in TERMINAL_JOB_STATUSES

    def step(self, name: StepName) -> JobStep:
        return next(step for step in self.steps if step.name == name)

    def start(self, now: datetime) -> None:
        self.status = advance_job(self.status, "running")
        self.started_at = now

    def start_step(self, name: StepName, *, total: int | None = None) -> None:
        step = self.step(name)
        step.move("running")
        if total is not None:
            step.done, step.total = 0, total

    def finish_step(self, name: StepName, *, done: int | None = None) -> None:
        step = self.step(name)
        step.move("done")
        if done is not None:
            step.done = done
        elif step.total is not None:
            step.done = step.total

    def skip_step(self, name: StepName) -> None:
        self.step(name).move("skipped")

    def succeed(self, report: ReviewReport, now: datetime) -> None:
        """Finish: any step still running is done, any never reached is skipped."""
        self._finish("succeeded", now)
        for step in self.steps:
            if step.status == "running":
                self.finish_step(step.name)
            elif step.status == "pending":
                step.move("skipped")
        self.report = report

    def fail(self, error: JobError, now: datetime) -> None:
        """The step named in `error` fails; every later step that hadn't finished is skipped."""
        self._finish("failed", now)
        failing = self.step(error.step)
        if failing.status == "pending":
            failing.move("running")
        for step in self.steps:
            if step.status == "running":
                step.move("failed" if step is failing else "skipped")
            elif step.status == "pending":
                step.move("skipped")
        self.error = error

    def cancel(self, now: datetime) -> None:
        """A cancelled step didn't fail: the running step and every later one are skipped."""
        self._finish("cancelled", now)
        for step in self.steps:
            if step.status in ("pending", "running"):
                step.move("skipped")

    def _finish(self, target: JobStatus, now: datetime) -> None:
        self.status = advance_job(self.status, target)
        self.finished_at = now

    def to_view(self, ttl: timedelta) -> ReviewJobView:
        return ReviewJobView(
            id=self.id,
            status=self.status,
            mode=self.mode,
            provider=self.provider,
            pr=self.pr,
            head_sha=self.head_sha,
            steps=[
                ReviewStepView(name=step.name, status=step.status, done=step.done, total=step.total)
                for step in self.steps
            ],
            cancel_requested=self.cancel_requested,
            error=self.error,
            report=self.report,
            created_at=self.created_at,
            started_at=self.started_at,
            finished_at=self.finished_at,
            expires_at=None if self.finished_at is None else self.finished_at + ttl,
        )


class JobStore:
    """Jobs in memory, bounded (threat T4) and deduplicated per pull request (threat T7).

    Every read and write first sweeps finished jobs past their TTL. Active jobs never expire and are
    never evicted. Not thread-safe: the runner calls it from one event loop, under its lock.
    """

    def __init__(self, *, clock: Clock, max_stored: int, ttl: timedelta) -> None:
        if max_stored < 1:
            raise ValueError("max_stored must be at least 1")
        if ttl <= timedelta(0):
            raise ValueError("ttl must be positive")
        self._clock = clock
        self._max_stored = max_stored
        self.ttl = ttl
        self._jobs: dict[str, Job] = {}
        self._active_by_key: dict[DedupeKey, str] = {}

    @property
    def active_by_key(self) -> Mapping[DedupeKey, str]:
        return MappingProxyType(self._active_by_key)

    def __len__(self) -> int:
        return len(self._jobs)

    def __contains__(self, job_id: object) -> bool:
        return job_id in self._jobs

    def add(self, job: Job) -> Job:
        """Store a new job. Refuses a second active job for the same PR, and a full store."""
        self.sweep()
        key = job_dedupe_key(job.pr)
        holder = self._active_holder(key)
        if holder is not None:
            raise ReviewInProgressError(holder)
        if len(self._jobs) >= self._max_stored and not self._evict_oldest_finished():
            raise ReviewJobsFullError()
        self._jobs[job.id] = job
        self._active_by_key[key] = job.id
        return job

    def get(self, job_id: str) -> Job:
        self.sweep()
        job = self._jobs.get(job_id)
        if job is None:
            raise ReviewNotFoundError()
        return job

    def release(self, job: Job) -> None:
        """Free a finished job's pull request for a new job. An active job keeps it reserved."""
        key = job_dedupe_key(job.pr)
        if job.is_finished and self._active_by_key.get(key) == job.id:
            del self._active_by_key[key]

    def active_jobs(self) -> list[Job]:
        return [job for job in self._jobs.values() if not job.is_finished]

    def sweep(self) -> list[Job]:
        """Drop finished jobs whose TTL has passed. Returns them, so their tasks can be let go."""
        now = self._clock()
        expired = [
            job
            for job in self._jobs.values()
            if job.finished_at is not None and job.finished_at + self.ttl <= now
        ]
        for job in expired:
            self._remove(job)
        return expired

    def _active_holder(self, key: DedupeKey) -> str | None:
        holder_id = self._active_by_key.get(key)
        if holder_id is None:
            return None
        holder = self._jobs.get(holder_id)
        if holder is None or holder.is_finished:
            del self._active_by_key[key]
            return None
        return holder_id

    def _evict_oldest_finished(self) -> bool:
        finished = [job for job in self._jobs.values() if job.finished_at is not None]
        if not finished:
            return False
        self._remove(min(finished, key=lambda job: job.finished_at or job.created_at))
        return True

    def _remove(self, job: Job) -> None:
        del self._jobs[job.id]
        self.release(job)
