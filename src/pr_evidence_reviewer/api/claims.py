"""POST /api/claims: the PR snapshot plus the claims pulled from its title and description."""

from fastapi import APIRouter, Request
from pydantic import BaseModel

from pr_evidence_reviewer.api.errors import ErrorResponse
from pr_evidence_reviewer.api.providers import ProviderChoice
from pr_evidence_reviewer.api.snapshots import SnapshotRequest, SnapshotSourceDep
from pr_evidence_reviewer.domain.claims import ClaimSet
from pr_evidence_reviewer.domain.pull_request import PullRequestSnapshot, parse_pull_request_url
from pr_evidence_reviewer.llm.base import LLMProvider
from pr_evidence_reviewer.review import pipeline


class ClaimsRequest(SnapshotRequest):
    provider: ProviderChoice = None


class ClaimsResponse(BaseModel, frozen=True):
    snapshot: PullRequestSnapshot
    claims: ClaimSet


ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    status: {"model": ErrorResponse} for status in (401, 404, 422, 429, 502, 503, 504)
}

router = APIRouter()


@router.post("/api/claims", response_model=ClaimsResponse, responses=ERROR_RESPONSES)
async def extract_claims(
    body: ClaimsRequest, request: Request, source: SnapshotSourceDep
) -> ClaimsResponse:
    ref = parse_pull_request_url(body.pr_url)
    # Resolve the provider before calling GitHub, so a bad choice fails fast.
    providers: list[LLMProvider] = request.app.state.providers
    resolved = await pipeline.resolve_review_providers(providers, body.provider, "standard")
    snapshot = await source.fetch_snapshot(ref)
    claims = await pipeline.extract_claims(resolved.extractor, snapshot)
    return ClaimsResponse(snapshot=snapshot, claims=claims)
