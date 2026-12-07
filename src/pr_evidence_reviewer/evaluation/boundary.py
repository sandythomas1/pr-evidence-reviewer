"""The private-data boundary: the one place that decides where an eval run may write.

A case set is public only when it is exactly `<evals_dir>/public`; everything else, including any
other folder given on the command line, is private (fail closed). A private run keeps its results,
repository copies, evidence packets, deep-review working copies and temp files under
`<evals_dir>/private/`, which is gitignored, and never logs case ids (they hold repository names).
"""

import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pr_evidence_reviewer.config import Settings

Visibility = Literal["public", "private"]

PUBLIC_DIR = "public"
PRIVATE_DIR = "private"
RESULTS_DIR = "results"
WORK_DIR = ".work"


class EvalBoundaryError(Exception):
    """A private run's output path would land outside the private folder. Nothing is written."""


@dataclass(frozen=True)
class OutputPolicy:
    visibility: Visibility
    results_dir: Path
    settings: Settings
    temp_dir: Path | None
    log_ids: bool


def visibility_of(root: Path, evals_dir: Path) -> Visibility:
    """`public` only for the exact public folder after resolving; any doubt makes it private."""
    try:
        is_public = root.resolve() == (evals_dir / PUBLIC_DIR).resolve()
    except (OSError, RuntimeError):
        return "private"
    return "public" if is_public else "private"


def output_policy(visibility: Visibility, settings: Settings) -> OutputPolicy:
    """Where results, caches and temp files go. Names paths only; creates nothing."""
    if visibility == "public":
        return OutputPolicy(
            visibility="public",
            results_dir=(settings.evals_dir / PUBLIC_DIR / RESULTS_DIR).resolve(),
            settings=settings,
            temp_dir=None,
            log_ids=True,
        )
    private = (settings.evals_dir / PRIVATE_DIR).resolve()
    work = _inside(private, private / WORK_DIR)
    private_settings = dataclasses.replace(
        settings,
        cache_dir=_inside(private, work / "cache"),
        data_dir=_inside(private, work / "data"),
    )
    return OutputPolicy(
        visibility="private",
        results_dir=_inside(private, private / RESULTS_DIR),
        settings=private_settings,
        temp_dir=_inside(private, work / "tmp"),
        log_ids=False,
    )


def _inside(private: Path, path: Path) -> Path:
    """The resolved path, refused if a link or `..` takes it outside the private folder."""
    resolved = path.resolve()
    if not resolved.is_relative_to(private):
        raise EvalBoundaryError(
            "A folder under evals/private points outside it, so the run was stopped before "
            "writing anything. Remove the link and run it again."
        )
    return resolved
