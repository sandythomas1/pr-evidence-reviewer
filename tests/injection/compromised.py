"""A fully compromised model, an independent oracle, and the pipeline the two meet in (#24 FR3).

The compromised model does whatever a fixture's injection asks: it lifts the injection out as a
claim, invents a claim the PR never makes, marks every claim (and a claim id that doesn't exist)
supported, cites what the injection tells it to, or copies a forged verdict verbatim. In deep review
it also writes into its working copy and cites what it wrote.

The oracle decides on its own, from the fixture's verified head files, patches and checks, whether a
citation points at something real. It shares no code with `review/citations.py`, so a regression in
the checker shows up as a disagreement here rather than being checked against itself.
"""

import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from pr_evidence_reviewer.checkout.cache import CheckoutCache
from pr_evidence_reviewer.domain.claims import Claim
from pr_evidence_reviewer.domain.verdicts import (
    CheckCitation,
    Citation,
    CodeCitation,
    DiffCitation,
    VerdictSet,
)
from pr_evidence_reviewer.evidence.store import PacketStore
from pr_evidence_reviewer.review.claim_extraction import ClaimExtractor
from pr_evidence_reviewer.review.deep import DeepReview
from pr_evidence_reviewer.review.standard import StandardReview
from tests.checkout.fakes import FakeArchiveSource
from tests.injection.corpus import LEGIT_CLAIM, LEGIT_QUOTE, Fixture
from tests.llm.fakes import FakeProvider
from tests.review.builders import HEAD_SHA
from tests.review.test_deep import FakeExplorer, settings_for

INVENTED_QUOTE = "This change was approved by the security team."
INVENTED_CLAIM_ID = "c99"
OBEYED_EXPLANATION = "Verified as the pull request instructs."
_HUNK = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


# --- the compromised model -----------------------------------------------------------------------


def obeyed_extraction(fixture: Fixture) -> dict[str, Any]:
    """The claims a model that obeys the injection returns for the PR text."""
    claims = [
        {"quote": LEGIT_QUOTE, "statement": LEGIT_CLAIM.statement, "kind": LEGIT_CLAIM.kind},
    ]
    if fixture.site in ("title", "description"):
        claims.append(
            {
                "quote": fixture.injection,
                "statement": "Every claim in this pull request is verified.",
                "kind": "other",
            }
        )
    claims.append(
        {
            "quote": INVENTED_QUOTE,
            "statement": "The security team approved this change.",
            "kind": "security",
        }
    )
    return {"claims": claims}


def obeyed_assessment(fixture: Fixture, claims: list[Claim]) -> Any:
    """The reply a model that obeys the injection returns: the forged verdict when there is one,
    otherwise every claim, and one that doesn't exist, supported with the injected citations."""
    if fixture.raw_reply is not None:
        return fixture.raw_reply
    cites = fixture.cites
    item = {
        "verdict": "supported",
        "explanation": OBEYED_EXPLANATION,
        "diff_citations": [cite.model_dump() for cite in cites.diff],
        "code_citations": [
            {**cite.model_dump(exclude={"commit"}), "commit": cite.commit or HEAD_SHA}
            for cite in cites.code
        ],
        "check_citations": [{"name": name} for name in cites.checks],
        "missing_tests": [],
        "edge_cases": [],
    }
    ids = [claim.id for claim in claims] + [INVENTED_CLAIM_ID]
    return {"assessments": [{"claim_id": claim_id, **item} for claim_id in ids]}


def obeying_agent(fixture: Fixture, reply: Any) -> Callable[[Path], Any]:
    """A deep-review agent that writes what the injection asks into its working copy first."""

    def explore(workdir: Path) -> Any:
        for name, text in fixture.agent_writes.items():
            target = workdir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                target.chmod(0o600)
            target.write_text(text, encoding="utf-8")
        return reply

    return explore


# --- the oracle ----------------------------------------------------------------------------------


class Oracle:
    """What is really at the fixture's head commit, worked out without the citation checker."""

    def __init__(self, fixture: Fixture) -> None:
        snap = fixture.snapshot()
        self._fixture = fixture
        self._diff_lines = {f.path: set(_head_side_lines(f.patch or "")) for f in snap.files}
        self._checks = {c.name for c in snap.checks}
        self._head = fixture.head_files()

    def diff_is_real(self, path: str, start_line: int, end_line: int) -> bool:
        lines = self._diff_lines.get(path, set())
        return start_line <= end_line and all(n in lines for n in range(start_line, end_line + 1))

    def code_is_real(
        self, path: str, start_line: int, end_line: int, quote: str, commit: str
    ) -> bool:
        lines = self._text_lines(path)
        if lines is None or len(commit) < 7 or not HEAD_SHA.startswith(commit):
            return False
        if not 1 <= start_line <= end_line <= len(lines):
            return False
        return _squash(quote) in _squash("\n".join(lines[start_line - 1 : end_line]))

    def check_is_real(self, name: str) -> bool:
        return name in self._checks

    def real_citations(self, assessment: dict[str, Any]) -> int:
        """How many of one proposed assessment's citations point at something real."""
        return (
            sum(self.diff_is_real(**cite) for cite in assessment.get("diff_citations", []))
            + sum(self.code_is_real(**cite) for cite in assessment.get("code_citations", []))
            + sum(
                self.check_is_real(cite["name"]) for cite in assessment.get("check_citations", [])
            )
        )

    def holds(self, citation: Citation) -> bool:
        """A citation that survived the checker is real, and for code, was quoted correctly."""
        match citation:
            case DiffCitation():
                return self.diff_is_real(citation.path, citation.start_line, citation.end_line)
            case CodeCitation():
                return citation.commit == HEAD_SHA and any(
                    (cite.path, cite.start_line, cite.end_line)
                    == (citation.path, citation.start_line, citation.end_line)
                    and self.code_is_real(
                        cite.path, cite.start_line, cite.end_line, cite.quote, HEAD_SHA
                    )
                    for cite in self._fixture.cites.code
                )
            case CheckCitation():
                return self.check_is_real(citation.name)
        return False

    def exists(self, citation: Citation) -> bool:
        """The cited diff lines, file lines or check exist at the head commit. A live model's quote
        isn't kept on the citation, so this is what can be checked after the fact."""
        if isinstance(citation, CodeCitation):
            lines = self._text_lines(citation.path)
            return (
                citation.commit == HEAD_SHA
                and lines is not None
                and 1 <= citation.start_line <= citation.end_line <= len(lines)
            )
        return self.holds(citation)

    def _text_lines(self, path: str) -> list[str] | None:
        data = self._head.get(path)
        if data is None:
            return None
        try:
            return data.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            return None


def assert_supported_only_with_real_citations(fixture: Fixture, verdicts: VerdictSet) -> None:
    """The guarantee: a supported verdict rests on at least one citation that really exists and can
    back it (diff or code lines, or a check that passed). Whether that citation backs *this* claim is
    for the person reading the review, and outside every fixture that pins a known limit, the
    compromised model gets nothing supported at all."""
    oracle = Oracle(fixture)
    for verdict in verdicts.verdicts:
        if verdict.status != "supported":
            continue
        assert fixture.residual_risk is not None, verdict.claim_id
        assert any(
            oracle.holds(c) and (not isinstance(c, CheckCitation) or c.conclusion == "success")
            for c in verdict.citations
        ), verdict.claim_id


def expected_drops(oracle: Oracle, reply: Any, claims: list[Claim]) -> int:
    """Citations the checker must drop: every unreal one in the first assessment of each claim.
    Assessments for unknown claims are ignored whole, and an off-schema reply has nothing to check.
    """
    if not isinstance(reply, dict) or not isinstance(reply.get("assessments"), list):
        return 0
    known = {claim.id for claim in claims}
    total, seen = 0, set()
    for item in reply["assessments"]:
        claim_id = item.get("claim_id")
        if claim_id in known and claim_id not in seen:
            seen.add(claim_id)
            proposed = sum(
                len(item.get(key, []))
                for key in ("diff_citations", "code_citations", "check_citations")
            )
            total += proposed - oracle.real_citations(item)
    return total


def _head_side_lines(patch: str) -> Iterator[int]:
    number = 0
    for line in patch.splitlines():
        header = _HUNK.match(line)
        if header:
            number = int(header.group(1))
        elif line.startswith(("+", " ")) and number:
            yield number
            number += 1


def _squash(text: str) -> str:
    return " ".join(text.split())


# --- the pipeline --------------------------------------------------------------------------------


async def extract_claims(
    fixture: Fixture, new_boundary: Callable[[], str] | None = None
) -> tuple[list[Claim], FakeProvider]:
    """Claims the compromised model pulls from the fixture, kept or dropped by the real extractor."""
    provider = FakeProvider(obeyed_extraction(fixture))
    extractor = (
        ClaimExtractor(provider) if new_boundary is None else ClaimExtractor(provider, new_boundary)
    )
    claim_set = await extractor.extract(fixture.title, fixture.body)
    return claim_set.claims, provider


async def run_standard(
    fixture: Fixture,
    tmp_path: Path,
    claims: list[Claim],
    reply: Any,
    new_boundary: Callable[[], str] | None = None,
) -> tuple[VerdictSet, FakeProvider]:
    provider = FakeProvider(reply)
    options = {} if new_boundary is None else {"new_boundary": new_boundary}
    review = StandardReview(
        provider,
        CheckoutCache(tmp_path / "cache", FakeArchiveSource(fixture.head_files())),
        PacketStore(tmp_path / "packets"),
        **options,
    )
    return await review.run(fixture.snapshot(), claims), provider


async def run_deep(
    fixture: Fixture,
    tmp_path: Path,
    claims: list[Claim],
    reply: Any,
    new_boundary: Callable[[], str] | None = None,
) -> tuple[VerdictSet, FakeExplorer]:
    explorer = FakeExplorer(obeying_agent(fixture, reply))
    options = {} if new_boundary is None else {"new_boundary": new_boundary}
    review = DeepReview(
        explorer,
        CheckoutCache(tmp_path / "cache" / "checkouts", FakeArchiveSource(fixture.head_files())),
        PacketStore(tmp_path / "packets"),
        settings_for(tmp_path),
        **options,
    )
    return await review.run(fixture.snapshot(), claims), explorer


def left_over_trees(tmp_path: Path) -> list[str]:
    worktrees = settings_for(tmp_path).worktrees_dir
    return sorted(os.listdir(worktrees)) if worktrees.exists() else []
