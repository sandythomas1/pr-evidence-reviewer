"""POST /api/verdicts: a first-pass verdict for each claim, from the evidence at the head commit.

The browser sends back the claims that /api/claims returned. The snapshot is fetched again here,
and each claim's quote must still appear in the pull request's text. Only the quote is checked: the
id, statement, and kind are bounded by the request schema but otherwise taken as sent, so they reach
the model as untrusted data inside its boundary markers, never as instructions.

`mode: "deep"` asks for a deep review: an agent that may also read the repository with read-only
tools. The provider is resolved first and refused (422) unless it can explore read-only, so a deep
review is never quietly run as a standard one. One deep review runs at a time; another gets a 429.
"""

import asyncio

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, field_validator

from pr_evidence_reviewer.api.errors import ErrorResponse
from pr_evidence_reviewer.api.providers import ProviderChoice
from pr_evidence_reviewer.api.snapshots import SnapshotSource, SnapshotSourceDep
from pr_evidence_reviewer.domain.claims import Claim
from pr_evidence_reviewer.domain.pull_request import (
    MAX_URL_LENGTH,
    PullRequestRef,
    PullRequestSnapshot,
    parse_pull_request_url,
)
from pr_evidence_reviewer.domain.verdicts import ReviewMode, VerdictSet
from pr_evidence_reviewer.errors import ClaimsOutOfDateError, DeepReviewBusyError
from pr_evidence_reviewer.llm.base import LLMProvider
from pr_evidence_reviewer.llm.selection import resolve_deep_provider, resolve_provider
from pr_evidence_reviewer.review.claim_extraction import (
    MAX_CLAIMS,
    MAX_DESCRIPTION_CHARS,
    grounding_text,
    is_grounded,
)
from pr_evidence_reviewer.review.deep import DeepReview
from pr_evidence_reviewer.review.standard import StandardReview

MAX_CLAIM_ID_CHARS = 10
MAX_STATEMENT_CHARS = 2_000
DEEP_REVIEW_BUSY = "A deep review is already running. Wait for it to finish, then try again."


class VerdictsRequest(BaseModel):
    pr_url: str = Field(min_length=1, max_length=MAX_URL_LENGTH)
    claims: list[Claim] = Field(min_length=1, max_length=MAX_CLAIMS)
    provider: ProviderChoice = None
    mode: ReviewMode = "standard"

    @field_validator("claims")
    @classmethod
    def _distinct_and_bounded(cls, claims: list[Claim]) -> list[Claim]:
        ids = [claim.id for claim in claims]
        if len(set(ids)) != len(ids):
            raise ValueError("Each claim needs its own id.")
        for claim in claims:
            if not 0 < len(claim.id) <= MAX_CLAIM_ID_CHARS:
                raise ValueError("A claim id is missing or too long.")
            if (
                len(claim.statement) > MAX_STATEMENT_CHARS
                or len(claim.quote) > MAX_DESCRIPTION_CHARS
            ):
                raise ValueError("A claim is too long.")
        return claims


class VerdictsResponse(BaseModel, frozen=True):
    snapshot: PullRequestSnapshot
    verdicts: VerdictSet


def ensure_grounded(claims: list[Claim], snapshot: PullRequestSnapshot) -> None:
    haystack = grounding_text(snapshot.title, snapshot.body)
    if not all(is_grounded(claim.quote, haystack) for claim in claims):
        raise ClaimsOutOfDateError(
            "These claims don't match the pull request's description any more. Load the pull "
            "request again to find its current claims."
        )


ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    status: {"model": ErrorResponse} for status in (401, 404, 409, 422, 429, 502, 503, 504)
}

router = APIRouter()


@router.post("/api/verdicts", response_model=VerdictsResponse, responses=ERROR_RESPONSES)
async def assess_claims(
    body: VerdictsRequest, request: Request, source: SnapshotSourceDep
) -> VerdictsResponse:
    ref = parse_pull_request_url(body.pr_url)
    if body.mode == "deep":
        return await _deep_review(body, ref, request, source)
    # Same rules as /api/claims, and resolved before calling GitHub so a bad choice fails fast.
    providers: list[LLMProvider] = request.app.state.providers
    provider = await resolve_provider(providers, body.provider)
    snapshot = await source.fetch_snapshot(ref)
    ensure_grounded(body.claims, snapshot)
    review = StandardReview(provider, request.app.state.checkouts, request.app.state.packets)
    verdicts = await review.run(snapshot, body.claims)
    return VerdictsResponse(snapshot=snapshot, verdicts=verdicts)


async def _deep_review(
    body: VerdictsRequest, ref: PullRequestRef, request: Request, source: SnapshotSource
) -> VerdictsResponse:
    """Refused before GitHub is called when the provider can't explore read-only or another deep
    review holds the only slot. Never queued, never downgraded to a standard review."""
    state = request.app.state
    provider = await resolve_deep_provider(state.providers, body.provider)
    slots: asyncio.Semaphore = state.deep_reviews
    if slots.locked():
        raise DeepReviewBusyError(DEEP_REVIEW_BUSY)
    async with slots:
        snapshot = await source.fetch_snapshot(ref)
        ensure_grounded(body.claims, snapshot)
        review = DeepReview(provider, state.checkouts, state.packets, state.settings)
        verdicts = await review.run(snapshot, body.claims)
    return VerdictsResponse(snapshot=snapshot, verdicts=verdicts)
