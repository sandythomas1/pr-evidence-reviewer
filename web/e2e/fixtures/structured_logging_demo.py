"""Drives the real logging setup for the structured-logging e2e spec (web/e2e/structured-logging.spec.ts).

Usage: `uv run python web/e2e/fixtures/structured_logging_demo.py <ac1|ac2|ac3|ac4>` from the repo root.

Each step configures logging the way `prev serve` does and writes a few records, so stderr holds the
real JSON log lines. Facts the spec asserts on are printed to stdout as one JSON object. Secret values
come in through the PREV_DEMO_SECRETS environment variable: the spec builds obviously fake ones at
runtime, so no key shape is ever written in this file.
"""

import json
import logging
import os
import sys
from collections.abc import Callable

from pr_evidence_reviewer.observability.context import review_context
from pr_evidence_reviewer.observability.logging import configure_logging
from pr_evidence_reviewer.observability.redaction import register_secret

log = logging.getLogger("prev.demo")

# Text that looks a little like a secret but isn't one: it must come out of logging unchanged.
ORDINARY_TEXT = (
    "Fetched https://github.com/octo-org/octo-repo/pull/42 at head 3f9c2a1b7e4d5c6b8a9f0e1d2c3b4a5f6e7d8c9b",
    "Read src/app/task-runner.py lines 10-40 and tests/test_risk-score.py",
    "Claim 'adds a skip-ci flag' is supported by .github/workflows/ci.yml:12",
    "Reviewed 3 files with a token budget of 4000; the sky-blue theme is unchanged",
)


def _secrets() -> dict[str, str]:
    secrets: dict[str, str] = json.loads(os.environ["PREV_DEMO_SECRETS"])
    return secrets


def configured_once() -> dict[str, object]:
    configure_logging()
    configure_logging()  # a second call must replace the handler, not add another
    log.info("Runner started", extra={"event": "startup"})
    with review_context("demo-review-0001"):
        log.info("Snapshot fetched", extra={"files_changed": 12})
    return {"root_handlers": len(logging.getLogger().handlers)}


def key_shapes_masked() -> dict[str, object]:
    configure_logging()
    fake = _secrets()
    log.warning("gh request failed for token %s", fake["github_classic"])
    log.warning(
        "Provider keys loaded",
        extra={"anthropic": fake["anthropic"], "openai": fake["openai"], "gemini": fake["google"]},
    )
    log.warning(
        "Outgoing request", extra={"headers": {"Authorization": "Bearer " + fake["bearer"]}}
    )
    try:
        raise RuntimeError(
            f"401 Unauthorized for {fake['github_fine_grained']}; "
            f"Authorization: token {fake['bearer']}"
        )
    except RuntimeError:
        log.exception("Snapshot failed")
    return {}


def registered_secret_masked() -> dict[str, object]:
    configure_logging()
    fake = _secrets()
    register_secret(fake["registered"])
    log.info("Loaded API key %s from the key store", fake["registered"])
    try:
        register_secret("abc")
    except ValueError as error:
        return {"short_value_refused": str(error)}
    return {"short_value_refused": None}


def ordinary_text_untouched() -> dict[str, object]:
    configure_logging()
    for text in ORDINARY_TEXT:
        log.info(text)
    return {"ordinary": list(ORDINARY_TEXT)}


STEPS: dict[str, Callable[[], dict[str, object]]] = {
    "ac1": configured_once,
    "ac2": key_shapes_masked,
    "ac3": registered_secret_masked,
    "ac4": ordinary_text_untouched,
}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in STEPS:
        print(f"usage: structured_logging_demo.py {{{'|'.join(STEPS)}}}", file=sys.stderr)
        return 2
    facts = STEPS[argv[0]]()
    logging.shutdown()
    print(json.dumps(facts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
