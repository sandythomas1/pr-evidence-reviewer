"""Private eval cases must never be committable."""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def test_gitignore_lists_the_private_evals_folder() -> None:
    lines = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()

    assert "evals/private/" in [line.strip() for line in lines]


@pytest.mark.parametrize(
    "path",
    [
        "evals/private/cases/py-demo-7.json",
        "evals/private/split.json",
        "evals/private/results/x.md",
        "evals/private/.work/tmp/x",
    ],
)
def test_git_ignores_private_eval_files(path: str) -> None:
    git = shutil.which("git")
    if git is None or not (REPO / ".git").exists():
        pytest.skip("not a git checkout")

    result = subprocess.run(  # noqa: S603 - fixed argument list, no shell
        [git, "-C", str(REPO), "check-ignore", "--no-index", "-q", path],
        check=False,
        timeout=30,
    )

    assert result.returncode == 0


def test_git_does_not_ignore_public_cases() -> None:
    git = shutil.which("git")
    if git is None or not (REPO / ".git").exists():
        pytest.skip("not a git checkout")

    result = subprocess.run(  # noqa: S603 - fixed argument list, no shell
        [git, "-C", str(REPO), "check-ignore", "--no-index", "-q", "evals/public/cases/x.json"],
        check=False,
        timeout=30,
    )

    assert result.returncode == 1
