"""Runs labeled cases through the app's own review path, one case at a time.

For each case: fetch the pull request once, skip it if its head commit isn't the labeled one, then
assess the case's gold claims (claim extraction is never run) in each requested mode with
`review.pipeline.run_review`. Cases run sequentially so review times mean something and deep
review's one-at-a-time limit holds.

A failure marks only that case errored, with a reason class (an error code, `timeout`, or
`unexpected_error`); the exception's text is never kept or logged, because it can carry PR or
repository content. With both modes, a case counts only if both modes scored it, so the side-by-side
numbers cover the same cases.
"""

import asyncio
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from pr_evidence_reviewer.checkout.cache import ArchiveSource, CheckoutCache
from pr_evidence_reviewer.checkout.working_tree import stale_after, sweep_stale_trees
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.domain.claims import Claim
from pr_evidence_reviewer.domain.pull_request import PullRequestSnapshot, parse_pull_request_url
from pr_evidence_reviewer.domain.verdicts import ClaimStatus, ReviewMode, Verdict, VerdictSet
from pr_evidence_reviewer.errors import ReviewerError
from pr_evidence_reviewer.evaluation.cases import EvalCase, Language
from pr_evidence_reviewer.evidence.store import PacketStore
from pr_evidence_reviewer.llm.base import AgentExplorer, LLMProvider
from pr_evidence_reviewer.llm.selection import resolve_deep_provider, resolve_provider
from pr_evidence_reviewer.review.pipeline import PullRequestSource, ReviewServices, run_review

logger = logging.getLogger(__name__)

CaseStatus = Literal["scored", "skipped", "errored"]
Assessor = LLMProvider | AgentExplorer

HEAD_SHA_MISMATCH = "head_sha_mismatch"
NOT_OWNER_REVIEWED = "not_owner_reviewed"
ALL_CLAIMS_FAILED = "all_claims_failed"
PAIRED_MODE_ERRORED = "paired_mode_errored"
TIMEOUT = "timeout"
UNEXPECTED_ERROR = "unexpected_error"


@dataclass(frozen=True)
class EvalEnvironment:
    """The outside world an eval run talks to. Tests pass fakes (no network, no CLI)."""

    snapshot_source: PullRequestSource
    providers: Sequence[LLMProvider]
    archive_source: ArchiveSource


class ClaimOutcome(BaseModel, frozen=True):
    claim_id: str
    gold: Verdict
    diff_only: Verdict
    predicted: ClaimStatus


class CaseOutcome(BaseModel, frozen=True):
    """One case in one mode. `seconds` is the review time; `claims` is empty unless scored."""

    case_id: str
    language: Language
    mode: ReviewMode
    status: CaseStatus
    reason: str | None = None
    seconds: float | None = None
    owner_reviewed: bool
    claims: tuple[ClaimOutcome, ...] = ()


class EvalRun(BaseModel, frozen=True):
    provider: str
    model: str | None
    outcomes: list[CaseOutcome]


def reason_class(error: BaseException) -> str:
    """What kind of failure, never what it said."""
    if isinstance(error, ReviewerError):
        return error.code
    if isinstance(error, TimeoutError):
        return TIMEOUT
    return UNEXPECTED_ERROR


def predicted_statuses(verdicts: VerdictSet, claim_ids: Sequence[str]) -> dict[str, ClaimStatus]:
    """Each claim's predicted status. A claim the verdict set doesn't cover counts as failed."""
    by_id = {verdict.claim_id: verdict.status for verdict in verdicts.verdicts}
    return {claim_id: by_id.get(claim_id, "analysis_failed") for claim_id in claim_ids}


def skipped_outcome(case: EvalCase, mode: ReviewMode, reason: str) -> CaseOutcome:
    return _outcome(case, mode, "skipped", reason)


async def resolve_assessors(
    providers: Sequence[LLMProvider], modes: Sequence[ReviewMode], provider_id: str | None
) -> dict[ReviewMode, Assessor]:
    """One provider for every mode. With both modes and no choice, the deep provider is picked
    first and pinned for standard, so both columns come from the same provider."""
    chosen: dict[ReviewMode, Assessor] = {}
    if "deep" in modes:
        deep = await resolve_deep_provider(providers, provider_id)
        chosen["deep"] = deep
        provider_id = deep.id
    if "standard" in modes:
        chosen["standard"] = await resolve_provider(providers, provider_id)
    return {mode: chosen[mode] for mode in modes}


class EvalRunner:
    def __init__(
        self,
        env: EvalEnvironment,
        settings: Settings,
        *,
        log_ids: bool,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._env = env
        self._settings = settings
        self._log_ids = log_ids
        self._clock = clock

    async def run(
        self, cases: Sequence[EvalCase], modes: Sequence[ReviewMode], provider_id: str | None
    ) -> EvalRun:
        """Provider errors (unknown, not ready, no deep review) raise before any case runs."""
        assessors = await resolve_assessors(self._env.providers, modes, provider_id)
        services = await self._services()
        outcomes: list[CaseOutcome] = []
        models: list[str] = []
        for case in cases:
            case_outcomes = await self._run_case(services, case, assessors, models)
            for outcome in case_outcomes:
                self._log(outcome)
            outcomes.extend(case_outcomes)
        provider = next(iter(assessors.values())).id
        return EvalRun(provider=provider, model=models[0] if models else None, outcomes=outcomes)

    async def _services(self) -> ReviewServices:
        """Built inside the running loop, as the app's lifespan does: the cache's locks and the
        deep-review slot belong to it."""
        settings = self._settings
        packets = PacketStore(settings.packets_dir, ttl=settings.retention_ttl)
        checkouts = CheckoutCache(
            settings.cache_dir,
            self._env.archive_source,
            max_bytes=settings.checkout_cache_max_bytes,
            ttl=settings.retention_ttl,
            also_retain=packets.remove_expired_if_due,
        )
        # Only copies too old to belong to a review still running (a `prev serve` may share the
        # cache folder), unlike the server's startup sweep.
        await asyncio.to_thread(
            sweep_stale_trees,
            settings.worktrees_dir,
            older_than=stale_after(settings.deep_review_timeout_seconds),
        )
        return ReviewServices(
            snapshot_source=self._env.snapshot_source,
            providers=self._env.providers,
            checkouts=checkouts,
            packets=packets,
            settings=settings,
            deep_reviews=asyncio.Semaphore(settings.deep_review_max_concurrent),
        )

    async def _run_case(
        self,
        services: ReviewServices,
        case: EvalCase,
        assessors: Mapping[ReviewMode, Assessor],
        models: list[str],
    ) -> list[CaseOutcome]:
        try:
            snapshot = await services.snapshot_source.fetch_snapshot(
                parse_pull_request_url(case.url)
            )
        except Exception as error:
            return [_outcome(case, mode, "errored", reason_class(error)) for mode in assessors]
        if snapshot.head.sha != case.head_sha:
            return [skipped_outcome(case, mode, HEAD_SHA_MISMATCH) for mode in assessors]
        claims = [
            Claim(id=claim.id, quote=claim.quote, statement=claim.statement, kind=claim.kind)
            for claim in case.claims
        ]
        outcomes = [
            await self._review(services, case, mode, assessor, snapshot, claims, models)
            for mode, assessor in assessors.items()
        ]
        return _paired(outcomes)

    async def _review(
        self,
        services: ReviewServices,
        case: EvalCase,
        mode: ReviewMode,
        assessor: Assessor,
        snapshot: PullRequestSnapshot,
        claims: list[Claim],
        models: list[str],
    ) -> CaseOutcome:
        started = self._clock()
        try:
            if mode == "deep":
                async with services.deep_reviews:
                    verdicts = await run_review(services, mode, assessor, snapshot, claims)
            else:
                verdicts = await run_review(services, mode, assessor, snapshot, claims)
        except Exception as error:
            return _outcome(case, mode, "errored", reason_class(error))
        seconds = self._clock() - started
        if verdicts.model is not None:
            models.append(verdicts.model)
        predicted = predicted_statuses(verdicts, [claim.id for claim in case.claims])
        if all(status == "analysis_failed" for status in predicted.values()):
            return _outcome(case, mode, "errored", ALL_CLAIMS_FAILED)
        scored = tuple(
            ClaimOutcome(
                claim_id=claim.id,
                gold=claim.verdict,
                diff_only=claim.diff_only_verdict,
                predicted=predicted[claim.id],
            )
            for claim in case.claims
        )
        return _outcome(case, mode, "scored", None, seconds=seconds, claims=scored)

    def _log(self, outcome: CaseOutcome) -> None:
        extra: dict[str, object] = {
            "mode": outcome.mode,
            "status": outcome.status,
            "reason": outcome.reason,
        }
        if self._log_ids:
            extra["case_id"] = outcome.case_id
        logger.info("Eval case finished", extra=extra)


def _paired(outcomes: list[CaseOutcome]) -> list[CaseOutcome]:
    """With more than one mode, a case is scored in all of them or in none."""
    if len(outcomes) < 2 or all(outcome.status == "scored" for outcome in outcomes):
        return outcomes
    return [
        (
            outcome.model_copy(
                update={
                    "status": "errored",
                    "reason": PAIRED_MODE_ERRORED,
                    "seconds": None,
                    "claims": (),
                }
            )
            if outcome.status == "scored"
            else outcome
        )
        for outcome in outcomes
    ]


def _outcome(
    case: EvalCase,
    mode: ReviewMode,
    status: CaseStatus,
    reason: str | None,
    *,
    seconds: float | None = None,
    claims: tuple[ClaimOutcome, ...] = (),
) -> CaseOutcome:
    return CaseOutcome(
        case_id=case.case_id,
        language=case.language,
        mode=mode,
        status=status,
        reason=reason,
        seconds=seconds,
        owner_reviewed=case.owner_reviewed,
        claims=claims,
    )
