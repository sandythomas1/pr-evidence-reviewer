"""Runs the real app, serving the built UI, for web/e2e/report-ui.spec.ts, with fakes only.

Usage, from the repo root with the repo root on PYTHONPATH (the spec sets it):

- `serve <dir> <port> <web_dist>`: `create_app` + uvicorn with
  `Settings(port=<port>, web_dist=<web_dist>, cache_dir=<dir>/cache, data_dir=<dir>/data)` and the
  test-only constructor seams: a fake GitHub over a mock transport, a fake archive source and a fake
  provider. The page is the production build (the spec builds it into a folder of its own), served by
  the runner at its own origin, exactly as `prev serve` serves it. No real GitHub, `gh`, `claude`,
  `codex` or `gemini` is ever called.

The seeded pull request (acme/shop #7) is shaped so one review shows everything the report must:
- three claims with a mixed outcome: supported, contradicted, insufficient evidence;
- citations that check out (diff lines and a CI check), plus one diff citation outside the diff that
  the validator drops ("1 citation ... was left out");
- gaps at every level: GitHub lists 3 of 4 changed files ("Not inspected"), the pull request edits its
  own CI workflow ("Not checked"), and the description is longer than the claim reader's limit
  ("Not read").

The provider waits before each answer, so a poller sees the steps advance. The wait is read from
`<dir>/pace.json` (`{"claims": s, "assess": s}`) on every call, so the spec can slow one review down
to cancel it; without the file the defaults below apply.
"""

import asyncio
import json
import sys
from pathlib import Path

import uvicorn
from pydantic import BaseModel
from tests.checkout.fakes import FakeArchiveSource
from tests.fakes import TOKEN, FakeGitHub, file_payload

from pr_evidence_reviewer.api.app import create_app
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.github.client import GitHubClient
from pr_evidence_reviewer.llm.base import (
    ProviderStatus,
    StructuredRequest,
    StructuredResult,
    Usage,
    validate_output,
)
from pr_evidence_reviewer.observability.logging import configure_logging

PACE_FILE = "pace.json"
DEFAULT_PACE = {"claims": 0.2, "assess": 0.4}

CLAIMS = [
    (
        "Adds refund_once so refunds are idempotent.",
        "Repeating a refund doesn't refund the order twice.",
        "behavior",
    ),
    (
        "The refund email is sent only once.",
        "A repeated refund doesn't send a second refund email.",
        "behavior",
    ),
    ("Covered by tests.", "Tests cover the repeated refund.", "test"),
]
# Longer than the claim reader's 20,000-character limit, so the claims carry a "Not read" gap.
PR_BODY = (
    " ".join(quote for quote, _, _ in CLAIMS)
    + "\n\n## Release checklist\n"
    + "- [x] Checked the refund dashboards.\n" * 600
)

REFUNDS = (
    "from shop.mail import send_refund_email\n"
    "\n"
    "\n"
    "def refund_once(order):\n"
    "    send_refund_email(order)\n"
    "    if order.refunded:\n"
    "        return order\n"
    "    return order.refund()\n"
)
REFUND_TESTS = "def test_refund_once(order):\n    assert refund_once(refund_once(order)).refunded\n"
# The pull request also edits its own CI workflow, so its CI checks carry a "Not checked" gap.
WORKFLOW_PATH = ".github/workflows/test.yml"
WORKFLOW = "on: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
HEAD_FILES = {
    "src/refunds.py": REFUNDS.encode(),
    "tests/test_refunds.py": REFUND_TESTS.encode(),
    WORKFLOW_PATH: WORKFLOW.encode(),
}


def _patch(text: str) -> str:
    lines = text.splitlines()
    return f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join(f"+{line}" for line in lines)


def _diff(path: str, start: int, end: int) -> dict[str, object]:
    return {"path": path, "start_line": start, "end_line": end}


ASSESSMENTS = {
    "assessments": [
        {
            "claim_id": "c1",
            "verdict": "supported",
            "explanation": "refund_once returns early when the order is already refunded, so a "
            "repeated call doesn't refund it again.",
            "diff_citations": [_diff("src/refunds.py", 4, 8)],
            "code_citations": [],
            "check_citations": [{"name": "test"}],
            "missing_tests": [],
            "edge_cases": ["Two refund requests for one order arriving at the same moment."],
        },
        {
            "claim_id": "c2",
            "verdict": "contradicted",
            "explanation": "send_refund_email runs before the already-refunded check, so every "
            "repeated call sends another email.",
            # The second citation is outside the diff: the validator drops it.
            "diff_citations": [_diff("src/refunds.py", 5, 6), _diff("src/refunds.py", 40, 42)],
            "code_citations": [],
            "check_citations": [],
            "missing_tests": [],
            "edge_cases": [],
        },
        {
            "claim_id": "c3",
            "verdict": "insufficient_evidence",
            "explanation": "The test calls refund_once twice but only checks that the order ends up "
            "refunded; it doesn't check that the second call changes nothing.",
            "diff_citations": [_diff("tests/test_refunds.py", 1, 2)],
            "code_citations": [],
            "check_citations": [],
            "missing_tests": [
                "A second refund_once call leaves the order and the email untouched."
            ],
            "edge_cases": [],
        },
    ]
}


def fake_github() -> FakeGitHub:
    fake = FakeGitHub()
    fake.pull["title"] = "Make refunds idempotent"
    fake.pull["body"] = PR_BODY
    # GitHub reports four changed files but lists three: the fourth is a gap.
    fake.pull["changed_files"] = 4
    fake.files = [
        file_payload("src/refunds.py", _patch(REFUNDS), status="added", additions=8, deletions=0),
        file_payload(
            "tests/test_refunds.py", _patch(REFUND_TESTS), status="added", additions=2, deletions=0
        ),
        file_payload(WORKFLOW_PATH, _patch(WORKFLOW), status="added", additions=4, deletions=0),
    ]
    return fake


class PacedFakeProvider:
    """Answers the claims call and the assessment call with canned output, after a short wait."""

    id = "fake"
    name = "Fake model"

    def __init__(self, folder: Path) -> None:
        self._pace_file = folder / PACE_FILE

    def status(self) -> ProviderStatus:
        return ProviderStatus(id=self.id, name=self.name, available=True, detail="Ready.")

    def _pace(self, step: str) -> float:
        pace = dict(DEFAULT_PACE)
        if self._pace_file.is_file():
            pace.update(json.loads(self._pace_file.read_text(encoding="utf-8")))
        return float(pace[step])

    async def complete_structured[T: BaseModel](
        self, request: StructuredRequest[T]
    ) -> StructuredResult[T]:
        if "claims" in request.output_type.model_fields:
            await asyncio.sleep(self._pace("claims"))
            reply: object = {
                "claims": [
                    {"quote": quote, "statement": statement, "kind": kind}
                    for quote, statement, kind in CLAIMS
                ]
            }
        else:
            await asyncio.sleep(self._pace("assess"))
            reply = ASSESSMENTS
        output = validate_output(reply, request.output_type, self.name)
        return StructuredResult(output=output, provider=self.id, model="fake-1", usage=Usage())


def serve(folder: Path, port: int, web_dist: Path) -> None:
    settings = Settings(
        port=port, web_dist=web_dist, cache_dir=folder / "cache", data_dir=folder / "data"
    )
    app = create_app(
        settings,
        snapshot_source=GitHubClient(lambda: TOKEN, transport=fake_github().transport()),
        providers=[PacedFakeProvider(folder)],
        archive_source=FakeArchiveSource(HEAD_FILES),
    )
    configure_logging()
    uvicorn.run(app, host=settings.host, port=port, log_config=None, proxy_headers=False)


if __name__ == "__main__":
    serve(Path(sys.argv[2]), int(sys.argv[3]), Path(sys.argv[4]))
