"""`prev eval` end to end with fakes: exit codes, what reaches stdout, and the private-data proof."""

import json
import logging
import os
import sys
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from pr_evidence_reviewer import cli
from pr_evidence_reviewer.cli import main
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.evaluation import command
from pr_evidence_reviewer.evaluation.runner import EvalEnvironment
from pr_evidence_reviewer.github.client import GitHubClient
from pr_evidence_reviewer.keys.store import KeyProvider
from pr_evidence_reviewer.llm.hosted import HostedApiProvider
from pr_evidence_reviewer.llm.openai_api import VENDOR as OPENAI_VENDOR
from pr_evidence_reviewer.observability.logging import UVICORN_LOGGERS, configure_logging
from tests.checkout.fakes import FakeArchiveSource
from tests.evaluation.builders import case_dict, claim_dict, write_case_set
from tests.evaluation.fakes import FakePullRequests, ScriptedReviewer
from tests.fakes import HEAD_SHA, TOKEN, FakeGitHub, file_payload, pull_payload
from tests.llm.hosted_fakes import KEY as HOSTED_KEY
from tests.llm.hosted_fakes import FakeKeys
from tests.review.builders import UPLOAD_PATCH, head_files, snapshot

SENTINEL = "zqxsentinel"


@pytest.fixture(autouse=True)
def quiet_logging_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the test run's own log handlers; the privacy test opts in to the real setup."""
    monkeypatch.setattr(cli, "configure_logging", lambda: None)


@pytest.fixture
def real_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The real JSON handler on (captured) stderr, with process-wide logging put back after."""
    names = ["", *UVICORN_LOGGERS]
    saved = {
        name: (list(logging.getLogger(name).handlers), logging.getLogger(name).level)
        for name in names
    }
    hooks = (sys.excepthook, threading.excepthook)
    monkeypatch.setattr(cli, "configure_logging", lambda: configure_logging(stream=sys.stderr))
    yield
    for name, (handlers, level) in saved.items():
        logger = logging.getLogger(name)
        logger.handlers[:] = handlers
        logger.setLevel(level)
    sys.excepthook, threading.excepthook = hooks
    logging.captureWarnings(False)


def settings_in(tmp_path: Path) -> Settings:
    return Settings(
        evals_dir=tmp_path / "evals", cache_dir=tmp_path / "cache", data_dir=tmp_path / "data"
    )


def environment(reviewer: ScriptedReviewer, source: Any | None = None) -> Any:
    def make(settings: Settings) -> EvalEnvironment:
        return EvalEnvironment(
            snapshot_source=source or FakePullRequests(),
            providers=[reviewer],
            archive_source=FakeArchiveSource(head_files(snapshot())),
        )

    return make


def right_answers() -> dict[str, str]:
    return {"Quote for c1.": "supported"}


def public_set(tmp_path: Path, *cases: dict[str, Any]) -> Path:
    default = (
        case_dict("alpha", 1),
        case_dict("beta", 2, split="heldout"),
        case_dict("gamma", 3, owner_reviewed=False),
    )
    return write_case_set(tmp_path / "evals" / "public", cases or default)


def eval_main(tmp_path: Path, *args: str, reviewer: ScriptedReviewer | None = None) -> int:
    return main(
        ["eval", *args],
        base_settings=settings_in(tmp_path),
        eval_environment=environment(reviewer or ScriptedReviewer(right_answers())),
    )


def reports(folder: Path) -> list[dict[str, Any]]:
    if not folder.exists():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]


# --- exit codes and stdout --------------------------------------------------------------------


def test_a_public_run_writes_a_report_and_prints_paths_and_headline_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    public_set(tmp_path)

    assert eval_main(tmp_path) == 0

    out = capsys.readouterr().out.splitlines()
    results = (tmp_path / "evals" / "public" / "results").resolve()
    assert [Path(line).parent for line in out[:2]] == [results, results]
    assert all(Path(line).exists() for line in out[:2])
    assert out[2].startswith("Held back 1 case")
    assert out[3].startswith("standard: agreement 100.0% (2/2);")
    assert len(out) == 4
    [report] = reports(results)
    assert report["case_ids"] == ["py-alpha-1", "py-gamma-3"]
    assert report["split"] == "tuning"
    assert report["results"]["standard"]["counts"]["scored"] == 1


def test_heldout_runs_only_heldout_cases(tmp_path: Path) -> None:
    public_set(tmp_path)

    assert eval_main(tmp_path, "--split", "heldout") == 0

    [report] = reports(tmp_path / "evals" / "public" / "results")
    assert report["case_ids"] == ["py-beta-2"]
    assert report["split"] == "heldout"


def test_include_unreviewed_marks_the_report_provisional(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    public_set(tmp_path)

    assert eval_main(tmp_path, "--include-unreviewed") == 0

    out = capsys.readouterr().out.splitlines()
    assert out[2].startswith("PROVISIONAL:")
    [report] = reports(tmp_path / "evals" / "public" / "results")
    assert report["labels"]["status"] == "provisional"
    assert report["labels"]["unreviewed_scored"] == 1


def test_both_modes_write_side_by_side_results(tmp_path: Path) -> None:
    public_set(tmp_path)

    assert eval_main(tmp_path, "--mode", "both") == 0

    [report] = reports(tmp_path / "evals" / "public" / "results")
    assert report["modes"] == ["standard", "deep"]
    assert set(report["results"]) == {"standard", "deep"}
    [markdown] = (tmp_path / "evals" / "public" / "results").glob("*-both-tuning.md")
    assert "| Metric | standard | deep |" in markdown.read_text(encoding="utf-8")


def test_limit_caps_the_cases_run(tmp_path: Path) -> None:
    public_set(tmp_path, case_dict("alpha", 1), case_dict("beta", 2))

    assert eval_main(tmp_path, "--limit", "1") == 0

    [report] = reports(tmp_path / "evals" / "public" / "results")
    assert report["case_ids"] == ["py-alpha-1"]


def test_bad_case_set_exits_2_with_a_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    public_set(tmp_path, case_dict("alpha", 1))
    (tmp_path / "evals" / "public" / "split.json").write_text("{}", encoding="utf-8")

    assert eval_main(tmp_path) == 2

    assert "split.json" in capsys.readouterr().err
    assert not (tmp_path / "evals" / "public" / "results").exists()


def test_unknown_provider_exits_2_before_any_case(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    public_set(tmp_path)
    source = FakePullRequests()

    exit_code = main(
        ["eval", "--provider", "nope"],
        base_settings=settings_in(tmp_path),
        eval_environment=environment(ScriptedReviewer(), source),
    )

    assert exit_code == 2
    assert "isn't offered" in capsys.readouterr().err
    assert source.refs == []


@pytest.mark.parametrize(
    "args",
    [["--limit", "0"], ["--limit", "x"], ["--split", "test"], ["--mode", "fast"]],
)
def test_bad_options_exit_2(tmp_path: Path, args: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        eval_main(tmp_path, *args)

    assert stopped.value.code == 2


def test_ctrl_c_exits_130_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    public_set(tmp_path)

    def interrupt() -> None:
        raise KeyboardInterrupt

    exit_code = eval_main(tmp_path, reviewer=ScriptedReviewer(on_call=interrupt))

    assert exit_code == 130
    assert capsys.readouterr().err.strip() == "Interrupted: no report written."
    assert reports(tmp_path / "evals" / "public" / "results") == []


def test_a_failed_report_write_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    public_set(tmp_path)

    def refuse(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(command, "write_report", refuse)

    assert eval_main(tmp_path) == 1
    assert "Couldn't write the report" in capsys.readouterr().err


def test_an_unexpected_private_failure_prints_only_the_error_class(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_case_set(tmp_path / "evals" / "private", [case_dict("alpha", 1)])

    def broken(settings: Settings) -> EvalEnvironment:
        raise RuntimeError(SENTINEL)

    exit_code = main(
        ["eval", "--cases", "private"], base_settings=settings_in(tmp_path), eval_environment=broken
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err.strip() == "Eval failed (RuntimeError)."
    assert SENTINEL not in captured.out + captured.err


def test_a_completed_run_exits_0_even_when_every_case_errored(tmp_path: Path) -> None:
    public_set(tmp_path)
    source = FakePullRequests(errors={1: TimeoutError()})

    exit_code = main(
        ["eval"],
        base_settings=settings_in(tmp_path),
        eval_environment=environment(ScriptedReviewer(), source),
    )

    assert exit_code == 0
    [report] = reports(tmp_path / "evals" / "public" / "results")
    assert report["results"]["standard"]["counts"]["errored"] == 1


# --- private runs -----------------------------------------------------------------------------


def test_a_custom_dir_writes_private_results_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    custom = write_case_set(tmp_path / SENTINEL, [case_dict("alpha", 1)])

    assert eval_main(tmp_path, "--cases", str(custom)) == 0

    assert not (tmp_path / "evals" / "public").exists()
    [report] = reports(tmp_path / "evals" / "private" / "results")
    assert report["case_set"] == "private"
    assert SENTINEL not in json.dumps(report)
    assert SENTINEL not in capsys.readouterr().out


def test_a_private_run_keeps_temp_files_inside_evals_private(tmp_path: Path) -> None:
    write_case_set(tmp_path / "evals" / "private", [case_dict("alpha", 1)])
    seen: dict[str, str] = {}

    def record() -> None:
        seen["tempdir"] = tempfile.gettempdir()
        seen["TMP"] = os.environ["TMP"]
        seen["TEMP"] = os.environ["TEMP"]
        seen["TMPDIR"] = os.environ["TMPDIR"]

    before = (tempfile.gettempdir(), os.environ.get("TMP"))
    eval_main(tmp_path, "--cases", "private", reviewer=ScriptedReviewer(on_call=record))

    private = (tmp_path / "evals" / "private").resolve()
    assert seen
    assert all(Path(value).is_relative_to(private) for value in seen.values())
    assert (tempfile.gettempdir(), os.environ.get("TMP")) == before


def sentinel_case() -> dict[str, Any]:
    return case_dict(
        f"{SENTINEL}repo",
        7,
        owner=f"{SENTINEL}org",
        title=f"{SENTINEL} title",
        claims=[
            claim_dict("c1", quote=f"{SENTINEL} retries uploads."),
            claim_dict("c2", quote=f"{SENTINEL} is fast.", verdict="insufficient_evidence"),
        ],
    )


def sentinel_github() -> FakeGitHub:
    fake = FakeGitHub()
    repo = f"/repos/{SENTINEL}org/{SENTINEL}repo"
    pull = pull_payload(
        title=f"{SENTINEL} title",
        body=f"{SENTINEL} retries uploads. {SENTINEL} is fast. {SENTINEL} body",
        html_url=f"https://github.com/{SENTINEL}org/{SENTINEL}repo/pull/7",
    )
    files = [file_payload("src/upload.py", UPLOAD_PATCH)]
    checks = {
        "total_count": 1,
        "check_runs": [
            {
                "name": f"{SENTINEL} ci",
                "status": "completed",
                "conclusion": "success",
                "html_url": None,
            }
        ],
    }
    statuses = {"total_count": 0, "statuses": []}
    fake.routes = {
        f"{repo}/pulls/7": lambda request: _json(pull),
        f"{repo}/pulls/7/files": lambda request: _json(
            files if request.url.params.get("page", "1") == "1" else []
        ),
        f"{repo}/commits/{HEAD_SHA}/check-runs": lambda request: _json(checks),
        f"{repo}/commits/{HEAD_SHA}/status": lambda request: _json(statuses),
    }
    return fake


def _json(payload: object) -> Any:
    import httpx

    return httpx.Response(200, json=payload)


def files_mentioning(root: Path, needle: str, *, outside: Path) -> list[str]:
    """Every file or folder under `root` but not under `outside` whose name or bytes hold `needle`."""
    found: list[str] = []
    for folder, dirs, names in os.walk(root):
        here = Path(folder)
        if here.resolve().is_relative_to(outside.resolve()):
            continue
        for name in dirs + names:
            path = here / name
            if needle in name.lower() or (
                path.is_file() and needle.encode() in path.read_bytes().lower()
            ):
                found.append(str(path))
    return found


@pytest.mark.usefixtures("real_logging")
def test_private_case_content_never_leaves_evals_private(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC4: repo name, title, quotes and PR body go through the real GitHub client, the real
    review path and the real log handler, and appear nowhere outside evals/private/."""
    write_case_set(tmp_path / "evals" / "private", [sentinel_case()])
    github = sentinel_github()
    reviewer = ScriptedReviewer({f"{SENTINEL} retries uploads.": "supported"})

    def make(settings: Settings) -> EvalEnvironment:
        return EvalEnvironment(
            snapshot_source=GitHubClient(lambda: TOKEN, transport=github.transport()),
            providers=[reviewer],
            archive_source=FakeArchiveSource(head_files(snapshot())),
        )

    exit_code = main(
        ["eval", "--cases", "private", "--mode", "both"],
        base_settings=settings_in(tmp_path),
        eval_environment=make,
    )
    logging.getLogger().handlers[0].flush()

    captured = capsys.readouterr()
    assert exit_code == 0
    assert any(f"{SENTINEL}org/{SENTINEL}repo" in r.url.path for r in github.requests)
    assert SENTINEL not in (captured.out + captured.err).lower()
    assert "Eval case finished" in captured.err
    private = tmp_path / "evals" / "private"
    assert files_mentioning(tmp_path, SENTINEL, outside=private) == []
    assert not (tmp_path / "evals" / "public").exists()
    assert not (tmp_path / "cache").exists()
    assert not (tmp_path / "data").exists()
    [report] = reports(private / "results")
    assert report["results"]["standard"]["counts"]["scored"] == 1
    assert f"py-{SENTINEL}repo-7" in report["case_ids"]


# --- security fix round 1 ---------------------------------------------------------------------


def private_set(tmp_path: Path) -> Path:
    return write_case_set(tmp_path / "evals" / "private", [case_dict("alpha", 1)])


def providers_environment(*providers: ScriptedReviewer) -> Any:
    def make(settings: Settings) -> EvalEnvironment:
        return EvalEnvironment(
            snapshot_source=FakePullRequests(),
            providers=list(providers),
            archive_source=FakeArchiveSource(head_files(snapshot())),
        )

    return make


def test_private_run_refuses_a_provider_that_keeps_history(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """F3: the Gemini CLI keeps session history in the home folder, outside evals/private."""
    private_set(tmp_path)
    gemini = ScriptedReviewer(id="gemini")

    exit_code = main(
        ["eval", "--cases", "private", "--provider", "gemini"],
        base_settings=settings_in(tmp_path),
        eval_environment=providers_environment(gemini),
    )

    assert exit_code == 2
    assert "--allow-provider-history" in capsys.readouterr().err
    assert gemini.sent == []
    assert reports(tmp_path / "evals" / "private" / "results") == []


def test_private_run_refuses_the_gemini_api_without_the_history_opt_in(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T8: on Google's free tier the Gemini API may use what it's sent to improve Google's products."""
    private_set(tmp_path)
    gemini_api = ScriptedReviewer(id="gemini_api")

    exit_code = main(
        ["eval", "--cases", "private", "--provider", "gemini_api"],
        base_settings=settings_in(tmp_path),
        eval_environment=providers_environment(gemini_api),
    )

    assert exit_code == 2
    err = capsys.readouterr().err
    assert err.strip() == command.HISTORY_REFUSAL
    assert "Gemini API" in err
    assert "free tier" in err
    assert gemini_api.sent == []


def test_private_run_may_use_the_gemini_api_when_allowed(tmp_path: Path) -> None:
    private_set(tmp_path)
    gemini_api = ScriptedReviewer(right_answers(), id="gemini_api")

    exit_code = main(
        ["eval", "--cases", "private", "--provider", "gemini_api", "--allow-provider-history"],
        base_settings=settings_in(tmp_path),
        eval_environment=providers_environment(gemini_api),
    )

    assert exit_code == 0
    assert len(gemini_api.sent) == 1


def test_a_public_run_never_picks_an_api_key_provider_automatically(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    public_set(tmp_path, case_dict("alpha", 1))
    anthropic_api = ScriptedReviewer(id="anthropic_api", name="Anthropic API")

    exit_code = main(
        ["eval"],
        base_settings=settings_in(tmp_path),
        eval_environment=providers_environment(anthropic_api),
    )

    assert exit_code == 2
    assert anthropic_api.sent == []
    assert "only used when you name it: anthropic_api." in capsys.readouterr().err


def test_a_public_run_uses_an_api_key_provider_named_with_provider(tmp_path: Path) -> None:
    public_set(tmp_path, case_dict("alpha", 1))
    anthropic_api = ScriptedReviewer(id="anthropic_api", name="Anthropic API")

    exit_code = main(
        ["eval", "--provider", "anthropic_api"],
        base_settings=settings_in(tmp_path),
        eval_environment=providers_environment(anthropic_api),
    )

    assert exit_code == 0
    assert len(anthropic_api.sent) == 1


def test_private_run_may_use_such_a_provider_when_allowed(tmp_path: Path) -> None:
    private_set(tmp_path)
    gemini = ScriptedReviewer(right_answers(), id="gemini")

    exit_code = main(
        ["eval", "--cases", "private", "--provider", "gemini", "--allow-provider-history"],
        base_settings=settings_in(tmp_path),
        eval_environment=providers_environment(gemini),
    )

    assert exit_code == 0
    assert len(gemini.sent) == 1


def test_private_run_skips_such_a_provider_when_choosing_automatically(tmp_path: Path) -> None:
    private_set(tmp_path)
    gemini = ScriptedReviewer(id="gemini")
    claude = ScriptedReviewer(right_answers())

    exit_code = main(
        ["eval", "--cases", "private"],
        base_settings=settings_in(tmp_path),
        eval_environment=providers_environment(gemini, claude),
    )

    assert exit_code == 0
    assert gemini.sent == []
    assert len(claude.sent) == 1
    [report] = reports(tmp_path / "evals" / "private" / "results")
    assert report["provider"] == "claude_code"


def test_public_run_still_chooses_the_first_ready_provider(tmp_path: Path) -> None:
    public_set(tmp_path, case_dict("alpha", 1))
    gemini = ScriptedReviewer(id="gemini")
    claude = ScriptedReviewer()

    assert (
        main(
            ["eval"],
            base_settings=settings_in(tmp_path),
            eval_environment=providers_environment(gemini, claude),
        )
        == 0
    )
    assert len(gemini.sent) == 1
    assert claude.sent == []


@pytest.mark.usefixtures("real_logging")
def test_an_unreadable_private_case_file_never_shows_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """F2: a PermissionError's filename is the case id, which holds the repository name."""
    write_case_set(tmp_path / "evals" / "private", [sentinel_case()])
    real_read = Path.read_text

    def locked(self: Path, *args: Any, **kwargs: Any) -> str:
        if SENTINEL in self.name:
            raise PermissionError(13, "Permission denied", str(self))
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)

    exit_code = eval_main(tmp_path, "--cases", "private")
    logging.getLogger().handlers[0].flush()

    captured = capsys.readouterr()
    assert exit_code == 2
    assert SENTINEL not in (captured.out + captured.err).lower()


@pytest.mark.parametrize("target", ["load_case_set", "output_policy", "build_report", "headline"])
@pytest.mark.usefixtures("real_logging")
def test_unexpected_failures_outside_the_run_print_only_the_class(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    target: str,
) -> None:
    private_set(tmp_path)

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError(SENTINEL)

    monkeypatch.setattr(command, target, broken)

    exit_code = eval_main(tmp_path, "--cases", "private")
    logging.getLogger().handlers[0].flush()

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "Eval failed (RuntimeError)." in captured.err
    assert SENTINEL not in (captured.out + captured.err).lower()
    assert reports(tmp_path / "evals" / "private" / "results") == []


# --- security S1: a named API-key provider says which saved key it will use --------------------


def hosted_environment(provider: HostedApiProvider) -> Any:
    def make(settings: Settings) -> EvalEnvironment:
        return EvalEnvironment(
            snapshot_source=FakePullRequests(),
            providers=[provider],
            archive_source=FakeArchiveSource(head_files(snapshot())),
        )

    return make


def test_a_named_api_key_provider_shows_the_last_four_of_its_key_and_no_more(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    public_set(tmp_path, case_dict("alpha", 1))
    provider = HostedApiProvider(
        OPENAI_VENDOR,
        FakeKeys({KeyProvider.OPENAI: HOSTED_KEY}),
        OPENAI_VENDOR.default_model,
        transport=httpx.MockTransport(lambda _: httpx.Response(401)),
    )

    main(
        ["eval", "--provider", "openai_api"],
        base_settings=settings_in(tmp_path),
        eval_environment=hosted_environment(provider),
    )

    captured = capsys.readouterr()
    assert (
        f"OpenAI API: Uses {OPENAI_VENDOR.default_model} with your saved OpenAI API key ending "
        f"\u2026{HOSTED_KEY[-4:]}. Reviews send the pull request's code to OpenAI."
    ) in captured.err.splitlines()
    for stream in (captured.err, captured.out):
        assert HOSTED_KEY[:-4] not in stream
        assert HOSTED_KEY[-5:] not in stream


def test_a_provider_chosen_automatically_prints_no_key_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    public_set(tmp_path, case_dict("alpha", 1))
    claude = ScriptedReviewer()

    main(
        ["eval"],
        base_settings=settings_in(tmp_path),
        eval_environment=providers_environment(claude),
    )

    assert "API key ending" not in capsys.readouterr().err
