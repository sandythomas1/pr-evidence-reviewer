"""AC4 with an independent oracle: the allowed transitions are written out here, not read from jobs.py.

Every (from, to) pair over all statuses is driven through `advance_job` / `advance_step`; a pair in the
literal table must be accepted and every other pair must raise `InvalidTransitionError`.
"""

import itertools

import pytest

from pr_evidence_reviewer.review.jobs import InvalidTransitionError, advance_job, advance_step

ALL_JOB_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")
ALL_STEP_STATUSES = ("pending", "running", "done", "failed", "skipped")

ALLOWED_JOB = {
    (None, "queued"),
    ("queued", "running"),
    ("queued", "cancelled"),
    ("running", "succeeded"),
    ("running", "failed"),
    ("running", "cancelled"),
}
ALLOWED_STEP = {
    ("pending", "running"),
    ("pending", "skipped"),
    ("running", "done"),
    ("running", "failed"),
    ("running", "skipped"),
}

JOB_PAIRS = list(itertools.product((None, *ALL_JOB_STATUSES), ALL_JOB_STATUSES))
STEP_PAIRS = list(itertools.product(ALL_STEP_STATUSES, ALL_STEP_STATUSES))


def test_the_matrices_are_complete() -> None:
    assert len(JOB_PAIRS) == 6 * 5
    assert len(STEP_PAIRS) == 5 * 5
    assert set(JOB_PAIRS) >= ALLOWED_JOB
    assert set(STEP_PAIRS) >= ALLOWED_STEP


@pytest.mark.parametrize(("current", "target"), JOB_PAIRS)
def test_job_transition_matches_the_literal_table(current: str | None, target: str) -> None:
    if (current, target) in ALLOWED_JOB:
        assert advance_job(current, target) == target  # type: ignore[arg-type]
    else:
        with pytest.raises(InvalidTransitionError):
            advance_job(current, target)  # type: ignore[arg-type]


@pytest.mark.parametrize(("current", "target"), STEP_PAIRS)
def test_step_transition_matches_the_literal_table(current: str, target: str) -> None:
    if (current, target) in ALLOWED_STEP:
        assert advance_step(current, target) == target  # type: ignore[arg-type]
    else:
        with pytest.raises(InvalidTransitionError):
            advance_step(current, target)  # type: ignore[arg-type]
