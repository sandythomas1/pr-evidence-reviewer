"""Runs the real `prev eval` command for web/e2e/eval-harness.spec.ts, with fakes only.

Usage, from the repo root with the repo root on PYTHONPATH (the spec sets it):

- `seed <dir> <variant> <sentinel>`: writes synthetic case sets under `<dir>/evals/`. `public/` holds two
  tuning cases and one heldout case, all owner reviewed, with a mix of gold verdicts. `private/` holds one
  tuning case whose repository, title and quotes all contain `<sentinel>`. The variant breaks the public
  set on purpose: `valid` (no change), `extra-field` (one case carries a field the schema doesn't know) or
  `split-mismatch` (a case's own `split` disagrees with `split.json`).
- `eval <dir> [prev eval options...]`: `cli.main(["eval", ...])` with
  `Settings(evals_dir=<dir>/evals, cache_dir=<dir>/cache, data_dir=<dir>/data)` and the test-only
  `eval_environment` seam: the real `GitHubClient` over a fake GitHub that serves every seeded case,
  a fake archive source and a scripted provider with fixed verdicts per claim quote and mode. Exits with
  the command's exit code. No real GitHub, `gh`, `claude`, `codex` or `gemini` is ever called.

Every name, quote and number here is synthetic (`acme/...`); nothing comes from a labeled case.
"""

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel
from tests.checkout.fakes import FakeArchiveSource
from tests.evaluation.builders import case_dict, claim_dict, write_case_set
from tests.evaluation.fakes import ScriptedReviewer
from tests.fakes import HEAD_SHA, TOKEN, FakeGitHub, file_payload, pull_payload
from tests.review.builders import UPLOAD_PATCH, head_files, snapshot

from pr_evidence_reviewer.cli import main
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.domain.verdicts import ReviewMode
from pr_evidence_reviewer.evaluation.runner import EvalEnvironment
from pr_evidence_reviewer.github.client import GitHubClient
from pr_evidence_reviewer.llm.base import StructuredRequest, StructuredResult

# Quotes of the public cases and what the scripted provider answers for each.
RETRIES = "Retries failed uploads three times."
RETRY_TEST = "Adds a test for the retry limit."
LEGACY_CACHE = "Removes the legacy cache."
OLD_API = "Keeps the old API working."
TIMEOUTS = "Raises the request timeout."
TIMEOUT_LOG = "Logs the new timeout."

STANDARD_VERDICTS = {
    RETRIES: "supported",  # gold supported: agrees
    RETRY_TEST: "supported",  # gold insufficient evidence: false reassurance
    LEGACY_CACHE: "contradicted",  # gold contradicted: agrees, caught
    TIMEOUTS: "supported",  # heldout, gold supported: agrees
}  # OLD_API and TIMEOUT_LOG get the default insufficient evidence: agree, caught
DEEP_VERDICTS = {**STANDARD_VERDICTS, RETRY_TEST: "insufficient_evidence"}
REVIEW_SECONDS = 0.2


def public_cases() -> list[dict[str, Any]]:
    return [
        case_dict(
            "uploader",
            11,
            title="Retry failed uploads",
            claims=[
                claim_dict("c1", quote=RETRIES),
                claim_dict("c2", quote=RETRY_TEST, verdict="insufficient_evidence"),
            ],
        ),
        case_dict(
            "web",
            12,
            language="typescript",
            title="Drop the legacy cache",
            claims=[
                claim_dict(
                    "c1",
                    quote=LEGACY_CACHE,
                    verdict="contradicted",
                    diff_only_verdict="insufficient_evidence",
                ),
                claim_dict("c2", quote=OLD_API, verdict="insufficient_evidence"),
            ],
        ),
        case_dict(
            "api",
            13,
            language="go",
            split="heldout",
            title="Longer request timeout",
            claims=[
                claim_dict("c1", quote=TIMEOUTS),
                claim_dict("c2", quote=TIMEOUT_LOG, verdict="insufficient_evidence"),
            ],
        ),
    ]


def private_case(sentinel: str) -> dict[str, Any]:
    return case_dict(
        f"{sentinel}repo",
        7,
        owner=f"{sentinel}org",
        title=f"{sentinel} title",
        claims=[
            claim_dict("c1", quote=f"{sentinel} retries uploads."),
            claim_dict("c2", quote=f"{sentinel} is fast.", verdict="insufficient_evidence"),
        ],
    )


def seed(folder: Path, variant: str, sentinel: str) -> None:
    cases = public_cases()
    if variant == "extra-field":
        cases[0]["reviewer_mood"] = "unexpected"
    elif variant == "split-mismatch":
        cases[0]["split"] = "heldout"
    elif variant != "valid":
        raise SystemExit(f"unknown variant: {variant}")
    assignments = {str(case["case_id"]): "tuning" for case in cases[:2]}
    assignments[str(cases[2]["case_id"])] = "heldout"
    write_case_set(folder / "evals" / "public", cases, assignments=assignments)
    write_case_set(folder / "evals" / "private", [private_case(sentinel)])


@dataclass
class ModeScriptedReviewer(ScriptedReviewer):
    """The scripted reviewer with its own verdicts for deep mode, and a fixed pause per call so
    review times are visibly non-zero."""

    deep_verdicts: dict[str, str] = field(default_factory=dict)

    def _answer[T: BaseModel](
        self, mode: ReviewMode, request: StructuredRequest[T]
    ) -> StructuredResult[T]:
        time.sleep(REVIEW_SECONDS)
        standard = self.verdicts
        if mode == "deep":
            self.verdicts = self.deep_verdicts
        try:
            return super()._answer(mode, request)
        finally:
            self.verdicts = standard


def github_for(evals_dir: Path) -> FakeGitHub:
    """A fake GitHub that serves every seeded case at the shared head commit."""
    fake = FakeGitHub()
    files = [file_payload("src/upload.py", UPLOAD_PATCH)]
    checks = {
        "total_count": 1,
        "check_runs": [
            {"name": "ci", "status": "completed", "conclusion": "success", "html_url": None}
        ],
    }
    statuses = {"total_count": 0, "statuses": []}
    for path in sorted(evals_dir.glob("*/cases/*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        repo = f"/repos/{case['repo']}"
        number = case["number"]
        pull = pull_payload(
            title=case["title"],
            body=" ".join(claim["quote"] for claim in case["claims"]),
            html_url=case["url"],
        )
        fake.routes[f"{repo}/pulls/{number}"] = _reply(pull)
        fake.routes[f"{repo}/pulls/{number}/files"] = _paged(files)
        fake.routes[f"{repo}/commits/{HEAD_SHA}/check-runs"] = _reply(checks)
        fake.routes[f"{repo}/commits/{HEAD_SHA}/status"] = _reply(statuses)
    return fake


def _reply(payload: object) -> Any:
    return lambda request: httpx.Response(200, json=payload)


def _paged(items: list[dict[str, Any]]) -> Any:
    return lambda request: httpx.Response(
        200, json=items if request.url.params.get("page", "1") == "1" else []
    )


def evaluate(folder: Path, args: list[str]) -> int:
    evals_dir = folder / "evals"
    github = github_for(evals_dir)
    reviewer = ModeScriptedReviewer(verdicts=STANDARD_VERDICTS, deep_verdicts=DEEP_VERDICTS)

    def make(settings: Settings) -> EvalEnvironment:
        return EvalEnvironment(
            snapshot_source=GitHubClient(lambda: TOKEN, transport=github.transport()),
            providers=[reviewer],
            archive_source=FakeArchiveSource(head_files(snapshot())),
        )

    settings = Settings(evals_dir=evals_dir, cache_dir=folder / "cache", data_dir=folder / "data")
    return main(["eval", *args], base_settings=settings, eval_environment=make)


if __name__ == "__main__":
    command, target = sys.argv[1], Path(sys.argv[2])
    if command == "seed":
        seed(target, sys.argv[3], sys.argv[4])
    elif command == "eval":
        sys.exit(evaluate(target, sys.argv[3:]))
    else:
        raise SystemExit(f"unknown command: {command}")
