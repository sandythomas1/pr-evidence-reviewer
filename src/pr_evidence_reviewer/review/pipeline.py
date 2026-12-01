"""The review pipeline shared by the HTTP endpoints and background review jobs.

Fetch the pull request, extract its claims, then run a standard or deep review. Nothing here reads
the web framework's state: callers hand over a `ReviewServices`. Neither `run_review` nor provider
resolution takes the deep-review slot; an endpoint refuses when it's busy, and `ServicePipeline`
(a background job) waits for it.
"""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol, TypeGuard

from pr_evidence_reviewer.checkout.cache import CheckoutCache
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.domain.claims import Claim, ClaimSet
from pr_evidence_reviewer.domain.pull_request import PullRequestRef, PullRequestSnapshot
from pr_evidence_reviewer.domain.verdicts import ReviewMode, VerdictSet
from pr_evidence_reviewer.evidence.store import PacketStore
from pr_evidence_reviewer.llm.base import AgentExplorer, LLMProvider
from pr_evidence_reviewer.llm.selection import resolve_deep_provider, resolve_provider
from pr_evidence_reviewer.review.claim_extraction import ClaimExtractor
from pr_evidence_reviewer.review.deep import DeepReview
from pr_evidence_reviewer.review.standard import StandardReview

EvidenceReady = Callable[[], None]


class PullRequestSource(Protocol):
    async def fetch_snapshot(self, ref: PullRequestRef) -> PullRequestSnapshot: ...


@dataclass(frozen=True)
class ReviewServices:
    """What a review needs from the running app; built once per request or job."""

    snapshot_source: PullRequestSource
    providers: Sequence[LLMProvider]
    checkouts: CheckoutCache
    packets: PacketStore
    settings: Settings
    deep_reviews: asyncio.Semaphore


@dataclass(frozen=True)
class ReviewProviders:
    extractor: LLMProvider
    assessor: LLMProvider | AgentExplorer


async def resolve_review_providers(
    providers: Sequence[LLMProvider], provider_id: str | None, mode: ReviewMode
) -> ReviewProviders:
    """The same validation as the web flow's two calls: a standard review uses one provider for
    both steps; a deep review must explore read-only (else 422) and extracts as /api/claims would.
    """
    if mode == "standard":
        provider = await resolve_provider(providers, provider_id)
        return ReviewProviders(extractor=provider, assessor=provider)
    assessor = await resolve_deep_provider(providers, provider_id)
    extractor = await resolve_provider(providers, provider_id)
    return ReviewProviders(extractor=extractor, assessor=assessor)


async def extract_claims(provider: LLMProvider, snapshot: PullRequestSnapshot) -> ClaimSet:
    return await ClaimExtractor(provider).extract(snapshot.title, snapshot.body)


async def run_review(
    services: ReviewServices,
    mode: ReviewMode,
    assessor: LLMProvider | AgentExplorer,
    snapshot: PullRequestSnapshot,
    claims: list[Claim],
    *,
    on_evidence_ready: EvidenceReady | None = None,
) -> VerdictSet:
    """Assess the claims against the head commit. Takes no deep-review slot."""
    if mode == "deep":
        if not isinstance(assessor, AgentExplorer):
            raise TypeError("A deep review needs a provider that can explore read-only.")
        deep = DeepReview(assessor, services.checkouts, services.packets, services.settings)
        return await deep.run(snapshot, claims, on_evidence_ready=on_evidence_ready)
    if not _answers_directly(assessor):
        raise TypeError("A standard review needs a provider that answers directly.")
    review = StandardReview(assessor, services.checkouts, services.packets)
    return await review.run(snapshot, claims, on_evidence_ready=on_evidence_ready)


def _answers_directly(provider: object) -> TypeGuard[LLMProvider]:
    return callable(getattr(provider, "complete_structured", None))


class ReviewPipeline(Protocol):
    """The three steps a background job runs, in order, for one pull request."""

    async def fetch(self) -> PullRequestSnapshot: ...

    async def extract(self, snapshot: PullRequestSnapshot) -> ClaimSet: ...

    async def review(
        self,
        snapshot: PullRequestSnapshot,
        claims: list[Claim],
        on_evidence_ready: EvidenceReady,
    ) -> VerdictSet: ...


class ServicePipeline:
    """The real `ReviewPipeline`: one job's services, pull request, mode and resolved providers.

    Providers read their keys at call time, so nothing here holds a key. A deep review waits for
    the app's deep-review slot rather than being refused.
    """

    def __init__(
        self,
        services: ReviewServices,
        ref: PullRequestRef,
        mode: ReviewMode,
        providers: ReviewProviders,
    ) -> None:
        self._services = services
        self._ref = ref
        self._mode = mode
        self._providers = providers

    async def fetch(self) -> PullRequestSnapshot:
        return await self._services.snapshot_source.fetch_snapshot(self._ref)

    async def extract(self, snapshot: PullRequestSnapshot) -> ClaimSet:
        return await extract_claims(self._providers.extractor, snapshot)

    async def review(
        self,
        snapshot: PullRequestSnapshot,
        claims: list[Claim],
        on_evidence_ready: EvidenceReady,
    ) -> VerdictSet:
        if self._mode != "deep":
            return await self._run(snapshot, claims, on_evidence_ready)
        async with self._services.deep_reviews:
            return await self._run(snapshot, claims, on_evidence_ready)

    async def _run(
        self,
        snapshot: PullRequestSnapshot,
        claims: list[Claim],
        on_evidence_ready: EvidenceReady,
    ) -> VerdictSet:
        return await run_review(
            self._services,
            self._mode,
            self._providers.assessor,
            snapshot,
            claims,
            on_evidence_ready=on_evidence_ready,
        )
