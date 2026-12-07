"""The `prev` command."""

import argparse
import dataclasses
import sys
from collections.abc import Callable, Sequence

import uvicorn

from pr_evidence_reviewer import __version__
from pr_evidence_reviewer.api.app import create_app
from pr_evidence_reviewer.checkout.cache import CheckoutCache, ClearResult
from pr_evidence_reviewer.config import DEFAULT_HOST, DEFAULT_OLLAMA_URL, DEFAULT_PORT, Settings
from pr_evidence_reviewer.errors import CheckoutUnavailableError
from pr_evidence_reviewer.evaluation.command import EvalOptions, run_eval_command
from pr_evidence_reviewer.evaluation.runner import EvalEnvironment
from pr_evidence_reviewer.github.archive import GitHubArchiveSource
from pr_evidence_reviewer.github.client import GitHubClient
from pr_evidence_reviewer.github.token import GhCliTokenProvider
from pr_evidence_reviewer.llm.ollama import OllamaSettingsError, ollama_endpoint
from pr_evidence_reviewer.llm.selection import default_providers
from pr_evidence_reviewer.observability.logging import configure_logging

NON_LOOPBACK_WARNING = (
    "Warning: binding to {host} makes the reviewer reachable from other machines. "
    "It reads GitHub with your gh sign-in, so keep it on 127.0.0.1 unless you know you need this."
)
OLLAMA_REMOTE_WARNING = (
    "Warning: Ollama at {host} is on another machine, so reviews will send the pull request's code "
    "there{how}. Prefer https."
)
UNENCRYPTED = " unencrypted"

Server = Callable[[Settings], None]
EvalEnvironmentFactory = Callable[[Settings], EvalEnvironment]

EVAL_DESCRIPTION = (
    "Run the reviewer over labeled pull requests and write a metrics report (Markdown and JSON). "
    "Each case's labeled claims are checked at its labeled head commit; claims aren't extracted "
    "again. Public results go to evals/public/results/. Results from evals/private/ or any other "
    "folder go to evals/private/results/ and stay there."
)


def _run_uvicorn(settings: Settings) -> None:
    # log_config=None: uvicorn keeps its loggers unconfigured, so they reach our JSON handler.
    # proxy_headers=False: X-Forwarded-For can't rewrite the peer the settings guards check.
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        proxy_headers=False,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prev", description="PR Evidence Reviewer local runner.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="Start the reviewer on localhost.")
    serve.add_argument(
        "--host", default=DEFAULT_HOST, help=f"Interface to bind (default {DEFAULT_HOST})."
    )
    serve.add_argument(
        "--port", type=_port, default=DEFAULT_PORT, help=f"Port (default {DEFAULT_PORT})."
    )
    serve.add_argument(
        "--ollama-url",
        default=DEFAULT_OLLAMA_URL,
        help=f"Where Ollama listens (default {DEFAULT_OLLAMA_URL}). Only this computer, unless "
        "--ollama-allow-remote is given.",
    )
    serve.add_argument(
        "--ollama-model",
        default=None,
        help="The Ollama model to review with, such as llama3.1:8b (see `ollama list`).",
    )
    serve.add_argument(
        "--ollama-allow-remote",
        action="store_true",
        help="Allow an Ollama URL on another machine. Reviews send the pull request's code there.",
    )

    cache = commands.add_parser("cache", help="Manage the reviewer's saved copies of repositories.")
    cache_commands = cache.add_subparsers(dest="cache_command", required=True)
    clear = cache_commands.add_parser(
        "clear", help="Delete every saved repository copy (they are downloaded again when needed)."
    )
    clear.add_argument("--packets", action="store_true", help="Also delete saved evidence packets.")

    _add_eval_parser(commands)
    return parser


def _add_eval_parser(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    evaluate = commands.add_parser(
        "eval",
        help="Measure the reviewer against labeled pull requests.",
        description=EVAL_DESCRIPTION,
    )
    evaluate.add_argument(
        "--cases",
        default="public",
        metavar="public|private|DIR",
        help="The case set: evals/public, evals/private, or a folder holding cases/ and "
        "split.json. Any folder other than evals/public counts as private (default public).",
    )
    evaluate.add_argument(
        "--split",
        choices=("tuning", "heldout"),
        default="tuning",
        help="Which cases to run. Held-out cases run only when asked for (default tuning).",
    )
    evaluate.add_argument(
        "--mode",
        choices=("standard", "deep", "both"),
        default="standard",
        help="The review to measure. both runs standard and deep review on the same cases and "
        "reports them side by side (default standard).",
    )
    evaluate.add_argument(
        "--provider",
        default=None,
        metavar="ID",
        help="The model provider: claude_code, codex, gemini or ollama. Default: the first one "
        "that's ready (with --mode both, the first that offers deep review).",
    )
    evaluate.add_argument(
        "--include-unreviewed",
        action="store_true",
        help="Also score cases whose labels aren't owner reviewed yet. The report then says "
        "its labels are provisional.",
    )
    evaluate.add_argument(
        "--allow-provider-history",
        action="store_true",
        help="Let a private run use a provider that keeps its own session history outside "
        "evals/private/ (the Gemini CLI keeps every session in your home folder). Without it, "
        "private runs refuse --provider gemini and skip Gemini when choosing automatically.",
    )
    evaluate.add_argument(
        "--limit",
        type=_positive_int,
        default=None,
        metavar="N",
        help="Run at most N cases, in case id order.",
    )


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number") from None
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def _port(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def main(
    argv: Sequence[str] | None = None,
    server: Server = _run_uvicorn,
    base_settings: Settings | None = None,
    eval_environment: EvalEnvironmentFactory | None = None,
) -> int:
    # First, so every command and any early failure is logged through the redacting handler.
    configure_logging()
    args = _build_parser().parse_args(argv)
    base = base_settings or Settings()
    if args.command == "cache":
        return _clear_cache(base, include_packets=args.packets)
    if args.command == "eval":
        return run_eval_command(
            EvalOptions(
                cases=args.cases,
                split=args.split,
                mode=args.mode,
                provider=args.provider,
                include_unreviewed=args.include_unreviewed,
                limit=args.limit,
                allow_provider_history=args.allow_provider_history,
            ),
            base,
            eval_environment or _default_eval_environment,
        )
    settings = dataclasses.replace(
        base,
        host=args.host,
        port=args.port,
        ollama_url=args.ollama_url,
        ollama_model=args.ollama_model,
        ollama_allow_remote=args.ollama_allow_remote,
    )
    return _serve(settings, server)


def _default_eval_environment(settings: Settings) -> EvalEnvironment:
    """GitHub through the gh sign-in, read when needed, and the same providers as the app."""
    return EvalEnvironment(
        snapshot_source=GitHubClient(GhCliTokenProvider()),
        providers=default_providers(settings),
        archive_source=GitHubArchiveSource(GhCliTokenProvider()),
    )


def _clear_cache(settings: Settings, *, include_packets: bool) -> int:
    """Delete saved repository copies (and packets if asked). Prints counts and sizes only."""
    cache = CheckoutCache(settings.cache_dir, GitHubArchiveSource(GhCliTokenProvider()))
    try:
        result = cache.clear(settings.packets_dir if include_packets else None)
    except CheckoutUnavailableError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(_cleared_message(result, include_packets=include_packets))
    if result.failed:
        print(_not_cleared_message(result.failed), file=sys.stderr)
        return 1
    return 0


def _not_cleared_message(failed: int) -> str:
    copies = "copy" if failed == 1 else "copies"
    return (
        f"Couldn't delete {failed} saved repository {copies}. "
        "Close any program using the cache folder and run the command again."
    )


def _cleared_message(result: ClearResult, *, include_packets: bool) -> str:
    copies = "copy" if result.checkouts == 1 else "copies"
    lines = [
        f"Deleted {result.checkouts} saved repository {copies} ({_size(result.checkout_bytes)})."
    ]
    if include_packets:
        packets = "packet" if result.packets == 1 else "packets"
        lines.append(
            f"Deleted {result.packets} saved evidence {packets} ({_size(result.packet_bytes)})."
        )
    return "\n".join(lines)


def _size(count: int) -> str:
    size = float(count)
    for unit in ("bytes", "KB", "MB"):
        if size < 1024:
            return f"{count} bytes" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _serve(settings: Settings, server: Server) -> int:
    # Checked before anything starts. The message is fixed, so it never prints the URL.
    try:
        ollama = ollama_endpoint(
            settings.ollama_url,
            settings.ollama_model,
            allow_remote=settings.ollama_allow_remote,
        )
    except OllamaSettingsError as error:
        print(f"Can't start: {error}", file=sys.stderr)
        return 2
    if ollama.remote:
        how = "" if ollama.encrypted else UNENCRYPTED
        print(OLLAMA_REMOTE_WARNING.format(host=ollama.host, how=how), file=sys.stderr)
    if not settings.is_loopback:
        print(NON_LOOPBACK_WARNING.format(host=settings.host), file=sys.stderr)
    print(
        f"PR Evidence Reviewer running at http://{settings.host}:{settings.port}", file=sys.stderr
    )
    server(settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
