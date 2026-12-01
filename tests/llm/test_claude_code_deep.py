"""Claude Code's deep review: the exact read-only argv, the allowlisted env, and the fixed errors.

The real CLI is never run. `StubRunner` records what the adapter would have started.
"""

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from pr_evidence_reviewer.errors import (
    ProviderFailedError,
    ProviderInvalidOutputError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from pr_evidence_reviewer.llm import claude_code
from pr_evidence_reviewer.llm.base import AgentExplorer, StructuredRequest
from pr_evidence_reviewer.llm.claude_code import (
    ALLOWED_DEEP_FLAGS,
    DEEP_ARGV_REFUSED,
    DEEP_TOOLS,
    OLD_CLI_MESSAGE,
    ClaudeCodeProvider,
    build_argv,
    build_deep_argv,
    deep_environment,
)
from pr_evidence_reviewer.llm.cli_env import BASE_ENV_NAMES, WIN32_DEFAULT_PATHEXT
from pr_evidence_reviewer.llm.codex import CodexProvider
from pr_evidence_reviewer.llm.process import OutputTooLargeError, ProcessResult, ProcessTimeoutError
from tests.llm.fakes import StubRunner

pytestmark = pytest.mark.anyio

CLAUDE = "/usr/local/bin/claude"
PROMPT = "Assess each claim. Use only the read-only tools."
SCHEMA = '{"type":"object"}'

# Built from pieces so nothing here looks like a real credential.
KEY_CANARY = "sk-" + "ant-" + "canary" + "0" * 8
TOKEN_CANARY = "gh" + "p_" + "canary" + "1" * 8

FORBIDDEN_FLAGS = (
    "--add-dir",
    "--allowedTools",
    "--allowed-tools",
    "--dangerously-skip-permissions",
    "--allow-dangerously-skip-permissions",
    "--permission-mode",
    "--mcp-config",
    "--settings",
    "--plugin-dir",
    "--plugin-url",
    "--agents",
    "--agent",
    "--file",
    "--chrome",
    "--ide",
    "--bare",
    "-c",
    "--continue",
    "-r",
    "--resume",
    "--bg",
    "--background",
    "-d",
    "--debug",
    "--debug-file",
    "--verbose",
    "-w",
    "--worktree",
    "--tmux",
    "--cloud",
    "--environment",
    "--remote-control",
    "--teleport",
    "--from-pr",
    "--desktop",
    "--session-id",
    "--fork-session",
    "--brief",
    "--input-format",
    "--permission-prompt-tool",
    "--append-system-prompt",
    "--fallback-model",
    "--betas",
    "--include-hook-events",
    "--forward-subagent-text",
)


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claims: list[str]


REQUEST = StructuredRequest(
    system_prompt=PROMPT,
    user_content="<pr>Adds retry to uploads.</pr>",
    output_type=Answer,
)

ENVIRON = {
    "PATH": os.pathsep.join(["/usr/bin", "/bin"]),
    "HOME": "/home/reviewer",
    "CLAUDE_CONFIG_DIR": "/home/reviewer/.claude",
    "ANTHROPIC_API_KEY": KEY_CANARY,
    "GH_TOKEN": TOKEN_CANARY,
    "NODE_OPTIONS": "--require /home/reviewer/x.js",
    "RIPGREP_CONFIG_PATH": "/home/reviewer/rgrc",
    "ANTHROPIC_BASE_URL": "https://example.invalid",
}


def envelope(**overrides: Any) -> bytes:
    body: dict[str, Any] = {
        "type": "result",
        "is_error": False,
        "structured_output": {"claims": ["Adds retry to uploads."]},
        "modelUsage": {"claude-opus-5-5": {}},
    }
    body.update(overrides)
    return json.dumps(body).encode()


def ok(stdout: bytes | None = None) -> ProcessResult:
    return ProcessResult(returncode=0, stdout=envelope() if stdout is None else stdout, stderr=b"")


def provider(
    result: ProcessResult | Exception, **kwargs: Any
) -> tuple[ClaudeCodeProvider, StubRunner]:
    runner = StubRunner(result)
    kwargs.setdefault("environ", ENVIRON)
    return ClaudeCodeProvider(which=lambda _: CLAUDE, runner=runner, **kwargs), runner


async def explore(
    claude: ClaudeCodeProvider, workdir: Path, *, timeout: float = 30, limit: int = 5000
) -> Answer:
    result = await claude.explore_structured(
        REQUEST, workdir, timeout=timeout, max_output_bytes=limit
    )
    return result.output


def expected_argv(model: str | None = None) -> list[str]:
    argv = [
        CLAUDE,
        "--print",
        "--output-format",
        "json",
        "--tools",
        "Read,Grep,Glob",
        "--restricted",
        "--safe-mode",
        "--permission-prompts",
        "none",
        "--strict-mcp-config",
        "--setting-sources",
        "",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--system-prompt",
        PROMPT,
        "--json-schema",
        SCHEMA,
    ]
    return [*argv, "--model", model] if model else argv


# --- argv (FR3, FR5, AC1, AC2, T3, T9) ---------------------------------------------------------


@pytest.mark.parametrize("model", [None, "sonnet"])
def test_deep_argv_is_exactly_the_planned_list(model: str | None) -> None:
    assert build_deep_argv(CLAUDE, PROMPT, SCHEMA, model) == expected_argv(model)


def test_the_tools_are_only_read_grep_and_glob() -> None:
    argv = build_deep_argv(CLAUDE, PROMPT, SCHEMA, None)

    assert argv[argv.index("--tools") + 1].split(",") == ["Read", "Grep", "Glob"]
    assert DEEP_TOOLS == ("Read", "Grep", "Glob")


def test_safe_mode_turns_off_claude_md_plugins_and_hooks() -> None:
    assert "--safe-mode" in build_deep_argv(CLAUDE, PROMPT, SCHEMA, None)


@pytest.mark.parametrize("model", [None, "claude-opus-5-5"])
def test_every_flag_is_on_the_allowlist(model: str | None) -> None:
    argv = build_deep_argv(CLAUDE, PROMPT, SCHEMA, model)

    flags = [token for token in argv[1:] if token.startswith("-")]

    assert flags
    assert set(flags) <= ALLOWED_DEEP_FLAGS


def test_a_flag_off_the_allowlist_is_refused_at_run_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit F5: the allowlist is enforced by the adapter, not only by these tests."""
    monkeypatch.setattr(claude_code, "ALLOWED_DEEP_FLAGS", ALLOWED_DEEP_FLAGS - {"--restricted"})

    with pytest.raises(ProviderUnavailableError) as raised:
        build_deep_argv(CLAUDE, PROMPT, SCHEMA, None)

    assert str(raised.value) == DEEP_ARGV_REFUSED


def test_no_positional_prompt_follows_the_flags() -> None:
    argv = build_deep_argv(CLAUDE, PROMPT, SCHEMA, "sonnet")
    takes_value = {
        "--output-format",
        "--tools",
        "--permission-prompts",
        "--setting-sources",
        "--system-prompt",
        "--json-schema",
        "--model",
    }

    position = 1
    while position < len(argv):
        assert argv[position] in ALLOWED_DEEP_FLAGS
        position += 2 if argv[position] in takes_value else 1


@pytest.mark.parametrize("flag", FORBIDDEN_FLAGS)
def test_forbidden_flags_are_absent(flag: str) -> None:
    for model in (None, "sonnet"):
        argv = build_deep_argv(CLAUDE, PROMPT, SCHEMA, model)
        assert flag not in argv
        assert flag not in ALLOWED_DEEP_FLAGS


def test_permission_prompts_are_never_sent_to_a_host() -> None:
    argv = build_deep_argv(CLAUDE, PROMPT, SCHEMA, None)

    assert argv[argv.index("--permission-prompts") + 1] == "none"
    assert "host" not in argv


@pytest.mark.parametrize(
    "model", ["sonnet", "claude-opus-5-5", "claude-sonnet-4-5[1m]", "us.anthropic.claude:1"]
)
def test_ordinary_model_names_are_passed(model: str) -> None:
    argv = build_deep_argv(CLAUDE, PROMPT, SCHEMA, model)

    assert argv[-2:] == ["--model", model]


@pytest.mark.parametrize(
    "model", ["-d", "--debug", " sonnet", "sonnet x", "a;b", "../x", ".hidden", "sonnet\n", "é"]
)
def test_a_model_name_that_could_read_as_a_flag_is_refused(model: str) -> None:
    with pytest.raises(ProviderUnavailableError) as raised:
        build_deep_argv(CLAUDE, PROMPT, SCHEMA, model)

    assert raised.value.message == (
        "The model name set for Claude Code isn't valid, so a deep review can't start. "
        "Fix the model name, then try again."
    )


def test_standard_argv_is_unchanged() -> None:
    assert build_argv(CLAUDE, PROMPT, SCHEMA, "sonnet") == [
        CLAUDE,
        "--print",
        "--output-format",
        "json",
        "--tools",
        "",
        "--strict-mcp-config",
        "--setting-sources",
        "",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--system-prompt",
        PROMPT,
        "--json-schema",
        SCHEMA,
        "--model",
        "sonnet",
    ]


# --- environment (AC2, T9) ---------------------------------------------------------------------


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_env_keeps_only_allowlisted_names(platform: str) -> None:
    env = deep_environment(ENVIRON, platform)

    allowed = BASE_ENV_NAMES | {"CLAUDE_CONFIG_DIR", "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
    assert {name.upper() for name in env} <= allowed
    for canary in ("ANTHROPIC_API_KEY", "GH_TOKEN", "NODE_OPTIONS", "RIPGREP_CONFIG_PATH"):
        assert canary not in env
    assert KEY_CANARY not in env.values()
    assert TOKEN_CANARY not in env.values()
    assert env["CLAUDE_CONFIG_DIR"] == "/home/reviewer/.claude"


def test_posix_path_drops_relative_and_empty_entries() -> None:
    env = deep_environment({"PATH": "/usr/bin::.:bin:./x:/bin:"}, "linux")

    assert env == {"PATH": "/usr/bin:/bin"}


def test_windows_path_drops_relative_and_empty_entries_and_skips_the_cwd() -> None:
    environ = {"Path": r"C:\Windows\System32;;.;tools;\rooted;C:relative;C:\bin;\\host\share\bin"}

    env = deep_environment(environ, "win32")

    assert env == {
        "Path": r"C:\Windows\System32;C:\bin;\\host\share\bin",
        "PATHEXT": WIN32_DEFAULT_PATHEXT,
        "NoDefaultCurrentDirectoryInExePath": "1",
    }


def test_windows_cwd_lookup_switch_cannot_be_overridden() -> None:
    env = deep_environment({"NoDefaultCurrentDirectoryInExePath": "0"}, "win32")

    assert env == {"PATHEXT": WIN32_DEFAULT_PATHEXT, "NoDefaultCurrentDirectoryInExePath": "1"}


def test_posix_never_gets_the_windows_switch() -> None:
    assert deep_environment({}, "linux") == {}


# --- the run (AC1, AC2, T6, T9) ----------------------------------------------------------------


async def test_returns_the_validated_output(tmp_path: Path) -> None:
    claude, _ = provider(ok())

    result = await claude.explore_structured(REQUEST, tmp_path, timeout=30, max_output_bytes=5000)

    assert result.output == Answer(claims=["Adds retry to uploads."])
    assert result.provider == "claude_code"
    assert result.model == "claude-opus-5-5"


async def test_runs_the_deep_argv_in_the_working_copy(tmp_path: Path) -> None:
    (tmp_path / "src.py").write_text("x = 1\n", encoding="utf-8")
    claude, runner = provider(ok(), model="sonnet")

    await explore(claude, tmp_path, timeout=12, limit=3456)

    assert runner.argv[:-4] == expected_argv("sonnet")[:-4]
    assert json.loads(runner.argv[runner.argv.index("--json-schema") + 1]) == (
        Answer.model_json_schema()
    )
    assert runner.argv[-2:] == ["--model", "sonnet"]
    assert runner.cwd == tmp_path
    assert runner.cwd_contents == ["src.py"]
    assert runner.timeout == 12
    assert runner.max_output_bytes == 3456
    assert runner.stdin == REQUEST.user_content.encode()
    assert "--add-dir" not in runner.argv


async def test_kills_the_whole_process_tree_after_the_run(tmp_path: Path) -> None:
    claude, runner = provider(ok())

    await explore(claude, tmp_path)

    assert runner.kill_tree_after_run is True


async def test_standard_review_is_left_as_it_was(tmp_path: Path) -> None:
    claude, runner = provider(ok())

    await claude.complete_structured(REQUEST)

    assert runner.kill_tree_after_run is False
    assert runner.env is None
    assert runner.argv[runner.argv.index("--tools") + 1] == ""


async def test_the_runner_always_gets_an_allowlisted_env_dict(tmp_path: Path) -> None:
    claude, runner = provider(ok())

    await explore(claude, tmp_path)

    assert isinstance(runner.env, dict)
    assert runner.env == deep_environment(ENVIRON, sys.platform)


async def test_an_empty_environment_is_still_passed_as_a_dict(tmp_path: Path) -> None:
    claude, runner = provider(ok(), environ={})

    await explore(claude, tmp_path)

    assert isinstance(runner.env, dict)


async def test_a_program_in_the_start_folder_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = StubRunner(ok())
    claude = ClaudeCodeProvider(which=lambda _: str(tmp_path / "claude.exe"), runner=runner)

    with pytest.raises(ProviderUnavailableError, match="isn't trusted"):
        await explore(claude, tmp_path)
    assert runner.argv == []


async def test_a_bad_model_name_never_starts_the_cli(tmp_path: Path) -> None:
    claude, runner = provider(ok(), model="--debug-file")

    with pytest.raises(ProviderUnavailableError):
        await explore(claude, tmp_path)
    assert runner.argv == []


# --- fixed errors (FR8) ------------------------------------------------------------------------


def assert_detached(error: BaseException) -> None:
    """Nothing the CLI said rides along in the exception chain."""
    assert error.__cause__ is None
    assert error.__context__ is None


async def test_timeout_names_the_deep_review_limit(tmp_path: Path) -> None:
    claude, _ = provider(ProcessTimeoutError())

    with pytest.raises(ProviderTimeoutError) as raised:
        await explore(claude, tmp_path, timeout=7)

    assert raised.value.message == (
        "Claude Code didn't finish the deep review within 7 seconds. "
        "Try again, or run a standard review."
    )
    assert_detached(raised.value)


async def test_an_old_cli_without_the_read_only_flags_fails_closed(tmp_path: Path) -> None:
    stderr = b"error: unknown option '--restricted'\n(Did you mean --resume?)"
    claude, _ = provider(ProcessResult(returncode=1, stdout=b"", stderr=stderr))

    with pytest.raises(ProviderUnavailableError) as raised:
        await explore(claude, tmp_path)

    assert raised.value.message == OLD_CLI_MESSAGE
    assert OLD_CLI_MESSAGE == (
        "This Claude Code version can't run a read-only deep review. "
        "Run `claude update`, then try again."
    )
    assert_detached(raised.value)


async def test_unknown_option_wins_over_other_markers(tmp_path: Path) -> None:
    stderr = b"error: unknown option '--safe-mode' (authentication)"
    claude, _ = provider(ProcessResult(returncode=1, stdout=b"", stderr=stderr))

    with pytest.raises(ProviderUnavailableError, match="claude update"):
        await explore(claude, tmp_path)


async def test_signed_out_cli_explains_how_to_sign_in(tmp_path: Path) -> None:
    stdout = envelope(is_error=True, result="Not logged in · Please run /login")
    claude, _ = provider(ProcessResult(returncode=1, stdout=stdout, stderr=b""))

    with pytest.raises(ProviderUnavailableError, match="isn't signed in") as raised:
        await explore(claude, tmp_path)
    assert_detached(raised.value)


async def test_too_much_output_is_invalid(tmp_path: Path) -> None:
    claude, _ = provider(OutputTooLargeError())

    with pytest.raises(ProviderInvalidOutputError, match="more output than expected") as raised:
        await explore(claude, tmp_path)
    assert_detached(raised.value)


async def test_a_cli_that_cannot_start_hides_the_os_error(tmp_path: Path) -> None:
    claude, _ = provider(FileNotFoundError(2, "missing", str(tmp_path / "secret-name")))

    with pytest.raises(ProviderUnavailableError, match="couldn't be started") as raised:
        await explore(claude, tmp_path)
    assert_detached(raised.value)


async def test_off_schema_output_carries_none_of_the_reply(tmp_path: Path) -> None:
    reply = envelope(structured_output={"claims": "INJECTED-REPLY-TEXT"})
    claude, _ = provider(ok(reply))

    with pytest.raises(ProviderInvalidOutputError) as raised:
        await explore(claude, tmp_path)

    assert "INJECTED-REPLY-TEXT" not in str(raised.value)
    assert_detached(raised.value)


async def test_a_non_zero_exit_is_a_failure(tmp_path: Path) -> None:
    claude, _ = provider(ProcessResult(returncode=2, stdout=b"", stderr=b"boom"))

    with pytest.raises(ProviderFailedError, match="exit code 2"):
        await explore(claude, tmp_path)


# --- the explorer protocol ---------------------------------------------------------------------


def test_only_claude_code_is_an_agent_explorer() -> None:
    assert isinstance(ClaudeCodeProvider(which=lambda _: CLAUDE), AgentExplorer)
    assert not isinstance(CodexProvider(which=lambda _: None), AgentExplorer)
