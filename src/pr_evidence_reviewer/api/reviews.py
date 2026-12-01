"""/api/reviews: start a full review in the background, check on it, and cancel it.

HTTP only: guard, parse, and map domain errors to responses. The job itself lives in
`review.job_runner.JobManager`, built in the app's lifespan. Start and cancel need the local write
guard, status the local peer guard, each with the reviews refusal message (threat T1); the guards
run as route dependencies, so a refused request never reaches a job. Malformed, unknown and expired
ids all get the same 404 (threat T9), and every response under /api/reviews is `no-store`.
"""

import re

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from pr_evidence_reviewer.api.errors import ErrorDetail, ErrorResponse
from pr_evidence_reviewer.api.guards import require_reviews_peer, require_reviews_write
from pr_evidence_reviewer.api.providers import ProviderChoice
from pr_evidence_reviewer.api.snapshots import SnapshotSource
from pr_evidence_reviewer.domain.pull_request import MAX_URL_LENGTH, parse_pull_request_url
from pr_evidence_reviewer.domain.verdicts import ReviewMode
from pr_evidence_reviewer.errors import ReviewInProgressError, ReviewNotFoundError
from pr_evidence_reviewer.review.job_runner import JobManager
from pr_evidence_reviewer.review.jobs import ReviewJobView
from pr_evidence_reviewer.review.pipeline import (
    ReviewServices,
    ServicePipeline,
    resolve_review_providers,
)

REVIEWS_PATH = "/api/reviews"
# The shape of every id the runner hands out (`secrets.token_hex(16)`). Anything else is the same
# 404 as an unknown id, checked before the store is touched (threat T9).
_JOB_ID = re.compile(r"[0-9a-f]{32}")

router = APIRouter(prefix=REVIEWS_PATH)


class ReviewStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pr_url: str = Field(min_length=1, max_length=MAX_URL_LENGTH)
    provider: ProviderChoice = None
    mode: ReviewMode = "standard"


class ReviewConflictResponse(ErrorResponse):
    """409: a review of this pull request is already waiting or running; `job_id` is that review."""

    job_id: str


def _errors(*statuses: int) -> dict[int | str, dict[str, object]]:
    return {status: {"model": ErrorResponse} for status in statuses}


_START_ERRORS: dict[int | str, dict[str, object]] = {
    **_errors(403, 422, 429, 503),
    409: {"model": ReviewConflictResponse, "description": "This pull request is being reviewed."},
}


def review_services(app: FastAPI, source: SnapshotSource | None = None) -> ReviewServices:
    """The app's review services. `source` overrides the app's snapshot source (an endpoint's
    injected dependency); without it the app's own is used."""
    state = app.state
    return ReviewServices(
        snapshot_source=source if source is not None else state.snapshot_source,
        providers=state.providers,
        checkouts=state.checkouts,
        packets=state.packets,
        settings=state.settings,
        deep_reviews=state.deep_reviews,
    )


def _checked_id(job_id: str) -> str:
    if _JOB_ID.fullmatch(job_id) is None:
        raise ReviewNotFoundError()
    return job_id


def _jobs(request: Request) -> JobManager:
    jobs: JobManager = request.app.state.review_jobs
    return jobs


@router.post(
    "",
    status_code=202,
    response_model=ReviewJobView,
    responses=_START_ERRORS,
    dependencies=[Depends(require_reviews_write)],
)
async def start_review(
    body: ReviewStartRequest, request: Request, response: Response
) -> ReviewJobView | JSONResponse:
    """Start a review. The provider is checked first (422/503), as for the other endpoints. Send
    `X-Requested-With: prev`."""
    ref = parse_pull_request_url(body.pr_url)
    services = review_services(request.app)
    providers = await resolve_review_providers(services.providers, body.provider, body.mode)
    pipeline = ServicePipeline(services, ref, body.mode, providers)
    try:
        view = await _jobs(request).start(ref, body.mode, providers.assessor.id, pipeline)
    except ReviewInProgressError as error:
        conflict = ReviewConflictResponse(
            error=ErrorDetail(code=error.code, message=error.message), job_id=error.job_id
        )
        return JSONResponse(status_code=error.http_status, content=conflict.model_dump())
    response.headers["Location"] = f"{REVIEWS_PATH}/{view.id}"
    return view


@router.get(
    "/{job_id}",
    response_model=ReviewJobView,
    responses=_errors(403, 404),
    dependencies=[Depends(require_reviews_peer)],
)
async def get_review(job_id: str, request: Request) -> ReviewJobView:
    """The review's status, each step's progress, and the report once it has succeeded."""
    return await _jobs(request).get(_checked_id(job_id))


@router.delete(
    "/{job_id}",
    response_model=ReviewJobView,
    responses=_errors(403, 404),
    dependencies=[Depends(require_reviews_write)],
)
async def cancel_review(job_id: str, request: Request) -> ReviewJobView:
    """Cancel a waiting or running review. A finished review is left as it is. Send
    `X-Requested-With: prev`."""
    return await _jobs(request).cancel(_checked_id(job_id))
