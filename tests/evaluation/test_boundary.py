"""The private-data boundary: where results, caches and temp files go for each kind of case set."""

from pathlib import Path

import pytest

from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.evaluation.boundary import (
    EvalBoundaryError,
    output_policy,
    visibility_of,
)
from tests.checkout.fakes import make_dir_link


def settings_in(tmp_path: Path) -> Settings:
    return Settings(
        evals_dir=tmp_path / "evals", cache_dir=tmp_path / "cache", data_dir=tmp_path / "data"
    )


def test_the_public_set_is_public(tmp_path: Path) -> None:
    evals = tmp_path / "evals"
    (evals / "public").mkdir(parents=True)

    assert visibility_of(evals / "public", evals) == "public"


def test_the_public_set_is_public_through_a_relative_spelling(tmp_path: Path) -> None:
    evals = tmp_path / "evals"
    (evals / "public").mkdir(parents=True)

    assert visibility_of(evals / "private" / ".." / "public", evals) == "public"


@pytest.mark.parametrize(
    "relative", ["evals/private", "evals/public/cases", "other/public", "evals", "missing"]
)
def test_everything_else_is_private(tmp_path: Path, relative: str) -> None:
    """Fails closed: only the exact public folder counts as public."""
    evals = tmp_path / "evals"
    (evals / "public" / "cases").mkdir(parents=True)
    (tmp_path / "other" / "public").mkdir(parents=True)

    assert visibility_of(tmp_path / relative, evals) == "private"


def test_public_policy_writes_public_results_and_logs_ids(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)

    policy = output_policy("public", settings)

    assert policy.results_dir == (tmp_path / "evals" / "public" / "results").resolve()
    assert policy.settings == settings
    assert policy.temp_dir is None
    assert policy.log_ids is True


def test_private_policy_keeps_every_path_under_evals_private(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    private = (tmp_path / "evals" / "private").resolve()

    policy = output_policy("private", settings)

    assert policy.log_ids is False
    assert policy.results_dir == private / "results"
    assert policy.temp_dir == private / ".work" / "tmp"
    assert policy.settings.cache_dir == private / ".work" / "cache"
    assert policy.settings.data_dir == private / ".work" / "data"
    for path in (
        policy.results_dir,
        policy.temp_dir,
        policy.settings.cache_dir,
        policy.settings.data_dir,
        policy.settings.packets_dir,
        policy.settings.worktrees_dir,
    ):
        assert path.is_relative_to(private)


def test_private_policy_keeps_the_other_settings(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)

    policy = output_policy("private", settings)

    assert policy.settings.deep_review_timeout_seconds == settings.deep_review_timeout_seconds
    assert policy.settings.evals_dir == settings.evals_dir


def test_private_results_linked_outside_are_refused(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "evals" / "private").mkdir(parents=True)
    make_dir_link(tmp_path / "evals" / "private" / "results", outside)

    with pytest.raises(EvalBoundaryError):
        output_policy("private", settings)


def test_private_work_folder_linked_outside_is_refused(tmp_path: Path) -> None:
    settings = settings_in(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "evals" / "private").mkdir(parents=True)
    make_dir_link(tmp_path / "evals" / "private" / ".work", outside)

    with pytest.raises(EvalBoundaryError):
        output_policy("private", settings)


def test_policy_creates_nothing(tmp_path: Path) -> None:
    output_policy("private", settings_in(tmp_path))

    assert not (tmp_path / "evals").exists()


def test_evals_dir_defaults_to_the_repository_evals_folder() -> None:
    assert Settings().evals_dir == Path(__file__).resolve().parents[2] / "evals"
