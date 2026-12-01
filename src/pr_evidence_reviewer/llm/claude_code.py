"""Claude Code CLI adapter: uses the person's own signed-in Claude Code, so the runner holds no key.

Standard review runs the CLI headless with every tool disabled, no MCP servers, no settings files
(so no hooks), no skills, and no saved session. It runs in an empty temporary directory, never
inside a checkout. The prompt goes in on stdin, so PR text never touches the command line.

Deep review (`explore_structured`) runs inside a private working copy of the pull request with only
the read-only Read, Grep and Glob tools. `--restricted` confines them to that folder and removes
every tool that runs code, `--safe-mode` keeps out CLAUDE.md files, plugins and hooks from outside
the copy, and anything that would ask for permission is refused. The argv is fixed and checked
against `ALLOWED_DEEP_FLAGS`, the environment is an allowlist, and the whole process tree is killed
when the run ends.
"""

import contextlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from pr_evidence_reviewer.errors import (
    ProviderFailedError,
    ProviderInvalidOutputError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ReviewerError,
)
from pr_evidence_reviewer.llm.base import (
    ProviderStatus,
    StructuredRequest,
    StructuredResult,
    Usage,
    validate_output,
)
from pr_evidence_reviewer.llm.cli_env import read_only_environment, refuse_if_in_start_folder
from pr_evidence_reviewer.llm.process import (
    AsyncProcessRunner,
    OutputTooLargeError,
    ProcessResult,
    ProcessRunner,
    ProcessTimeoutError,
)

logger = logging.getLogger(__name__)

PROVIDER_ID = "claude_code"
PROVIDER_NAME = "Claude Code"
DEFAULT_TIMEOUT_SECONDS = 300.0
DEFAULT_MAX_OUTPUT_BYTES = 2 * 1024 * 1024
INSTALL_HINT = "Install Claude Code from https://claude.com/claude-code, sign in, then try again."
SIGN_IN_HINT = "Run `claude` in a terminal and sign in, then try again."
_SIGNED_OUT_MARKERS = ("not logged in", "please run /login", "invalid api key", "authentication")
# Batch files re-parse their arguments through cmd.exe, which would mangle the JSON Schema argument.
_SHELL_WRAPPERS = frozenset({".cmd", ".bat"})

# Deep review: the only built-in tools that exist for the agent. None of them writes or runs code.
DEEP_TOOLS = ("Read", "Grep", "Glob")
# Every flag the deep argv may hold (threat T9). Anything else, such as --add-dir, --allowedTools
# (a pre-approval, not a restriction), --bg, --debug-file or --permission-mode, is never passed.
ALLOWED_DEEP_FLAGS = frozenset(
    {
        "--print",
        "--output-format",
        "--tools",
        "--restricted",
        "--safe-mode",
        "--permission-prompts",
        "--strict-mcp-config",
        "--setting-sources",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--system-prompt",
        "--json-schema",
        "--model",
    }
)
# Where a custom sign-in lives. API keys and base URLs stay out, so a deep review uses the sign-in.
DEEP_ENV_NAMES = ("CLAUDE_CONFIG_DIR",)
# A model name can't start with "-", so it can never be read as a flag.
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]*")
_UNKNOWN_OPTION_MARKER = "unknown option"
OLD_CLI_MESSAGE = (
    "This Claude Code version can't run a read-only deep review. "
    "Run `claude update`, then try again."
)
DEEP_ARGV_REFUSED = (
    "Claude Code's deep review command didn't pass its safety check, so it wasn't started. "
    "Run a standard review instead."
)
# Deep flags followed by a value; every other token after the executable must be an allowed flag.
_DEEP_FLAGS_WITH_VALUES = frozenset(
    {
        "--output-format",
        "--tools",
        "--permission-prompts",
        "--setting-sources",
        "--system-prompt",
        "--json-schema",
        "--model",
    }
)
BAD_MODEL_MESSAGE = (
    "The model name set for Claude Code isn't valid, so a deep review can't start. "
    "Fix the model name, then try again."
)


def build_argv(
    executable: str, system_prompt: str, schema_json: str, model: str | None
) -> list[str]:
    argv = [
        executable,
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
        system_prompt,
        "--json-schema",
        schema_json,
    ]
    if model:
        argv += ["--model", model]
    return argv


def deep_flags(argv: list[str]) -> list[str]:
    """Every token of a deep argv that isn't the executable or a flag's value."""
    flags: list[str] = []
    tokens = iter(argv[1:])
    for token in tokens:
        flags.append(token)
        if token in _DEEP_FLAGS_WITH_VALUES:
            next(tokens, None)
    return flags


def build_deep_argv(
    executable: str, system_prompt: str, schema_json: str, model: str | None
) -> list[str]:
    """The fixed deep-review command line. Tests assert it token for token."""
    argv = [
        executable,
        "--print",
        "--output-format",
        "json",
        "--tools",
        ",".join(DEEP_TOOLS),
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
        system_prompt,
        "--json-schema",
        schema_json,
    ]
    if model:
        if _MODEL_NAME.fullmatch(model) is None:
            raise ProviderUnavailableError(BAD_MODEL_MESSAGE)
        argv += ["--model", model]
    # Fail closed: a flag that isn't on the allowlist never reaches the CLI (threat T9, audit F5).
    if not set(deep_flags(argv)) <= ALLOWED_DEEP_FLAGS:
        raise ProviderUnavailableError(DEEP_ARGV_REFUSED)
    return argv


def deep_environment(environ: Mapping[str, str], platform: str) -> dict[str, str]:
    """The read-only child environment (see `read_only_environment`) plus Claude Code's sign-in."""
    return read_only_environment(environ, DEEP_ENV_NAMES, platform)


@dataclass(frozen=True)
class _DeepRun:
    timeout: float
    max_output_bytes: int
    env: dict[str, str]


class ClaudeCodeProvider:
    id = PROVIDER_ID
    name = PROVIDER_NAME

    def __init__(
        self,
        which: Callable[[str], str | None] = shutil.which,
        runner: ProcessRunner | None = None,
        model: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._which = which
        self._runner = runner or AsyncProcessRunner()
        self._model = model
        self._timeout = timeout
        self._max_output_bytes = max_output_bytes
        self._environ = os.environ if environ is None else environ

    def status(self) -> ProviderStatus:
        try:
            executable = self._executable()
        except ProviderUnavailableError as error:
            return ProviderStatus(id=self.id, name=self.name, available=False, detail=error.message)
        return ProviderStatus(
            id=self.id, name=self.name, available=True, detail=f"Found at {executable}."
        )

    async def complete_structured[T: BaseModel](
        self, request: StructuredRequest[T]
    ) -> StructuredResult[T]:
        argv = build_argv(
            self._executable(), request.system_prompt, request.json_schema_text(), self._model
        )
        with tempfile.TemporaryDirectory(prefix="prev-llm-", ignore_cleanup_errors=True) as cwd:
            result = await self._run(argv, request.user_content.encode("utf-8"), Path(cwd))
        return self._parse(result, request.output_type)

    async def explore_structured[T: BaseModel](
        self,
        request: StructuredRequest[T],
        workdir: Path,
        *,
        timeout: float,
        max_output_bytes: int,
    ) -> StructuredResult[T]:
        """Deep review: let the agent read `workdir` with read-only tools, then validate its reply.

        Every error is raised outside an `except` block and carries a fixed message, so no stderr,
        path or model output rides along in the exception chain.
        """
        executable = self._executable()
        refuse_if_in_start_folder(executable, self.name)
        argv = build_deep_argv(
            executable, request.system_prompt, request.json_schema_text(), self._model
        )
        deep = _DeepRun(timeout, max_output_bytes, deep_environment(self._environ, sys.platform))
        result = await self._run(argv, request.user_content.encode("utf-8"), workdir, deep)
        return self._parse(result, request.output_type, deep=True)

    def _executable(self) -> str:
        executable = self._which("claude")
        if executable is None:
            raise ProviderUnavailableError(f"Claude Code isn't installed. {INSTALL_HINT}")
        if Path(executable).suffix.lower() in _SHELL_WRAPPERS:
            raise ProviderUnavailableError(
                "This Claude Code install runs through a batch file, which can't be called safely. "
                "Install the native build from https://claude.com/claude-code, then try again."
            )
        return executable

    async def _run(
        self, argv: list[str], stdin: bytes, cwd: Path, deep: _DeepRun | None = None
    ) -> ProcessResult:
        failure: ReviewerError
        try:
            if deep is None:
                return await self._runner.run(
                    argv,
                    stdin=stdin,
                    cwd=cwd,
                    timeout=self._timeout,
                    max_output_bytes=self._max_output_bytes,
                )
            return await self._runner.run(
                argv,
                stdin=stdin,
                cwd=cwd,
                timeout=deep.timeout,
                max_output_bytes=deep.max_output_bytes,
                env=deep.env,
                kill_tree_after_run=True,
            )
        except ProcessTimeoutError:
            failure = ProviderTimeoutError(self._timeout_message(deep))
        except OutputTooLargeError:
            failure = ProviderInvalidOutputError(
                "Claude Code returned more output than expected. Try again."
            )
        except OSError:
            failure = ProviderUnavailableError(f"Claude Code couldn't be started. {INSTALL_HINT}")
        # Raised here, after the except block, so the cause (which may name a path) isn't chained.
        raise failure

    def _timeout_message(self, deep: _DeepRun | None) -> str:
        if deep is None:
            return f"Claude Code didn't finish within {self._timeout:.0f} seconds. Try again."
        return (
            f"Claude Code didn't finish the deep review within {deep.timeout:.0f} seconds. "
            "Try again, or run a standard review."
        )

    def _parse[T: BaseModel](
        self, result: ProcessResult, output_type: type[T], *, deep: bool = False
    ) -> StructuredResult[T]:
        envelope = _decode(result.stdout)
        if result.returncode != 0 or envelope is None or envelope.get("is_error"):
            raise self._failure(result, envelope, deep=deep)
        if "structured_output" not in envelope:
            raise ProviderInvalidOutputError(
                "Claude Code replied without the structured result. Try again."
            )
        raw = envelope["structured_output"]
        output = (
            _validated_detached(raw, output_type)
            if deep
            else validate_output(raw, output_type, self.name)
        )
        return StructuredResult(
            output=output, provider=self.id, model=_model(envelope), usage=_usage(envelope)
        )

    def _failure(
        self, result: ProcessResult, envelope: dict[str, Any] | None, *, deep: bool = False
    ) -> ProviderFailedError | ProviderUnavailableError | ProviderInvalidOutputError:
        stderr = result.stderr.decode("utf-8", "replace")
        # An older CLI that lacks a read-only flag fails closed with a fixed message. Only stderr
        # counts here: the envelope's text can come from the model.
        if deep and _UNKNOWN_OPTION_MARKER in stderr.lower():
            return ProviderUnavailableError(OLD_CLI_MESSAGE)
        detail = str((envelope or {}).get("result", "")) + stderr
        if any(marker in detail.lower() for marker in _SIGNED_OUT_MARKERS):
            return ProviderUnavailableError(f"Claude Code isn't signed in. {SIGN_IN_HINT}")
        logger.warning(
            "Claude Code failed",
            extra={"returncode": result.returncode, "stderr_bytes": len(result.stderr)},
        )
        if result.returncode == 0 and envelope is None:
            return ProviderInvalidOutputError("Claude Code returned a reply that couldn't be read.")
        return ProviderFailedError(
            f"Claude Code stopped with an error (exit code {result.returncode}). Try again."
        )


def _validated_detached[T: BaseModel](raw: object, output_type: type[T]) -> T:
    """Validate a deep-review reply. A pydantic error quotes the reply, so it's never chained."""
    with contextlib.suppress(ValidationError):
        return output_type.model_validate(raw)
    raise ProviderInvalidOutputError(
        f"{PROVIDER_NAME} returned a reply that didn't match the expected format. Try again."
    )


def _decode(stdout: bytes) -> dict[str, Any] | None:
    try:
        envelope = json.loads(stdout)
    except (UnicodeDecodeError, ValueError):
        return None
    return envelope if isinstance(envelope, dict) else None


def _model(envelope: dict[str, Any]) -> str | None:
    models = envelope.get("modelUsage")
    if isinstance(models, dict) and models:
        return str(next(iter(models)))
    return None


def _usage(envelope: dict[str, Any]) -> Usage:
    raw = envelope.get("usage")
    usage: dict[str, Any] = raw if isinstance(raw, dict) else {}
    cost = envelope.get("total_cost_usd")
    input_parts = [
        _int_or_none(usage.get(key))
        for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    ]
    counted = [part for part in input_parts if part is not None]
    return Usage(
        input_tokens=sum(counted) if counted else None,
        output_tokens=_int_or_none(usage.get("output_tokens")),
        cost_usd=float(cost) if isinstance(cost, int | float) else None,
    )


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
