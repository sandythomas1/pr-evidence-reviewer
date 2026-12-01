"""Regression tests from the security audit of the job runner (F1, F3, F6, F7)."""

import asyncio
import inspect
import itertools
import logging
from datetime import UTC, datetime, timedelta

import pytest

from pr_evidence_reviewer.domain.pull_request import PullRequestRef
from pr_evidence_reviewer.errors import GitHubNotFoundError, ReviewJobsFullError
from pr_evidence_reviewer.review import job_runner
from pr_evidence_reviewer.review.job_runner import JobManager
from pr_evidence_reviewer.review.jobs import FAILURE_REASONS, INTERNAL_FAILURE, failure_for
from tests.review.job_fakes import FakePipeline

pytestmark = pytest.mark.anyio

START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
LEAKY_PATH = "C:/Users/someone/private-repo/src/secret_module.py"
LEAKY_PR_TEXT = "Fixes the payroll export for ACME-internal"
KEY_SHAPE = "sk-" + "ant-" + "x" * 20


def ref(number: int = 7) -> PullRequestRef:
    return PullRequestRef(owner="acme", repo="shop", number=number)


def make_manager(
    *, max_running: int = 2, max_stored: int = 50, cancel_wait: float = 5.0
) -> JobManager:
    ids = itertools.count(1)
    return JobManager(
        clock=lambda: START,
        new_id=lambda: f"job-{next(ids):08d}",
        max_running=max_running,
        max_stored=max_stored,
        ttl=timedelta(hours=1),
        cancel_wait=cancel_wait,
    )


# --- F1: a job cancelled before its task first runs still ends --------------------------------------


async def test_a_job_cancelled_before_its_task_runs_ends_cancelled_and_frees_its_pr() -> None:
    manager = make_manager()
    pipeline = FakePipeline()

    started = await manager.start(ref(), "standard", "claude-cli", pipeline)
    view = await manager.cancel(started.id)

    assert view.status == "cancelled"
    assert view.finished_at is not None
    assert pipeline.calls == []
    assert manager.pending_tasks() == 0
    again = await manager.start(ref(), "standard", "claude-cli", FakePipeline())
    assert again.id != started.id


async def test_a_job_whose_finish_fails_is_still_closed_and_frees_its_pr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = make_manager()

    def broken_succeed(*_: object) -> None:
        raise RuntimeError("finish failed")

    monkeypatch.setattr(job_runner, "_succeed", broken_succeed)
    started = await manager.start(ref(), "standard", "claude-cli", FakePipeline())
    async with asyncio.timeout(5):
        while manager.pending_tasks():
            await asyncio.sleep(0.001)

    view = await manager.get(started.id)
    assert view.status == "failed"
    assert view.error is not None
    assert (view.error.code, view.error.message) == INTERNAL_FAILURE
    assert (await manager.start(ref(), "standard", "claude-cli", FakePipeline())).id != started.id


# --- F7: the evidence hook stays synchronous -------------------------------------------------------


def test_the_evidence_hook_is_not_a_coroutine_function() -> None:
    assert not inspect.iscoroutinefunction(job_runner._evidence_ready)


# --- F6: failure text and the manager-level cap ----------------------------------------------------


def test_a_failure_from_a_leaky_error_holds_none_of_its_text() -> None:
    error = GitHubNotFoundError(f"{LEAKY_PATH} {LEAKY_PR_TEXT} {KEY_SHAPE}")
    error.__cause__ = RuntimeError(KEY_SHAPE)

    body = failure_for("fetch_pr", error).model_dump_json()

    for leak in (LEAKY_PATH, LEAKY_PR_TEXT, KEY_SHAPE, "sk-"):
        assert leak not in body


def test_a_failure_reason_is_pinned_text() -> None:
    assert FAILURE_REASONS["llm_timeout"] == "The model took too long to answer. Try again."


async def test_one_job_over_the_cap_while_all_are_active_is_refused() -> None:
    manager = make_manager(max_running=1, max_stored=2)
    for number in (1, 2):
        await manager.start(ref(number), "standard", "claude-cli", FakePipeline(gated=("fetch",)))

    with pytest.raises(ReviewJobsFullError):
        await manager.start(ref(3), "standard", "claude-cli", FakePipeline())

    await manager.shutdown()


# --- F3: shutdown reports, as a count, jobs still stopping ------------------------------------------


async def test_shutdown_logs_how_many_jobs_are_still_stopping(
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = make_manager(cancel_wait=0.01)
    pipeline = FakePipeline(gated=("fetch",), teardown_seconds=0.3)
    await manager.start(ref(), "standard", "claude-cli", pipeline)
    await pipeline.entered["fetch"].wait()

    with caplog.at_level(logging.WARNING):
        await manager.shutdown()

    stopping = [
        r for r in caplog.records if r.getMessage() == "Review jobs still stopping at shutdown"
    ]
    assert len(stopping) == 1
    assert vars(stopping[0])["count"] == 1
    async with asyncio.timeout(5):
        while manager.pending_tasks():
            await asyncio.sleep(0.01)
