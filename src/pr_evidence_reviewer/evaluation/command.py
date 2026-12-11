"""`prev eval`: load and check the case set, run it, write the report, print paths and numbers.

Exit codes: 0 when the run completes (even with skipped or errored cases), 2 for bad input (a case
set that doesn't check out, or a provider that can't be used), 1 for an unexpected failure or a
report that couldn't be written, 130 when interrupted. Nothing is written until every case has run.

For a private case set, the run's caches and temp files are redirected under `evals/private/`
(`boundary.output_policy`), and failures print only the error's class, never its text.
"""

import asyncio
import contextlib
import dataclasses
import logging
import os
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TextIO

from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.domain.verdicts import ReviewMode
from pr_evidence_reviewer.errors import (
    DeepReviewUnsupportedError,
    ProviderUnavailableError,
    UnknownProviderError,
)
from pr_evidence_reviewer.evaluation.boundary import EvalBoundaryError, OutputPolicy, output_policy
from pr_evidence_reviewer.evaluation.case_sets import (
    CaseSelector,
    CaseSet,
    EvalInputError,
    load_case_set,
)
from pr_evidence_reviewer.evaluation.cases import Split
from pr_evidence_reviewer.evaluation.report import (
    build_report,
    headline,
    tool_commit,
    write_report,
)
from pr_evidence_reviewer.evaluation.runner import (
    NOT_OWNER_REVIEWED,
    CaseOutcome,
    EvalEnvironment,
    EvalRun,
    EvalRunner,
    skipped_outcome,
)
from pr_evidence_reviewer.llm.base import LLMProvider
from pr_evidence_reviewer.llm.gemini import PROVIDER_ID as GEMINI_ID
from pr_evidence_reviewer.llm.gemini_api import VENDOR as GEMINI_API_VENDOR
from pr_evidence_reviewer.llm.selection import EXPLICIT_ONLY_IDS
from pr_evidence_reviewer.observability.logging import quiet_http_loggers

logger = logging.getLogger(__name__)

ModeChoice = Literal["standard", "deep", "both"]
MODES: dict[ModeChoice, tuple[ReviewMode, ...]] = {
    "standard": ("standard",),
    "deep": ("deep",),
    "both": ("standard", "deep"),
}
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BAD_INPUT = 2
EXIT_INTERRUPTED = 130
INTERRUPTED = "Interrupted: no report written."
TEMP_VARIABLES = ("TMP", "TEMP", "TMPDIR")
# Raised only while choosing the provider, before any case runs.
PROVIDER_CHOICE_ERRORS = (
    UnknownProviderError,
    ProviderUnavailableError,
    DeepReviewUnsupportedError,
)

# Providers that may keep or reuse what they're sent outside our folders, with no way to turn it
# off here: the Gemini CLI keeps every session under ~/.gemini, and on Google's free tier the
# Gemini API may use prompts to improve Google's products (threat T8). A private run doesn't use
# them unless the person accepts that with --allow-provider-history.
PROVIDERS_WITH_HISTORY = frozenset({GEMINI_ID, GEMINI_API_VENDOR.provider_id})
HISTORY_REFUSAL = (
    "Can't run the evaluation: the Gemini CLI keeps a history of every session in your home "
    "folder, and on Google's free tier the Gemini API may use what you send to improve Google's "
    "products, so neither is used for private cases. Choose another provider with --provider, or "
    "add --allow-provider-history to accept that."
)

EnvironmentFactory = Callable[[Settings], EvalEnvironment]


@dataclass(frozen=True)
class EvalOptions:
    cases: str = "public"
    split: Split = "tuning"
    mode: ModeChoice = "standard"
    provider: str | None = None
    include_unreviewed: bool = False
    limit: int | None = None
    allow_provider_history: bool = False


def run_eval_command(
    options: EvalOptions,
    settings: Settings,
    make_environment: EnvironmentFactory,
    *,
    out: TextIO | None = None,
    err: TextIO | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    # httpx logs request URLs at INFO, and every GitHub URL names the repository.
    quiet_http_loggers()
    try:
        return _load_and_run(options, settings, make_environment, out, err, clock, now)
    except KeyboardInterrupt:
        print(INTERRUPTED, file=err)
        return EXIT_INTERRUPTED


def _load_and_run(
    options: EvalOptions,
    settings: Settings,
    make_environment: EnvironmentFactory,
    out: TextIO,
    err: TextIO,
    clock: Callable[[], float],
    now: Callable[[], datetime],
) -> int:
    try:
        case_set = load_case_set(_selector(options), settings.evals_dir)
        policy = output_policy(case_set.visibility, settings)
    except EvalInputError as error:
        print(error.message, file=err)
        return EXIT_BAD_INPUT
    except EvalBoundaryError as error:
        print(str(error), file=err)
        return EXIT_BAD_INPUT
    except Exception as error:
        # Fail closed: whether the set is private isn't known yet, so only the class is shown.
        print(_failed(error), file=err)
        return EXIT_FAILED
    if _refuses_provider_history(options, policy):
        print(HISTORY_REFUSAL, file=err)
        return EXIT_BAD_INPUT
    return _run(options, case_set, policy, make_environment, out, err, clock, now)


def _run(
    options: EvalOptions,
    case_set: CaseSet,
    policy: OutputPolicy,
    make_environment: EnvironmentFactory,
    out: TextIO,
    err: TextIO,
    clock: Callable[[], float],
    now: Callable[[], datetime],
) -> int:
    modes = MODES[options.mode]
    try:
        with private_temp(policy.temp_dir):
            run = _execute(options, case_set, policy, make_environment, modes, clock, err)
    except PROVIDER_CHOICE_ERRORS as error:
        print(f"Can't run the evaluation: {error.message}", file=err)
        return EXIT_BAD_INPUT
    except Exception as error:
        _report_unexpected(error, policy, err)
        return EXIT_FAILED

    try:
        report = build_report(
            [*run.outcomes, *_held_back(case_set, modes)],
            provider=run.provider,
            model=run.model,
            modes=modes,
            split=case_set.split,
            visibility=case_set.visibility,
            created_at=now(),
            tool_commit=tool_commit(),
        )
        numbers = headline(report)
    except Exception as error:
        _report_unexpected(error, policy, err)
        return EXIT_FAILED
    try:
        paths = write_report(report, policy.results_dir)
    except OSError:
        print("Couldn't write the report. Check that the results folder is writable.", file=err)
        return EXIT_FAILED
    for line in [str(paths.markdown), str(paths.json), *numbers]:
        print(line, file=out)
    logger.info(
        "Eval run finished",
        extra={
            "case_set": case_set.visibility,
            "modes": list(modes),
            "results": {
                mode: result.counts.model_dump() for mode, result in report.results.items()
            },
        },
    )
    return EXIT_OK


def _execute(
    options: EvalOptions,
    case_set: CaseSet,
    policy: OutputPolicy,
    make_environment: EnvironmentFactory,
    modes: tuple[ReviewMode, ...],
    clock: Callable[[], float],
    err: TextIO,
) -> EvalRun:
    environment = make_environment(policy.settings)
    _show_saved_key(environment.providers, options.provider, err)
    if policy.visibility == "private" and not options.allow_provider_history:
        # Not offered for the automatic choice either; a named one was refused earlier.
        kept = [p for p in environment.providers if p.id not in PROVIDERS_WITH_HISTORY]
        environment = dataclasses.replace(environment, providers=kept)
    logger.info(
        "Eval run started",
        extra={
            "case_set": case_set.visibility,
            "split": case_set.split,
            "modes": list(modes),
            "cases": len(case_set.cases),
            "held_back": len(case_set.held_back),
        },
    )
    runner = EvalRunner(environment, policy.settings, log_ids=policy.log_ids, clock=clock)
    return asyncio.run(runner.run(case_set.cases, modes, options.provider))


def _show_saved_key(providers: Sequence[LLMProvider], provider_id: str | None, err: TextIO) -> None:
    """For a named API-key provider, print its ready status: the model and the last four characters
    of the key it will use, so a key swapped in by another account is noticed (threat T4)."""
    if provider_id not in EXPLICIT_ONLY_IDS:
        return
    chosen = next((provider for provider in providers if provider.id == provider_id), None)
    status = chosen.status() if chosen is not None else None
    if chosen is not None and status is not None and status.available:
        print(f"{chosen.name}: {status.detail}", file=err)


def _held_back(case_set: CaseSet, modes: tuple[ReviewMode, ...]) -> list[CaseOutcome]:
    return [
        skipped_outcome(case, mode, NOT_OWNER_REVIEWED)
        for mode in modes
        for case in case_set.held_back
    ]


def _report_unexpected(error: Exception, policy: OutputPolicy, err: TextIO) -> None:
    if policy.visibility == "public":
        # Logged with its traceback through the redacting handler; public cases only.
        logger.exception("Eval failed")
    # A private run's error text or traceback could quote a private case, so only the class.
    print(_failed(error), file=err)


def _failed(error: BaseException) -> str:
    return f"Eval failed ({type(error).__name__})."


def _refuses_provider_history(options: EvalOptions, policy: OutputPolicy) -> bool:
    return (
        policy.visibility == "private"
        and not options.allow_provider_history
        and options.provider in PROVIDERS_WITH_HISTORY
    )


def _selector(options: EvalOptions) -> CaseSelector:
    return CaseSelector(
        cases=options.cases,
        split=options.split,
        include_unreviewed=options.include_unreviewed,
        limit=options.limit,
    )


@contextlib.contextmanager
def private_temp(temp_dir: Path | None) -> Iterator[None]:
    """Point this process's temp folder (and the one provider CLIs inherit) at `temp_dir`."""
    if temp_dir is None:
        yield
        return
    temp_dir.mkdir(parents=True, exist_ok=True)
    saved_tempdir = tempfile.tempdir
    saved_env = {name: os.environ.get(name) for name in TEMP_VARIABLES}
    tempfile.tempdir = str(temp_dir)
    for name in TEMP_VARIABLES:
        os.environ[name] = str(temp_dir)
    try:
        yield
    finally:
        tempfile.tempdir = saved_tempdir
        for name, value in saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
