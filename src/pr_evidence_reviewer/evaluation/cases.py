"""The labeled eval case schema, shared by the eval harness and the public label tests.

A case is one merged pull request with human labels for each of its claims. Case files are untrusted
input: every model refuses extra fields and is frozen, and the validators enforce the labeling rules
(evidence shape, verification record, claim order). The permissive-license rule applies only to the
public set, so it's a separate check (`check_public_policy`) rather than a schema rule: private
repositories aren't permissively licensed.
"""

from datetime import date, datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Sha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
NonEmpty = Annotated[str, Field(min_length=1, pattern=r"\S")]
Verdict = Literal["supported", "contradicted", "insufficient_evidence"]
Split = Literal["tuning", "heldout"]
Language = Literal["python", "typescript", "go"]
CaseId = Annotated[str, Field(pattern=r"^(py|ts|go)-[a-z0-9]+-[0-9]+$")]
ClaimId = Annotated[str, Field(pattern=r"^c[1-9][0-9]*$")]

PERMISSIVE_LICENSES = frozenset({"MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC"})
LANGUAGE_PREFIXES: dict[str, str] = {"python": "py", "typescript": "ts", "go": "go"}


class PublicPolicyError(ValueError):
    """A case that is valid but can't be in the public set."""


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["diff", "file", "ci"]
    path: str | None
    start_line: int | None
    end_line: int | None
    sha: Sha
    check_name: str | None
    note: str

    @model_validator(mode="after")
    def _check_shape(self) -> Self:
        if self.type == "ci":
            if not self.check_name or not self.check_name.strip():
                raise ValueError("ci evidence needs a check_name")
            if self.path is not None or self.start_line is not None or self.end_line is not None:
                raise ValueError("ci evidence must not carry a path or line range")
            return self
        if not self.path or not self.path.strip():
            raise ValueError(f"{self.type} evidence needs a path")
        if self.start_line is None or self.end_line is None:
            raise ValueError(f"{self.type} evidence needs start_line and end_line")
        if self.start_line < 1 or self.end_line < self.start_line:
            raise ValueError(f"bad line range {self.start_line}-{self.end_line}")
        if self.check_name is not None:
            raise ValueError(f"{self.type} evidence must not carry a check_name")
        return self


class LabeledClaim(BaseModel):
    """One claim from the PR text with its gold verdicts (full evidence, and diff only)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: ClaimId
    quote: NonEmpty
    statement: NonEmpty
    kind: Literal["behavior", "test", "performance", "security", "refactor", "docs", "other"]
    verdict: Verdict
    diff_only_verdict: Verdict
    rationale: NonEmpty
    evidence: list[Evidence]
    confidence: Literal["high", "medium", "low"]

    @model_validator(mode="after")
    def _check_evidence(self) -> Self:
        if self.verdict != "insufficient_evidence" and not self.evidence:
            raise ValueError(f"{self.id}: a {self.verdict} verdict needs evidence")
        if self.diff_only_verdict != "insufficient_evidence" and not any(
            item.type in {"diff", "ci"} for item in self.evidence
        ):
            raise ValueError(f"{self.id}: a diff-only verdict needs diff or ci evidence")
        return self


class Dispute(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    claim_id: ClaimId | None
    field: Literal["verdict", "diff_only_verdict", "missed_claim"]
    labeler_value: Verdict | None
    verifier_value: Verdict
    quote: str | None = None
    note: NonEmpty

    @model_validator(mode="after")
    def _check_shape(self) -> Self:
        if self.field == "missed_claim":
            if self.claim_id is not None or self.labeler_value is not None:
                raise ValueError("a missed claim has no claim_id or labeler_value")
            if not self.quote or not self.quote.strip():
                raise ValueError("a missed claim needs the quote the labeler skipped")
            return self
        if self.claim_id is None or self.labeler_value is None:
            raise ValueError(f"a {self.field} dispute needs claim_id and labeler_value")
        if self.labeler_value == self.verifier_value:
            raise ValueError(f"{self.claim_id}: a dispute needs differing values")
        return self


class Verification(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    verifier: NonEmpty
    verified_at: datetime
    disputes: list[Dispute]
    notes: NonEmpty


class EvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: CaseId
    repo: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")]
    number: Annotated[int, Field(ge=1)]
    url: str
    license: str
    language: Language
    title: NonEmpty
    base_sha: Sha
    head_sha: Sha
    merged_at: datetime
    split: Split
    claims: Annotated[list[LabeledClaim], Field(min_length=2)]
    labeler: NonEmpty
    labeled_at: datetime
    verification_status: Literal["pending", "verified", "disputed"]
    owner_reviewed: bool
    labeler_notes: str | None = None
    verification: Verification | None = None

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.url != f"https://github.com/{self.repo}/pull/{self.number}":
            raise ValueError("url does not match repo and number")
        if not self.case_id.startswith(f"{LANGUAGE_PREFIXES[self.language]}-"):
            raise ValueError("case_id prefix does not match language")
        if not self.case_id.endswith(f"-{self.number}"):
            raise ValueError("case_id suffix does not match the PR number")
        if self.base_sha == self.head_sha:
            raise ValueError("base_sha and head_sha must differ")
        ids = [claim.id for claim in self.claims]
        if len(set(ids)) != len(ids):
            raise ValueError("claim ids are not unique")
        if ids != [f"c{n}" for n in range(1, len(ids) + 1)]:
            raise ValueError("claim ids must run c1..cN in order")
        if self.owner_reviewed and self.verification_status == "pending":
            raise ValueError("owner review comes after verification")
        self._check_verification(ids)
        return self

    def _check_verification(self, claim_ids: list[str]) -> None:
        if self.verification is None:
            if self.verification_status != "pending":
                raise ValueError("a verified or disputed case needs a verification record")
            return
        if self.verification_status == "pending":
            raise ValueError("a pending case must not carry a verification record")
        has_disputes = bool(self.verification.disputes)
        if (self.verification_status == "disputed") != has_disputes:
            raise ValueError("status must be disputed exactly when there are disputes")
        claims = {claim.id: claim for claim in self.claims}
        for dispute in self.verification.disputes:
            if dispute.claim_id is None:
                continue
            if dispute.claim_id not in claim_ids:
                raise ValueError(f"dispute names unknown claim {dispute.claim_id}")
            gold = getattr(claims[dispute.claim_id], dispute.field)
            if dispute.labeler_value != gold:
                raise ValueError(f"{dispute.claim_id}: labeler_value must match the label")


class SplitFile(BaseModel):
    """`split.json`: which split each case belongs to, fixed before any label was seen."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    method: str | None = None
    ratio_tuning: Annotated[float, Field(gt=0, lt=1)] | None = None
    created_at: date | None = None
    assignments: dict[CaseId, Split]


def check_public_policy(case: EvalCase) -> None:
    """Refuse a case that can't be published: its source must be permissively licensed."""
    if case.license not in PERMISSIVE_LICENSES:
        raise PublicPolicyError("the license is not in the permissive allowlist")
