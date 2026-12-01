"""The shared review pipeline: provider resolution, the evidence-ready hook, and the deep slot.

Fakes only: no GitHub, no CLI. The hook must fire exactly once per review that builds a packet,
after the packet exists and before the model is asked, whichever path built it.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from pr_evidence_reviewer.checkout.cache import CheckoutCache
from pr_evidence_reviewer.checkout.reader import CheckoutReadError
from pr_evidence_reviewer.domain.pull_request import PullRequestRef, PullRequestSnapshot
from pr_evidence_reviewer.errors import (
    CheckoutUnavailableError,
    DeepReviewUnsupportedError,
    ProviderTimeoutError,
)
from pr_evidence_reviewer.evidence.builder import build_packet
from pr_evidence_reviewer.evidence.store import PacketStore
from pr_evidence_reviewer.llm.base import ProviderStatus
from pr_evidence_reviewer.review import standard
from pr_evidence_reviewer.review.deep import DeepReview
from pr_evidence_reviewer.review.pipeline import (
    ReviewPipeline,
    ReviewProviders,
    ReviewServices,
    ServicePipeline,
    extract_claims,
    resolve_review_providers,
    run_review,
)
from pr_evidence_reviewer.review.standard import StandardReview
from tests.checkout.fakes import FakeArchiveSource
from tests.llm.fakes import FakeProvider
from tests.review.test_deep import (
    CLAIM,
    FILES,
    SNAP,
    FakeExplorer,
    code,
    left_over_trees,
    reply_with,
    settings_for,
)
from tests.review.test_verdicts import assessment

pytestmark = pytest.mark.anyio

SUPPORTED = {"assessments": [assessment("c1", check_citations=["tests"])]}


class HookProbe:
    """Counts hook calls and records how many model calls had happened at each one."""

    def __init__(self, provider: FakeProvider | None = None) -> None:
        self.provider = provider
        self.explorer: FakeExplorer | None = None
        self.model_calls_seen: list[int] = []

    def __call__(self) -> None:
        if self.provider is not None:
            self.model_calls_seen.append(len(self.provider.requests))
        elif self.explorer is not None:
            self.model_calls_seen.append(0 if self.explorer.request is None else 1)
        else:
            self.model_calls_seen.append(0)


class ReadyExplorer(FakeExplorer):
    """A deep-capable fake that also passes provider selection's readiness check."""

    def status(self) -> ProviderStatus:
        return ProviderStatus(id=self.id, name=self.name, available=True, detail="Ready.")

    async def complete_structured(self, request: Any) -> Any:
        raise AssertionError("a deep review never uses the plain model call")


class FakeSnapshots:
    def __init__(self, snap: PullRequestSnapshot) -> None:
        self.snap = snap
        self.refs: list[PullRequestRef] = []

    async def fetch_snapshot(self, ref: PullRequestRef) -> PullRequestSnapshot:
        self.refs.append(ref)
        return self.snap


def services_for(
    tmp_path: Path,
    providers: list[Any],
    *,
    slots: asyncio.Semaphore | None = None,
    source: FakeArchiveSource | None = None,
) -> ReviewServices:
    return ReviewServices(
        snapshot_source=FakeSnapshots(SNAP),
        providers=providers,
        checkouts=CheckoutCache(
            tmp_path / "cache" / "checkouts", source or FakeArchiveSource(FILES)
        ),
        packets=PacketStore(tmp_path / "packets"),
        settings=settings_for(tmp_path),
        deep_reviews=slots or asyncio.Semaphore(1),
    )


def standard_review(tmp_path: Path, provider: FakeProvider, **source: Any) -> StandardReview:
    return StandardReview(
        provider,
        CheckoutCache(tmp_path / "cache", FakeArchiveSource(FILES, **source)),
        PacketStore(tmp_path / "packets"),
        new_boundary=lambda: "b0und4ry",
    )


def deep_review(tmp_path: Path, explorer: FakeExplorer, source: FakeArchiveSource) -> DeepReview:
    return DeepReview(
        explorer,
        CheckoutCache(tmp_path / "cache" / "checkouts", source),
        PacketStore(tmp_path / "packets"),
        settings_for(tmp_path),
        new_boundary=lambda: "b0und4ry",
    )


async def test_standard_calls_the_hook_once_before_the_model(tmp_path: Path) -> None:
    provider = FakeProvider(SUPPORTED)
    probe = HookProbe(provider)

    verdicts = await standard_review(tmp_path, provider).run(SNAP, [CLAIM], on_evidence_ready=probe)

    assert probe.model_calls_seen == [0]
    assert len(provider.requests) == 1
    assert verdicts.verdicts[0].claim_id == "c1"


async def test_standard_calls_the_hook_once_on_the_diff_only_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_with_a_checkout(snap: Any, reader: Any, *args: Any, **kwargs: Any) -> Any:
        if reader is not None:
            raise CheckoutReadError("blob gone")
        return build_packet(snap, reader, *args, **kwargs)

    monkeypatch.setattr(standard, "build_packet", failing_with_a_checkout)
    provider = FakeProvider(SUPPORTED)
    probe = HookProbe(provider)

    await standard_review(tmp_path, provider).run(SNAP, [CLAIM], on_evidence_ready=probe)

    assert probe.model_calls_seen == [0]


async def test_standard_calls_the_hook_once_when_the_checkout_cant_be_fetched(
    tmp_path: Path,
) -> None:
    source = FakeArchiveSource(FILES)
    source.fail_download = CheckoutUnavailableError("unavailable")
    provider = FakeProvider(SUPPORTED)
    probe = HookProbe(provider)
    review = StandardReview(
        provider,
        CheckoutCache(tmp_path / "cache", source),
        PacketStore(tmp_path / "packets"),
    )

    await review.run(SNAP, [CLAIM], on_evidence_ready=probe)

    assert probe.model_calls_seen == [0]


async def test_standard_calls_the_hook_even_when_the_model_then_fails(tmp_path: Path) -> None:
    provider = FakeProvider(ProviderTimeoutError("slow"))
    probe = HookProbe(provider)

    verdicts = await standard_review(tmp_path, provider).run(SNAP, [CLAIM], on_evidence_ready=probe)

    assert probe.model_calls_seen == [0]
    assert verdicts.verdicts[0].status == "analysis_failed"


async def test_no_claims_never_calls_the_hook(tmp_path: Path) -> None:
    probe = HookProbe()

    await standard_review(tmp_path, FakeProvider()).run(SNAP, [], on_evidence_ready=probe)
    await deep_review(tmp_path, FakeExplorer({}), FakeArchiveSource(FILES)).run(
        SNAP, [], on_evidence_ready=probe
    )

    assert probe.model_calls_seen == []


async def test_the_hook_is_optional(tmp_path: Path) -> None:
    verdicts = await standard_review(tmp_path, FakeProvider(SUPPORTED)).run(SNAP, [CLAIM])

    assert len(verdicts.verdicts) == 1


async def test_deep_calls_the_hook_once_before_the_agent(tmp_path: Path) -> None:
    explorer = FakeExplorer(reply_with(code()))
    probe = HookProbe()
    probe.explorer = explorer

    verdicts = await deep_review(tmp_path, explorer, FakeArchiveSource(FILES)).run(
        SNAP, [CLAIM], on_evidence_ready=probe
    )

    assert probe.model_calls_seen == [0]
    assert explorer.request is not None
    assert [verdict.mode for verdict in verdicts.verdicts] == ["deep"]


async def test_deep_without_a_checkout_never_calls_the_hook(tmp_path: Path) -> None:
    source = FakeArchiveSource(FILES)
    source.fail_download = CheckoutUnavailableError("unavailable")
    explorer = FakeExplorer(reply_with(code()))
    probe = HookProbe()

    await deep_review(tmp_path, explorer, source).run(SNAP, [CLAIM], on_evidence_ready=probe)

    assert probe.model_calls_seen == []
    assert explorer.request is None


async def test_standard_resolution_uses_one_provider_for_both_steps() -> None:
    first, second = FakeProvider(provider_id="a"), FakeProvider(provider_id="b")

    resolved = await resolve_review_providers([first, second], "b", "standard")

    assert resolved == ReviewProviders(extractor=second, assessor=second)


async def test_deep_resolution_refuses_a_provider_that_cant_explore() -> None:
    with pytest.raises(DeepReviewUnsupportedError):
        await resolve_review_providers([FakeProvider()], "fake", "deep")


async def test_deep_resolution_extracts_and_explores_with_the_chosen_agent() -> None:
    explorer = ReadyExplorer({})

    resolved = await resolve_review_providers([explorer], "claude_code", "deep")

    assert resolved.extractor is explorer
    assert resolved.assessor is explorer


async def test_extract_claims_reads_the_snapshot_text() -> None:
    reply = {"claims": [{"quote": CLAIM.quote, "statement": "Retries.", "kind": "behavior"}]}

    claims = await extract_claims(FakeProvider(reply), SNAP)

    assert [claim.quote for claim in claims.claims] == [CLAIM.quote]


async def test_run_review_refuses_deep_with_a_provider_that_cant_explore(tmp_path: Path) -> None:
    provider = FakeProvider()

    with pytest.raises(TypeError):
        await run_review(services_for(tmp_path, [provider]), "deep", provider, SNAP, [CLAIM])


async def test_service_pipeline_runs_a_standard_review_end_to_end(tmp_path: Path) -> None:
    reply = {"claims": [{"quote": CLAIM.quote, "statement": CLAIM.statement, "kind": "behavior"}]}
    provider = FakeProvider(reply, SUPPORTED)
    services = services_for(tmp_path, [provider])
    pipeline: ReviewPipeline = ServicePipeline(
        services, SNAP.ref, "standard", ReviewProviders(extractor=provider, assessor=provider)
    )
    probe = HookProbe(provider)

    snap = await pipeline.fetch()
    claims = await pipeline.extract(snap)
    verdicts = await pipeline.review(snap, claims.claims, probe)

    assert services.snapshot_source.refs == [SNAP.ref]  # type: ignore[attr-defined]
    assert probe.model_calls_seen == [1]  # the extraction call, not the assessment
    assert [verdict.claim_id for verdict in verdicts.verdicts] == ["c1"]
    assert [verdict.mode for verdict in verdicts.verdicts] == ["standard"]


async def test_a_deep_service_pipeline_waits_for_a_held_slot(tmp_path: Path) -> None:
    explorer = FakeExplorer(reply_with(code()))
    slots = asyncio.Semaphore(1)
    services = services_for(tmp_path, [explorer], slots=slots)
    pipeline = ServicePipeline(
        services, SNAP.ref, "deep", ReviewProviders(extractor=FakeProvider(), assessor=explorer)
    )
    probe = HookProbe()

    await slots.acquire()
    task = asyncio.create_task(pipeline.review(SNAP, [CLAIM], probe))
    for _ in range(20):
        await asyncio.sleep(0)
    assert not task.done()
    assert explorer.request is None
    assert probe.model_calls_seen == []

    slots.release()
    verdicts = await task

    assert [verdict.mode for verdict in verdicts.verdicts] == ["deep"]
    assert probe.model_calls_seen == [0]
    assert not slots.locked()
    assert left_over_trees(tmp_path) == []


async def test_a_cancelled_wait_for_the_deep_slot_takes_nothing(tmp_path: Path) -> None:
    explorer = FakeExplorer(reply_with(code()))
    slots = asyncio.Semaphore(1)
    pipeline = ServicePipeline(
        services_for(tmp_path, [explorer], slots=slots),
        SNAP.ref,
        "deep",
        ReviewProviders(extractor=FakeProvider(), assessor=explorer),
    )

    await slots.acquire()
    task = asyncio.create_task(pipeline.review(SNAP, [CLAIM], HookProbe()))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    slots.release()

    assert explorer.request is None
    assert not slots.locked()
