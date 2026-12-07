"""The eval report: JSON that round-trips, Markdown a person reads, and an all-or-nothing write."""

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from pr_evidence_reviewer.evaluation import report as report_module
from pr_evidence_reviewer.evaluation.report import (
    EvalReport,
    build_report,
    file_stem,
    headline,
    render_markdown,
    tool_commit,
    write_report,
)
from pr_evidence_reviewer.evaluation.runner import CaseOutcome
from tests.evaluation.test_metrics import fixture

CREATED = datetime(2026, 12, 7, 1, 2, 3, tzinfo=UTC)


def make_report(
    outcomes: list[CaseOutcome] | None = None, *, modes: tuple[Any, ...] = ("standard",), **kw: Any
) -> EvalReport:
    fields: dict[str, Any] = {
        "provider": "claude_code",
        "model": "scripted-1",
        "modes": modes,
        "split": "tuning",
        "visibility": "public",
        "created_at": CREATED,
        "tool_commit": "f" * 40,
    }
    fields.update(kw)
    return build_report(outcomes if outcomes is not None else fixture(), **fields)


def both_modes() -> list[CaseOutcome]:
    standard = fixture()
    deep = [outcome.model_copy(update={"mode": "deep"}) for outcome in standard]
    return standard + deep


def unreviewed(outcomes: list[CaseOutcome]) -> list[CaseOutcome]:
    return [outcome.model_copy(update={"owner_reviewed": False}) for outcome in outcomes]


def test_report_records_what_was_run() -> None:
    report = make_report()

    assert report.schema_version == 1
    assert report.provider == "claude_code"
    assert report.model == "scripted-1"
    assert report.modes == ["standard"]
    assert report.split == "tuning"
    assert report.case_set == "public"
    assert report.case_ids == ["py-a-1", "go-b-2", "py-c-3", "go-d-4"]
    assert report.tool_commit == "f" * 40
    assert report.prev_version
    assert report.labels.status == "owner_reviewed"
    assert report.results["standard"].counts.scored == 2


def test_labels_are_provisional_when_unreviewed_cases_were_scored() -> None:
    report = make_report(unreviewed(fixture()))

    assert report.labels.status == "provisional"
    assert report.labels.unreviewed_scored == 2


def test_held_back_cases_are_counted() -> None:
    held = CaseOutcome(
        case_id="py-z-9",
        language="python",
        mode="standard",
        status="skipped",
        reason="not_owner_reviewed",
        owner_reviewed=False,
    )

    report = make_report([*fixture(), held])

    assert report.labels.held_back == 1
    assert report.labels.status == "owner_reviewed"


def test_file_stem_names_time_provider_mode_and_split() -> None:
    assert file_stem(make_report()) == "20261207T010203Z-claude_code-standard-tuning"
    both = make_report(both_modes(), modes=("standard", "deep"), split="heldout")
    assert file_stem(both) == "20261207T010203Z-claude_code-both-heldout"


def test_json_round_trips_and_names_no_path(tmp_path: Path) -> None:
    report = make_report(visibility="private")

    paths = write_report(report, tmp_path / "results")

    text = paths.json.read_text(encoding="utf-8")
    assert EvalReport.model_validate_json(text) == report
    assert json.loads(text)["case_set"] == "private"
    assert str(tmp_path) not in text
    assert len(json.loads(text)["results"]["standard"]["claims"]) == 6


def test_write_creates_both_files_and_nothing_else(tmp_path: Path) -> None:
    report = make_report()

    paths = write_report(report, tmp_path / "results")

    assert sorted(p.name for p in (tmp_path / "results").iterdir()) == [
        f"{file_stem(report)}.json",
        f"{file_stem(report)}.md",
    ]
    assert paths.markdown.read_text(encoding="utf-8") == render_markdown(report)


def test_a_second_report_in_the_same_second_does_not_overwrite(tmp_path: Path) -> None:
    report = make_report()

    first = write_report(report, tmp_path)
    second = write_report(report, tmp_path)

    assert first.json != second.json
    assert first.json.exists()
    assert second.json.exists()


def test_a_failed_write_leaves_no_temp_or_partial_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(src: object, dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(report_module.os, "replace", refuse)

    with pytest.raises(OSError, match="disk full"):
        write_report(make_report(), tmp_path)

    assert list(tmp_path.iterdir()) == []


def test_markdown_starts_with_the_provisional_banner() -> None:
    text = render_markdown(make_report(unreviewed(fixture())))

    first_block = text.split("\n\n")[1]
    assert first_block.startswith("> **Provisional labels.**")
    assert "2 scored cases" in first_block


def test_markdown_has_no_banner_for_owner_reviewed_labels() -> None:
    assert "Provisional" not in render_markdown(make_report())


def test_markdown_shows_rates_with_counts_and_undefined_rates_as_na() -> None:
    text = render_markdown(make_report())

    assert "| Agreement | 40.0% (2/5) |" in text
    assert "| False reassurance (lower is better) | 25.0% (1/4) |" in text
    assert "| Unsupported claims caught | 50.0% (2/4) |" in text
    assert "| Review time, median | 3.0 s |" in text
    empty = render_markdown(make_report(fixture()[2:]))
    assert "| Agreement | n/a (0/0) |" in empty


def test_markdown_puts_modes_side_by_side() -> None:
    text = render_markdown(make_report(both_modes(), modes=("standard", "deep")))

    assert "| Metric | standard | deep |" in text
    assert "| Agreement | 40.0% (2/5) | 40.0% (2/5) |" in text
    assert "## Confusion matrix: deep" in text
    assert "reused" in text


def test_markdown_lists_skipped_and_errored_cases_but_no_claim_rows() -> None:
    text = render_markdown(make_report())

    assert "py-c-3: head_sha_mismatch" in text
    assert "go-d-4: llm_timeout" in text
    assert "| python |" in text
    assert "c3" not in text


def test_headline_is_numbers_only() -> None:
    lines = headline(make_report())

    assert lines == [
        "standard: agreement 40.0% (2/5); false reassurance 25.0% (1/4); "
        "unsupported caught 50.0% (2/4); review time median 3.0 s, max 4.0 s; "
        "cases scored 2, skipped 1, errored 1"
    ]


def test_headline_flags_provisional_labels_and_held_back_cases() -> None:
    held = CaseOutcome(
        case_id="py-z-9",
        language="python",
        mode="standard",
        status="skipped",
        reason="not_owner_reviewed",
        owner_reviewed=False,
    )

    lines = headline(make_report([*unreviewed(fixture()), held]))

    assert lines[0].startswith("PROVISIONAL:")
    assert "--include-unreviewed" in lines[1]


def test_tool_commit_is_a_full_commit_id_or_none() -> None:
    commit = tool_commit()

    assert commit is None or (len(commit) == 40 and int(commit, 16) >= 0)


def test_tool_commit_is_none_when_git_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("git", 5)

    monkeypatch.setattr(report_module.subprocess, "run", broken)

    assert tool_commit() is None


def test_tool_commit_is_none_without_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(report_module.shutil, "which", lambda name: None)

    assert tool_commit() is None


def test_markdown_table_cells_cannot_break_the_table() -> None:
    """F5: the model name comes from the provider; a pipe or newline must stay inside its cell."""
    text = render_markdown(make_report(model="evil|model\n# Injected heading\r\nmore"))

    assert r"| Model | evil\|model # Injected heading more |" in text
    assert "\n# Injected heading" not in text
