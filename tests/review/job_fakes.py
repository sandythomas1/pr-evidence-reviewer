"""An event-gated fake `ReviewPipeline` for the job runner tests. No network, CLI or HTTP."""

import asyncio
from collections.abc import Callable, Iterable
from typing import Literal

from pr_evidence_reviewer.domain.claims import Claim, ClaimSet
from pr_evidence_reviewer.domain.pull_request import PullRequestSnapshot
from pr_evidence_reviewer.domain.verdicts import VerdictSet
from pr_evidence_reviewer.observability.context import current_review_id
from tests.review.builders import HEAD_SHA, snapshot

Stage = Literal["fetch", "extract", "review"]
STAGES: tuple[Stage, ...] = ("fetch", "extract", "review")


def claims(count: int) -> list[Claim]:
    return [
        Claim(id=f"c{n}", quote=f"quote {n}", statement=f"Statement {n}.", kind="behavior")
        for n in range(1, count + 1)
    ]


class Concurrency:
    """Counts how many fake pipelines are inside a stage at once, across jobs."""

    def __init__(self) -> None:
        self.now = 0
        self.peak = 0

    def enter(self) -> None:
        self.now += 1
        self.peak = max(self.peak, self.now)

    def leave(self) -> None:
        self.now -= 1


class FakePipeline:
    """Each stage waits on an event the test controls (open unless listed in `gated`).

    It records the calls, the review id each stage ran under and every `CancelledError` it sees.
    `teardown_seconds` makes a cancelled stage take that long to clean up, like a tree kill; a second
    cancel during that cleanup is counted in `interrupted_teardowns`.
    """

    def __init__(
        self,
        *,
        claim_count: int = 2,
        gated: Iterable[Stage] = (),
        raises: dict[Stage, BaseException] | None = None,
        call_hook: bool = True,
        teardown_seconds: float = 0.0,
        concurrency: Concurrency | None = None,
    ) -> None:
        gated_stages = set(gated)
        self.gates = {stage: asyncio.Event() for stage in STAGES}
        for stage in STAGES:
            if stage not in gated_stages:
                self.gates[stage].set()
        self.entered = {stage: asyncio.Event() for stage in STAGES}
        self.claims = claims(claim_count)
        self.raises = raises or {}
        self.call_hook = call_hook
        self.teardown_seconds = teardown_seconds
        self.concurrency = concurrency
        self.calls: list[Stage] = []
        self.review_ids: list[str | None] = []
        self.cancellations = 0
        self.interrupted_teardowns = 0
        self.snapshot = snapshot()
        self.verdicts = VerdictSet(head_sha=HEAD_SHA, verdicts=[])

    def open(self, stage: Stage) -> None:
        self.gates[stage].set()

    async def fetch(self) -> PullRequestSnapshot:
        await self._stage("fetch")
        return self.snapshot

    async def extract(self, snapshot: PullRequestSnapshot) -> ClaimSet:
        await self._stage("extract")
        return ClaimSet(claims=self.claims)

    async def review(
        self,
        snapshot: PullRequestSnapshot,
        claims: list[Claim],
        on_evidence_ready: Callable[[], None],
    ) -> VerdictSet:
        if self.call_hook:
            on_evidence_ready()
        await self._stage("review")
        return self.verdicts

    async def _stage(self, stage: Stage) -> None:
        self.calls.append(stage)
        self.review_ids.append(current_review_id())
        self.entered[stage].set()
        if self.concurrency is not None:
            self.concurrency.enter()
        try:
            await self.gates[stage].wait()
        except asyncio.CancelledError:
            self.cancellations += 1
            await self._teardown()
            raise
        finally:
            if self.concurrency is not None:
                self.concurrency.leave()
        if stage in self.raises:
            raise self.raises[stage]

    async def _teardown(self) -> None:
        if self.teardown_seconds <= 0:
            return
        try:
            await asyncio.sleep(self.teardown_seconds)
        except asyncio.CancelledError:
            self.interrupted_teardowns += 1
            raise
