"""Builds the mocked /api/* replies for the assess-claims e2e spec (web/e2e/assess-claims.spec.ts).

Usage: `uv run python web/e2e/fixtures/assess_claims_fixtures.py` from the repo root, with the repo
root on PYTHONPATH (the spec sets it).

Nothing here is hand-written: the snapshot, the claims and the verdict sets are the golden-test
inputs and outputs in tests/review/, and every reply goes through the runner's own response models,
so a shape the API can't produce fails here instead of being mocked into the browser.
"""

import json

from pydantic import TypeAdapter
from tests.llm.fakes import FakeProvider
from tests.review.test_golden import CLAIMS, GOLDEN_DIR, golden_snapshot

from pr_evidence_reviewer.api.claims import ClaimsResponse
from pr_evidence_reviewer.api.verdicts import VerdictsResponse
from pr_evidence_reviewer.domain.claims import ClaimSet
from pr_evidence_reviewer.domain.verdicts import VerdictSet
from pr_evidence_reviewer.llm.base import ProviderStatus


def golden(name: str) -> VerdictSet:
    return VerdictSet.model_validate_json((GOLDEN_DIR / name).read_text(encoding="utf-8"))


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
            for case in ("mixed", "provider_failure")
        },
    }


if __name__ == "__main__":
    print(json.dumps(fixtures()))
