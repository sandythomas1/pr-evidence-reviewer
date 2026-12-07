"""Fakes for eval runs: pull requests by reference and a reviewer that answers per claim quote."""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from pr_evidence_reviewer.domain.pull_request import (
    CommitRef,
    PullRequestRef,
    PullRequestSnapshot,
)
from pr_evidence_reviewer.domain.verdicts import ReviewMode
from pr_evidence_reviewer.llm.base import (
    ProviderStatus,
    StructuredRequest,
    StructuredResult,
    Usage,
    validate_output,
)
from tests.evaluation.builders import HEAD_SHA
from tests.review.builders import snapshot

# Head-side lines 2-3 of src/upload.py in the builders' diff: a citation that always checks out.
DECISIVE_CITATION = {"path": "src/upload.py", "start_line": 2, "end_line": 3}
_CLAIMS_BLOCK = re.compile(r"<<<(\w+) CLAIMS>>>\n(.*?)\n<<<\1 END CLAIMS>>>", re.DOTALL)


class ManualClock:
    """A monotonic clock the fakes move forward, so timings are exact."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class FakePullRequests:
    """Serves the builders' snapshot for any reference, with a per-PR head commit or error."""

    def __init__(
        self,
        *,
        heads: Mapping[int, str] | None = None,
        errors: Mapping[int, BaseException] | None = None,
        body: str | None = None,
        clock: ManualClock | None = None,
        fetch_seconds: float = 0.0,
    ) -> None:
        self.heads = dict(heads or {})
        self.errors = dict(errors or {})
        self.body = body
        self.clock = clock
        self.fetch_seconds = fetch_seconds
        self.refs: list[PullRequestRef] = []

    async def fetch_snapshot(self, ref: PullRequestRef) -> PullRequestSnapshot:
        self.refs.append(ref)
        if self.clock is not None:
            self.clock.now += self.fetch_seconds
        if ref.number in self.errors:
            raise self.errors[ref.number]
        overrides: dict[str, Any] = {
            "ref": ref,
            "head": CommitRef(ref="feature", sha=self.heads.get(ref.number, HEAD_SHA)),
            "html_url": f"https://github.com/{ref.owner}/{ref.repo}/pull/{ref.number}",
        }
        if self.body is not None:
            overrides["body"] = self.body
        return snapshot(**overrides)


@dataclass
class SentRequest:
    mode: ReviewMode
    output_type: type[BaseModel]
    claims: list[dict[str, str]]


@dataclass
class ScriptedReviewer:
    """A ready provider that can review in both modes. Each claim gets the verdict scripted for
    its quote (default insufficient evidence); quotes in `skip` get no assessment; a
    `(mode, quote)` in `failures` makes that call raise."""

    verdicts: Mapping[str, str] = field(default_factory=dict)
    skip: frozenset[str] = frozenset()
    failures: Mapping[tuple[ReviewMode, str], BaseException] = field(default_factory=dict)
    id: str = "claude_code"
    name: str = "Scripted reviewer"
    clock: ManualClock | None = None
    review_seconds: float = 0.0
    on_call: Callable[[], None] | None = None
    sent: list[SentRequest] = field(default_factory=list)

    def status(self) -> ProviderStatus:
        return ProviderStatus(id=self.id, name=self.name, available=True, detail="Ready.")

    async def complete_structured[T: BaseModel](
        self, request: StructuredRequest[T]
    ) -> StructuredResult[T]:
        return self._answer("standard", request)

    async def explore_structured[T: BaseModel](
        self,
        request: StructuredRequest[T],
        workdir: Path,
        *,
        timeout: float,
        max_output_bytes: int,
    ) -> StructuredResult[T]:
        return self._answer("deep", request)

    def _answer[T: BaseModel](
        self, mode: ReviewMode, request: StructuredRequest[T]
    ) -> StructuredResult[T]:
        claims = claims_in(request.user_content)
        self.sent.append(SentRequest(mode, request.output_type, claims))
        if self.clock is not None:
            self.clock.now += self.review_seconds
        if self.on_call is not None:
            self.on_call()
        for claim in claims:
            failure = self.failures.get((mode, claim["quote"]))
            if failure is not None:
                raise failure
        reply = {
            "assessments": [
                assessment(claim["id"], self.verdicts.get(claim["quote"], "insufficient_evidence"))
                for claim in claims
                if claim["quote"] not in self.skip
            ]
        }
        output = validate_output(reply, request.output_type, self.name)
        return StructuredResult(output=output, provider=self.id, model="scripted-1", usage=Usage())


@dataclass
class StandardOnly:
    """A ready provider that only answers directly. Records whether it was asked."""

    id: str = "codex"
    name: str = "Standard only"
    calls: int = 0

    def status(self) -> ProviderStatus:
        return ProviderStatus(id=self.id, name=self.name, available=True, detail="Ready.")

    async def complete_structured[T: BaseModel](
        self, request: StructuredRequest[T]
    ) -> StructuredResult[T]:
        self.calls += 1
        raise AssertionError("the pinned provider should have been used")


def assessment(claim_id: str, verdict: str) -> dict[str, Any]:
    decisive = verdict != "insufficient_evidence"
    return {
        "claim_id": claim_id,
        "verdict": verdict,
        "explanation": "Scripted.",
        "diff_citations": [DECISIVE_CITATION] if decisive else [],
        "code_citations": [],
        "check_citations": [],
        "missing_tests": [],
        "edge_cases": [],
    }


def claims_in(user_content: str) -> list[dict[str, str]]:
    """The claims the assessor was sent, parsed from the wrapped request."""
    match = _CLAIMS_BLOCK.search(user_content)
    if match is None:
        return []
    return [json.loads(line) for line in match.group(2).splitlines() if line.strip()]
