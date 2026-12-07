"""The eval report: a JSON record for reproducibility and a Markdown summary for people.

The JSON holds everything, including one row per scored claim. The Markdown opens with a banner when
any scored case has labels that aren't owner reviewed, then the headline numbers (modes side by
side), confusion matrices, a per-language table, and the skipped and errored cases. Both files are
written atomically into one results folder. The report never records a filesystem path, because a
custom case folder's path can name a private repository.
"""

import os
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from pr_evidence_reviewer import __version__
from pr_evidence_reviewer.domain.verdicts import ReviewMode
from pr_evidence_reviewer.evaluation.boundary import Visibility
from pr_evidence_reviewer.evaluation.cases import Split
from pr_evidence_reviewer.evaluation.metrics import VERDICTS, Metrics, ModeResult, Ratio, summarize
from pr_evidence_reviewer.evaluation.runner import NOT_OWNER_REVIEWED, CaseOutcome

SCHEMA_VERSION: Literal[1] = 1
GIT_TIMEOUT_SECONDS = 5
WARM_CACHE_NOTE = (
    "Both modes ran on each case, standard first. Deep review reused the repository copy that "
    "standard review downloaded, so its review times don't include that download."
)
_SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]")
_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_LINE_BREAKS = re.compile(r"\s*[\r\n\u2028\u2029]+\s*")


class LabelStatus(BaseModel, frozen=True):
    status: Literal["owner_reviewed", "provisional"]
    unreviewed_scored: int
    held_back: int


class EvalReport(BaseModel, frozen=True):
    schema_version: Literal[1] = SCHEMA_VERSION
    created_at: datetime
    prev_version: str
    tool_commit: str | None
    provider: str
    model: str | None
    modes: list[ReviewMode]
    split: Split
    case_set: Visibility
    labels: LabelStatus
    case_ids: list[str]
    notes: list[str]
    results: dict[ReviewMode, ModeResult]


@dataclass(frozen=True)
class ReportPaths:
    json: Path
    markdown: Path


def build_report(
    outcomes: Sequence[CaseOutcome],
    *,
    provider: str,
    model: str | None,
    modes: Sequence[ReviewMode],
    split: Split,
    visibility: Visibility,
    created_at: datetime,
    tool_commit: str | None,
) -> EvalReport:
    unreviewed_scored = len(
        {o.case_id for o in outcomes if o.status == "scored" and not o.owner_reviewed}
    )
    held_back = len({o.case_id for o in outcomes if o.reason == NOT_OWNER_REVIEWED})
    return EvalReport(
        created_at=created_at,
        prev_version=__version__,
        tool_commit=tool_commit,
        provider=provider,
        model=model,
        modes=list(modes),
        split=split,
        case_set=visibility,
        labels=LabelStatus(
            status="provisional" if unreviewed_scored else "owner_reviewed",
            unreviewed_scored=unreviewed_scored,
            held_back=held_back,
        ),
        case_ids=list(dict.fromkeys(outcome.case_id for outcome in outcomes)),
        notes=[WARM_CACHE_NOTE] if len(modes) > 1 else [],
        results={mode: summarize(outcomes, mode) for mode in modes},
    )


def mode_label(report: EvalReport) -> str:
    return "both" if len(report.modes) > 1 else report.modes[0]


def file_stem(report: EvalReport) -> str:
    """`<UTC time>-<provider>-<standard|deep|both>-<split>`."""
    provider = _SAFE_ID.sub("-", report.provider)
    return f"{report.created_at:%Y%m%dT%H%M%SZ}-{provider}-{mode_label(report)}-{report.split}"


def write_report(report: EvalReport, results_dir: Path) -> ReportPaths:
    """Both files or neither: each is written to a `.tmp` beside it, then moved into place."""
    results_dir.mkdir(parents=True, exist_ok=True)
    stem = _free_stem(results_dir, file_stem(report))
    paths = ReportPaths(json=results_dir / f"{stem}.json", markdown=results_dir / f"{stem}.md")
    contents = {
        paths.json: report.model_dump_json(indent=2) + "\n",
        paths.markdown: render_markdown(report),
    }
    temps = {target: target.with_name(target.name + ".tmp") for target in contents}
    try:
        for target, text in contents.items():
            temps[target].write_text(text, encoding="utf-8", newline="\n")
        for target, temp in temps.items():
            os.replace(temp, target)
    except BaseException:
        for target in contents:
            target.unlink(missing_ok=True)
        raise
    finally:
        for temp in temps.values():
            temp.unlink(missing_ok=True)
    return paths


def _free_stem(results_dir: Path, stem: str) -> str:
    candidate, n = stem, 1
    while (results_dir / f"{candidate}.json").exists() or (
        results_dir / f"{candidate}.md"
    ).exists():
        n += 1
        candidate = f"{stem}-{n}"
    return candidate


def tool_commit() -> str | None:
    """The reviewer's own git commit, when it runs from a checkout. None on any failure."""
    git = shutil.which("git")
    if git is None:
        return None
    package_dir = Path(__file__).resolve().parent
    try:
        result = subprocess.run(  # noqa: S603 - fixed argument list, no shell, no PR input
            [git, "-C", str(package_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    commit = result.stdout.strip()
    return commit if result.returncode == 0 and _FULL_SHA.fullmatch(commit) else None


# --- stdout -----------------------------------------------------------------------------------


def headline(report: EvalReport) -> list[str]:
    """What the command prints besides the paths: label status and aggregate numbers only."""
    lines: list[str] = []
    if report.labels.status == "provisional":
        lines.append(
            f"PROVISIONAL: {_cases(report.labels.unreviewed_scored)} scored with labels that "
            "aren't owner reviewed yet."
        )
    if report.labels.held_back:
        lines.append(
            f"Held back {_cases(report.labels.held_back)} that aren't owner reviewed yet. "
            "Add --include-unreviewed to score them as provisional."
        )
    for mode, result in report.results.items():
        metrics, counts = result.overall, result.counts
        lines.append(
            f"{mode}: agreement {_ratio(metrics.agreement)}; "
            f"false reassurance {_ratio(metrics.false_reassurance)}; "
            f"unsupported caught {_ratio(metrics.unsupported_caught)}; "
            f"review time {_times(metrics)}; "
            f"cases scored {counts.scored}, skipped {counts.skipped}, errored {counts.errored}"
        )
    return lines


def _cases(count: int) -> str:
    return f"{count} case" if count == 1 else f"{count} cases"


# --- Markdown ---------------------------------------------------------------------------------


def render_markdown(report: EvalReport) -> str:
    modes = list(report.results)
    blocks = [f"# Eval report: {report.provider}, {mode_label(report)}, {report.split}"]
    if report.labels.status == "provisional":
        blocks.append(
            "> **Provisional labels.** "
            f"{report.labels.unreviewed_scored} scored cases use labels that aren't owner "
            "reviewed yet (run with `--include-unreviewed`). Treat these numbers as provisional."
        )
    blocks.append(_metadata(report))
    blocks.append("## Headline\n\n" + _headline_table(report, modes))
    for mode in modes:
        blocks.append(f"## Confusion matrix: {mode}\n\n" + _confusion(report.results[mode]))
    for mode in modes:
        blocks.append(f"## By language: {mode}\n\n" + _languages(report.results[mode]))
    for mode in modes:
        blocks.append(f"## Skipped and errored cases: {mode}\n\n" + _case_notes(report, mode))
    if report.notes:
        blocks.append("## Notes\n\n" + "\n".join(f"- {note}" for note in report.notes))
    return "\n\n".join(blocks) + "\n"


def _metadata(report: EvalReport) -> str:
    rows = [
        ("Created", report.created_at.isoformat()),
        ("prev version", report.prev_version),
        ("Tool commit", report.tool_commit or "unknown"),
        ("Provider", report.provider),
        ("Model", report.model or "unknown"),
        ("Modes", ", ".join(report.modes)),
        ("Split", report.split),
        ("Case set", report.case_set),
        ("Labels", report.labels.status.replace("_", " ")),
        ("Cases", str(len(report.case_ids))),
    ]
    return _table(["Field", "Value"], [list(row) for row in rows])


MetricCell = Callable[[ModeResult], str]
_HEADLINE_ROWS: list[tuple[str, MetricCell]] = [
    ("Agreement", lambda r: _ratio(r.overall.agreement)),
    ("Diff-only agreement", lambda r: _ratio(r.overall.diff_only_agreement)),
    ("False reassurance (lower is better)", lambda r: _ratio(r.overall.false_reassurance)),
    ("Unsupported claims caught", lambda r: _ratio(r.overall.unsupported_caught)),
    ("Analysis failed", lambda r: _ratio(r.overall.analysis_failed)),
    ("Review time, median", lambda r: _seconds(r.overall, "median")),
    ("Review time, max", lambda r: _seconds(r.overall, "max")),
    ("Review time, total", lambda r: _seconds(r.overall, "total")),
    ("Cases scored", lambda r: str(r.counts.scored)),
    ("Cases skipped", lambda r: str(r.counts.skipped)),
    ("Cases errored", lambda r: str(r.counts.errored)),
    ("Claims scored", lambda r: str(r.counts.claims_scored)),
]


def _headline_table(report: EvalReport, modes: list[ReviewMode]) -> str:
    rows = [
        [name, *(cell(report.results[mode]) for mode in modes)] for name, cell in _HEADLINE_ROWS
    ]
    return _table(["Metric", *modes], rows)


def _confusion(result: ModeResult) -> str:
    grid = result.overall.confusion
    rows = [[_words(gold), *(str(grid[gold][p]) for p in VERDICTS)] for gold in VERDICTS]
    return _table(["Gold \\ predicted", *(_words(p) for p in VERDICTS)], rows)


def _languages(result: ModeResult) -> str:
    if not result.by_language:
        return "No cases."
    rows = [
        [
            language,
            str(metrics.counts.scored),
            str(metrics.counts.claims_scored),
            _ratio(metrics.agreement),
            _ratio(metrics.false_reassurance),
            _ratio(metrics.unsupported_caught),
            _seconds(metrics, "median"),
        ]
        for language, metrics in result.by_language.items()
    ]
    header = [
        "Language",
        "Cases scored",
        "Claims",
        "Agreement",
        "False reassurance",
        "Unsupported caught",
        "Median time",
    ]
    return _table(header, rows)


def _case_notes(report: EvalReport, mode: ReviewMode) -> str:
    result = report.results[mode]
    notes = [f"- skipped {n.case_id}: {n.reason}" for n in result.skipped]
    notes += [f"- errored {n.case_id}: {n.reason}" for n in result.errored]
    return "\n".join(notes) if notes else "None."


def _table(header: list[str], rows: list[list[str]]) -> str:
    lines = [_row(header), "|" + "---|" * len(header)]
    lines += [_row(row) for row in rows]
    return "\n".join(lines)


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(_cell(cell) for cell in cells) + " |"


def _cell(text: str) -> str:
    """One table cell, whatever the text: a pipe can't end the cell and a line break can't end
    the row (the model name comes from the provider)."""
    return _LINE_BREAKS.sub(" ", text).replace("|", "\\|")


def _ratio(ratio: Ratio) -> str:
    rate = "n/a" if ratio.rate is None else f"{ratio.rate:.1%}"
    return f"{rate} ({ratio.count}/{ratio.of})"


def _seconds(metrics: Metrics, field: Literal["median", "max", "total"]) -> str:
    seconds = metrics.review_seconds
    return "n/a" if seconds is None else f"{getattr(seconds, field):.1f} s"


def _times(metrics: Metrics) -> str:
    seconds = metrics.review_seconds
    if seconds is None:
        return "n/a"
    return f"median {seconds.median:.1f} s, max {seconds.max:.1f} s"


def _words(verdict: str) -> str:
    return verdict.replace("_", " ")
