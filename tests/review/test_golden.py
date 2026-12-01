"""Golden tests: the full `VerdictSet` for a fixed snapshot, claims and fake-provider reply.

Everything that could vary is pinned: the snapshot, the head files, the claims, the boundary and
the reply. The expected JSON lives in `tests/review/golden/` and is compared byte for byte. To
change it on purpose, regenerate and review the diff:

    PREV_UPDATE_GOLDEN=1 uv run pytest tests/review/test_golden.py

The mixed case also pins the prompt, so the stated limits of the evidence (AC2) can't drift unseen.
"""

import os
from pathlib import Path
from typing import Any

import pytest

from pr_evidence_reviewer.checkout.cache import CheckoutCache
from pr_evidence_reviewer.domain.claims import Claim
from pr_evidence_reviewer.domain.pull_request import PullRequestSnapshot
from pr_evidence_reviewer.domain.verdicts import VerdictSet
from pr_evidence_reviewer.errors import ProviderTimeoutError
from pr_evidence_reviewer.evidence.store import PacketStore
from pr_evidence_reviewer.review.standard import StandardReview
from tests.checkout.fakes import FakeArchiveSource
from tests.llm.fakes import FakeProvider
from tests.review.builders import check, head_files, snapshot

pytestmark = pytest.mark.anyio

GOLDEN_DIR = Path(__file__).parent / "golden"
UPDATE = os.environ.get("PREV_UPDATE_GOLDEN") == "1"
BOUNDARY = "g0ld3n"

CLAIMS = [
    Claim(
        id="c1",
        quote="Retries failed uploads three times.",
        statement="A failed upload is retried up to three times.",
        kind="behavior",
    ),
    Claim(
        id="c2",
        quote="All tests pass.",
        statement="The test suite passes at this commit.",
        kind="test",
    ),
    Claim(
        id="c3",
        quote="Uploads are faster now.",
        statement="Uploads take less time than before.",
        kind="performance",
    ),
    Claim(
        id="c4",
        quote="Adds a unit test for the retry loop.",
        statement="A unit test covers the retry loop.",
        kind="test",
    ),
]


def golden_snapshot() -> PullRequestSnapshot:
    return snapshot(checks=[check("tests", conclusion="failure"), check("lint")])


def assessment(claim_id: str, verdict: str, **citations: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "claim_id": claim_id,
        "verdict": verdict,
        "explanation": f"What the evidence shows for {claim_id}.",
        "diff_citations": citations.get("diff", []),
        "code_citations": citations.get("code", []),
        "check_citations": citations.get("checks", []),
        "missing_tests": [],
        "edge_cases": [],
    }


def lines(path: str, start: int, end: int) -> dict[str, Any]:
    return {"path": path, "start_line": start, "end_line": end}


MIXED_REPLY = {
    "assessments": [
        # Supported on a real diff line; the second citation is invented and dropped.
        assessment(
            "c1", "supported", diff=[lines("src/upload.py", 2, 3), lines("src/upload.py", 90, 91)]
        ),
        # Contradicted by a failed check.
        assessment("c2", "contradicted", checks=[{"name": "tests"}]),
        assessment("c3", "insufficient_evidence"),
        # c4 is skipped: it becomes analysis failed.
    ]
}

ALL_INVALID_REPLY = {
    "assessments": [
        assessment(
            "c1",
            "supported",
            diff=[lines("src/invented.py", 1, 2)],
            checks=[{"name": "deploy"}],
        ),
        assessment(
            "c2",
            "contradicted",
            code=[
                {
                    "path": "src/upload.py",
                    "start_line": 500,
                    "end_line": 501,
                    "commit": "f" * 40,
                    "quote": "",
                }
            ],
        ),
        assessment("c3", "supported", diff=[lines("tests/test_upload.py", 40, 41)]),
        assessment("c4", "contradicted", checks=[{"name": "nope"}]),
    ]
}

PROVIDER_FAILURE = ProviderTimeoutError("Fake model didn't finish within 300 seconds. Try again.")


async def review(reply: object, tmp_path: Path) -> tuple[VerdictSet, FakeProvider]:
    snap = golden_snapshot()
    provider = FakeProvider(reply)
    review = StandardReview(
        provider,
        CheckoutCache(tmp_path / "cache", FakeArchiveSource(head_files(snap))),
        PacketStore(tmp_path / "packets"),
        new_boundary=lambda: BOUNDARY,
    )
    return await review.run(snap, CLAIMS), provider


def matches_golden(name: str, actual: str) -> None:
    path = GOLDEN_DIR / name
    if UPDATE:
        path.write_bytes(actual.encode("utf-8"))
        return
    assert actual.encode("utf-8") == path.read_bytes(), (
        f"{name} changed. If that's intended, regenerate it with PREV_UPDATE_GOLDEN=1 and review "
        "the diff."
    )


def as_json(verdicts: VerdictSet) -> str:
    return verdicts.model_dump_json(indent=2) + "\n"


@pytest.mark.parametrize(
    ("name", "reply"),
    [
        ("mixed.json", MIXED_REPLY),
        ("all_invalid_citations.json", ALL_INVALID_REPLY),
        ("provider_failure.json", PROVIDER_FAILURE),
    ],
)
async def test_the_verdict_set_matches_its_golden_file(
    name: str, reply: object, tmp_path: Path
) -> None:
    verdicts, _ = await review(reply, tmp_path)

    matches_golden(name, as_json(verdicts))


async def test_the_prompt_for_the_mixed_case_matches_its_golden_file(tmp_path: Path) -> None:
    _, provider = await review(MIXED_REPLY, tmp_path)

    [request] = provider.requests
    matches_golden(
        "mixed_prompt.txt",
        f"{request.system_prompt}\n\n=== USER CONTENT ===\n\n{request.user_content}\n",
    )


@pytest.mark.parametrize("reply", [MIXED_REPLY, ALL_INVALID_REPLY, PROVIDER_FAILURE])
async def test_two_runs_give_byte_identical_verdicts(reply: object, tmp_path: Path) -> None:
    first, _ = await review(reply, tmp_path / "first")
    second, _ = await review(reply, tmp_path / "second")

    assert as_json(first).encode() == as_json(second).encode()
