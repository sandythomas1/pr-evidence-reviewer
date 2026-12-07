"""Builds the mocked /api/* replies for the assess-claims e2e spec (web/e2e/assess-claims.spec.ts).

Usage: `uv run python web/e2e/fixtures/assess_claims_fixtures.py` from the repo root, with the repo
root on PYTHONPATH (the spec sets it).

Nothing here is hand-written: the snapshot, the claims and the verdict sets are the golden-test
inputs and outputs in tests/review/, and every reply goes through the runner's own response models,
so a shape the API can't produce fails here instead of being mocked into the browser. The page runs a
review as a background job (#26), so each verdict set is also served as the job views the runner
would send: the 202 reply to `POST /api/reviews` (queued) and the finished `GET /api/reviews/{id}`
(succeeded, with the report). Both come from the runner's own `Job` state machine.
"""

import json
from datetime import UTC, datetime, timedelta

from pydantic import TypeAdapter
from tests.llm.fakes import FakeProvider
from tests.review.test_golden import CLAIMS, GOLDEN_DIR, golden_snapshot

from pr_evidence_reviewer.api.claims import ClaimsResponse
from pr_evidence_reviewer.api.verdicts import VerdictsResponse
from pr_evidence_reviewer.domain.claims import ClaimSet
from pr_evidence_reviewer.domain.pull_request import PullRequestSnapshot
from pr_evidence_reviewer.domain.verdicts import VerdictSet
from pr_evidence_reviewer.llm.base import ProviderStatus
from pr_evidence_reviewer.review.jobs import STEP_NAMES, Job, ReviewReport

CASES = ("mixed", "provider_failure")
# Any 32 lowercase hex characters: the shape of every job id the runner hands out.
JOB_IDS = {"mixed": "a1" * 16, "provider_failure": "b2" * 16}
STARTED = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
JOB_TTL = timedelta(hours=1)


def golden(name: str) -> VerdictSet:
    return VerdictSet.model_validate_json((GOLDEN_DIR / name).read_text(encoding="utf-8"))


def job_views(
    case: str, snapshot: PullRequestSnapshot, claims: ClaimSet, verdicts: VerdictSet, provider: str
) -> dict[str, object]:
    """The queued view `POST /api/reviews` answers with, and the view once the job has succeeded."""
    job = Job.create(
        job_id=JOB_IDS[case], pr=snapshot.ref, mode="standard", provider=provider, now=STARTED
    )
    queued = job.to_view(JOB_TTL).model_dump(mode="json")
    job.start(STARTED)
    job.head_sha = snapshot.head.sha
    for name in STEP_NAMES:
        job.start_step(name, total=len(claims.claims) if name == "assess_claims" else None)
        job.finish_step(name)
    job.succeed(ReviewReport(snapshot=snapshot, claims=claims, verdicts=verdicts), STARTED)
    return {"queued": queued, "succeeded": job.to_view(JOB_TTL).model_dump(mode="json")}


def fixtures() -> dict[str, object]:
    snapshot = golden_snapshot()
    # The goldens were produced by FakeProvider, so the provider list and the claim set name it too.
    provider = FakeProvider()
    claims = ClaimSet(claims=CLAIMS, provider=provider.id, model="fake-1")
    providers = TypeAdapter(list[ProviderStatus])
    return {
        "providers": providers.dump_python([provider.status()], mode="json"),
        "snapshot": snapshot.model_dump(mode="json"),
        "claims": ClaimsResponse(snapshot=snapshot, claims=claims).model_dump(mode="json"),
        "verdicts": {
            case: VerdictsResponse(snapshot=snapshot, verdicts=golden(f"{case}.json")).model_dump(
                mode="json"
            )
            for case in CASES
        },
        "jobs": {
            case: job_views(case, snapshot, claims, golden(f"{case}.json"), provider.id)
            for case in CASES
        },
    }


if __name__ == "__main__":
    print(json.dumps(fixtures()))
