import dataclasses
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from pr_evidence_reviewer import cli
from pr_evidence_reviewer.cli import main
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.evaluation.runner import EvalEnvironment
from pr_evidence_reviewer.keys.store import KeyProvider, KeyStore
from tests.checkout.fakes import FakeArchiveSource, publish
from tests.keys.builders import make_key


class RecordingServer:
    def __init__(self, events: list[str] | None = None) -> None:
        self.settings: Settings | None = None
        self.events = events if events is not None else []

    def __call__(self, settings: Settings) -> None:
        self.settings = settings
        self.events.append("server")


@pytest.fixture(autouse=True)
def logging_setup(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record configure_logging calls instead of replacing the test run's own log handlers."""
    events: list[str] = []
    monkeypatch.setattr(cli, "configure_logging", lambda: events.append("configure_logging"))
    return events


def test_serve_configures_logging_once_before_the_server_starts(
    logging_setup: list[str],
) -> None:
    main(["serve"], server=RecordingServer(logging_setup))

    assert logging_setup == ["configure_logging", "server"]


def test_cache_clear_logs_through_the_same_redacted_setup(
    tmp_path: Path, logging_setup: list[str]
) -> None:
    main(["cache", "clear"], base_settings=settings_in(tmp_path))

    assert logging_setup == ["configure_logging"]


def test_uvicorn_uses_our_logging_instead_of_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))

    cli._run_uvicorn(Settings(port=9001, web_dist=tmp_path))

    [kwargs] = calls
    assert kwargs["log_config"] is None
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 9001


def test_uvicorn_never_takes_the_peer_from_forwarded_headers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))

    cli._run_uvicorn(Settings(web_dist=tmp_path, data_dir=tmp_path / "data"))

    [kwargs] = calls
    assert kwargs["proxy_headers"] is False


def test_serve_defaults_to_loopback(capsys: pytest.CaptureFixture[str]) -> None:
    server = RecordingServer()

    assert main(["serve"], server=server) == 0

    assert server.settings == Settings(host="127.0.0.1", port=8765)
    assert "Warning" not in capsys.readouterr().err


def test_serve_accepts_host_and_port() -> None:
    server = RecordingServer()

    main(["serve", "--host", "localhost", "--port", "9000"], server=server)

    assert server.settings == Settings(host="localhost", port=9000)


def test_serve_warns_when_bound_beyond_loopback(capsys: pytest.CaptureFixture[str]) -> None:
    main(["serve", "--host", "192.168.1.20"], server=RecordingServer())

    assert "reachable from other machines" in capsys.readouterr().err


@pytest.mark.parametrize("port", ["0", "70000", "abc"])
def test_serve_rejects_invalid_port(port: str) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["serve", "--port", port], server=RecordingServer())

    assert exit_info.value.code == 2


def test_a_command_is_required() -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([], server=RecordingServer())

    assert exit_info.value.code == 2


def settings_in(tmp_path: Path) -> Settings:
    return Settings(cache_dir=tmp_path / "cache", data_dir=tmp_path / "data")


def seed_cache(tmp_path: Path) -> None:
    publish(tmp_path / "cache", FakeArchiveSource({"a.py": b"a = 1\n"}))
    packet = tmp_path / "data" / "packets" / "k" / "p.json"
    packet.parent.mkdir(parents=True)
    packet.write_text("{}")


def test_cache_clear_deletes_checkouts_and_keeps_packets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_cache(tmp_path)

    assert main(["cache", "clear"], base_settings=settings_in(tmp_path)) == 0

    out = capsys.readouterr().out
    assert "Deleted 1 saved repository copy" in out
    assert "packets" not in out
    assert os.listdir(tmp_path / "cache" / "checkouts") == []
    assert (tmp_path / "data" / "packets" / "k" / "p.json").exists()


def test_cache_clear_with_packets_deletes_saved_evidence_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_cache(tmp_path)

    assert main(["cache", "clear", "--packets"], base_settings=settings_in(tmp_path)) == 0

    out = capsys.readouterr().out
    assert "Deleted 1 saved evidence packet" in out
    assert not (tmp_path / "data" / "packets").exists()


def test_cache_clear_on_an_empty_cache_succeeds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["cache", "clear"], base_settings=settings_in(tmp_path)) == 0

    assert "Deleted 0 saved repository copies" in capsys.readouterr().out


def test_cache_clear_prints_no_repository_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_cache(tmp_path)

    main(["cache", "clear", "--packets"], base_settings=settings_in(tmp_path))

    captured = capsys.readouterr()
    assert "acme" not in captured.out + captured.err
    assert "shop" not in captured.out + captured.err


@pytest.mark.skipif(sys.platform == "win32", reason="directory symlinks need admin on Windows")
def test_cache_clear_refuses_a_linked_cache_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "checkouts").mkdir(parents=True)
    (tmp_path / "cache").symlink_to(elsewhere, target_is_directory=True)

    assert main(["cache", "clear"], base_settings=settings_in(tmp_path)) != 0

    assert "link" in capsys.readouterr().err
    assert (elsewhere / "checkouts").exists()


def test_ollama_flags_reach_the_settings() -> None:
    server = RecordingServer()

    exit_code = main(
        ["serve", "--ollama-url", "http://localhost:11500", "--ollama-model", "llama3.1:8b"],
        server=server,
    )

    assert exit_code == 0
    assert server.settings == Settings(
        ollama_url="http://localhost:11500", ollama_model="llama3.1:8b"
    )


def test_ollama_on_another_machine_stops_startup_without_printing_the_url(
    capsys: pytest.CaptureFixture[str],
) -> None:
    server = RecordingServer()

    exit_code = main(["serve", "--ollama-url", "http://192.168.1.20:11434"], server=server)

    assert exit_code == 2
    assert server.events == []
    err = capsys.readouterr().err
    assert err.startswith("Can't start: The Ollama URL points at another machine")
    assert "--ollama-allow-remote" in err
    assert "192.168.1.20" not in err


def test_ollama_on_another_machine_starts_with_the_opt_in_and_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    server = RecordingServer()

    exit_code = main(
        ["serve", "--ollama-url", "http://192.168.1.20:11434", "--ollama-allow-remote"],
        server=server,
    )

    assert exit_code == 0
    assert server.settings is not None
    assert server.settings.ollama_allow_remote is True
    err = capsys.readouterr().err
    assert "Warning: Ollama at 192.168.1.20 is on another machine" in err
    assert "unencrypted" in err
    assert "Prefer https" in err


def test_a_remote_ollama_over_https_isnt_called_unencrypted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    main(
        ["serve", "--ollama-url", "https://gpu.example:11434", "--ollama-allow-remote"],
        server=RecordingServer(),
    )

    err = capsys.readouterr().err
    assert "Warning: Ollama at gpu.example is on another machine" in err
    assert "unencrypted" not in err


def test_ollama_on_this_machine_prints_no_ollama_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    main(["serve", "--ollama-url", "http://[::1]:11434"], server=RecordingServer())

    assert "Ollama" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "flags",
    [
        pytest.param(["--ollama-url", "ftp://127.0.0.1:11434"], id="bad-scheme"),
        pytest.param(["--ollama-url", "http://127.0.0.1:11434/api?x=1"], id="query"),
        pytest.param(["--ollama-model", "llama 3"], id="bad-model"),
    ],
)
def test_bad_ollama_settings_stop_startup(
    flags: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    server = RecordingServer()

    assert main(["serve", *flags], server=server) == 2

    assert server.events == []
    assert capsys.readouterr().err.startswith("Can't start: The Ollama ")


# --- API-key provider models (api-key-adapters task 9, threat T7) -----------------------------

MODEL_FLAGS = [
    ("--anthropic-model", "anthropic_model", "claude-opus-4-1"),
    ("--openai-model", "openai_model", "ft:gpt-4.1-mini:org:custom:abc123"),
    ("--gemini-model", "gemini_model", "gemini-2.5-pro"),
]


class RecordingEval:
    """Stands in for run_eval_command and keeps what it was given."""

    def __init__(self) -> None:
        self.settings: Settings | None = None
        self.make_environment: Callable[[Settings], EvalEnvironment] | None = None

    def __call__(
        self,
        options: object,
        settings: Settings,
        make_environment: Callable[[Settings], EvalEnvironment],
    ) -> int:
        self.settings = settings
        self.make_environment = make_environment
        return 0


@pytest.fixture
def recording_eval(monkeypatch: pytest.MonkeyPatch) -> RecordingEval:
    recorder = RecordingEval()
    monkeypatch.setattr(cli, "run_eval_command", recorder)
    return recorder


def test_the_hosted_models_default_to_each_vendors_default() -> None:
    server = RecordingServer()

    main(["serve"], server=server)

    assert server.settings is not None
    assert server.settings.anthropic_model == "claude-sonnet-5-5"
    assert server.settings.openai_model == "gpt-5.6"
    assert server.settings.gemini_model == "gemini-3.8-flash"


@pytest.mark.parametrize(("flag", "field", "value"), MODEL_FLAGS)
def test_each_model_flag_reaches_the_serve_settings(flag: str, field: str, value: str) -> None:
    server = RecordingServer()

    assert main(["serve", flag, value], server=server) == 0

    assert server.settings is not None
    assert getattr(server.settings, field) == value


@pytest.mark.parametrize(("flag", "field", "value"), MODEL_FLAGS)
def test_each_model_flag_reaches_the_eval_settings(
    flag: str, field: str, value: str, tmp_path: Path, recording_eval: RecordingEval
) -> None:
    assert main(["eval", flag, value], base_settings=settings_in(tmp_path)) == 0

    assert recording_eval.settings is not None
    assert getattr(recording_eval.settings, field) == value


BAD_MODELS = [
    *[
        pytest.param(flag, value, id=f"{flag}={value!r}")
        for flag in ("--anthropic-model", "--openai-model", "--gemini-model")
        for value in ("a/b", "m?x", "m#x", "m%2f", "..", "m x", "")
    ],
    pytest.param("--gemini-model", "m:gen", id="gemini-colon"),
    pytest.param("--anthropic-model", "m:gen", id="anthropic-colon"),
]


@pytest.mark.parametrize(("flag", "value"), BAD_MODELS)
def test_a_bad_model_name_stops_serve_without_echoing_it(
    flag: str, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    server = RecordingServer()

    assert main(["serve", flag, value], server=server) == 2

    assert server.events == []
    err = capsys.readouterr().err
    assert err.startswith("Can't start: The ")
    assert flag in err
    if value:
        assert value not in err


@pytest.mark.parametrize(("flag", "value"), BAD_MODELS)
def test_a_bad_model_name_stops_eval_without_echoing_it(
    flag: str,
    value: str,
    tmp_path: Path,
    recording_eval: RecordingEval,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["eval", flag, value], base_settings=settings_in(tmp_path)) == 2

    assert recording_eval.settings is None
    err = capsys.readouterr().err
    assert err.startswith("Can't run the evaluation: The ")
    assert flag in err
    if value:
        assert value not in err


def test_an_openai_fine_tune_id_with_colons_is_accepted() -> None:
    assert main(["serve", "--openai-model", "ft:gpt-4o:org:x:1"], server=RecordingServer()) == 0


@pytest.mark.parametrize("command", ["serve", "eval"])
def test_the_gemini_model_help_says_it_is_for_the_api_provider(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        main([command, "--help"], server=RecordingServer())

    help_text = " ".join(capsys.readouterr().out.split())
    assert "--gemini-model" in help_text
    assert "Gemini API provider (gemini_api)" in help_text
    assert "--anthropic-model" in help_text
    assert "--openai-model" in help_text


def test_the_provider_help_lists_all_seven_ids(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["eval", "--help"])

    help_text = " ".join(capsys.readouterr().out.split())
    assert (
        "claude_code, codex, gemini, anthropic_api, openai_api, gemini_api or ollama" in help_text
    )


def test_an_eval_run_reads_keys_from_the_base_data_folder(
    tmp_path: Path, recording_eval: RecordingEval
) -> None:
    base = settings_in(tmp_path)
    key = make_key()
    KeyStore(base.data_dir).set(KeyProvider.ANTHROPIC, SecretStr(key))
    assert main(["eval"], base_settings=base) == 0
    assert recording_eval.make_environment is not None

    # A private run points its settings' data folder into evals/private/work.
    private = dataclasses.replace(base, data_dir=tmp_path / "evals" / "private" / "work")
    environment = recording_eval.make_environment(private)

    statuses = {p.id: p.status() for p in environment.providers}
    assert statuses["anthropic_api"].available is True
    assert statuses["anthropic_api"].detail.endswith(
        f"ending \u2026{key[-4:]}. Reviews send the pull request's code to Anthropic."
    )
    assert statuses["openai_api"].available is False
