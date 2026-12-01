"""The standard review: check out the head commit, build and save the evidence packet, ask the
model, and check every citation against what it was shown.

A provider failure never fails the review either: every claim is marked analysis failed, with a note
that names the provider and says why, so nothing reads as a verdict.

A checkout that can't be fetched or read never fails the review. The review falls back to the diff
and CI checks, says so in an evidence gap, and marks the evidence incomplete, so a supported verdict
carries a warning. A gap is never approval. Disk work (building, saving and citation reads) runs in
a worker thread so the event loop stays responsive; cache state is only touched on the loop.
"""

import asyncio
import logging
import secrets
from collections.abc import Callable

from pr_evidence_reviewer.checkout.archive import RepoName
from pr_evidence_reviewer.checkout.cache import CheckoutCache, CheckoutTarget
from pr_evidence_reviewer.checkout.reader import (
    CheckoutReader,
    CheckoutReadError,
    UnsafePathError,
)
from pr_evidence_reviewer.domain.claims import Claim
from pr_evidence_reviewer.domain.evidence import EvidencePacket
from pr_evidence_reviewer.domain.pull_request import PullRequestSnapshot, split_repo_full_name
from pr_evidence_reviewer.domain.verdicts import VerdictSet
from pr_evidence_reviewer.errors import (
    CheckoutUnavailableError,
    GitHubAuthError,
    ProviderFailedError,
    ProviderInvalidOutputError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RepositoryTooLargeError,
)
from pr_evidence_reviewer.evidence.builder import DEFAULT_BUDGETS, Budgets, build_packet
from pr_evidence_reviewer.evidence.render import render_packet
from pr_evidence_reviewer.evidence.store import PacketStore
from pr_evidence_reviewer.llm.base import LLMProvider
from pr_evidence_reviewer.review.citations import (
    CheckoutCitationChecker,
    CitationChecker,
    SnapshotCitationChecker,
)
from pr_evidence_reviewer.review.verdicts import (
    MAX_CLAIMS_CHARS,
    NO_CLAIMS_NOTE,
    ClaimAssessor,
    provider_failed,
    verdict_set,
)

logger = logging.getLogger(__name__)

NOT_SAVED_NOTE = (
    "The evidence for this review couldn't be saved on this computer. The verdicts aren't affected."
)
CHANGED_WHILE_READING = (
    "The saved copy of the repository changed while it was being read, for example because it was "
    "cleared. Run the review again to include the repository's code."
)
UNSAFE_NAME = "A file in the repository has a name the reviewer can't read safely."

# Errors from fetching or reading the checkout. Each carries a fixed, user-safe message.
CHECKOUT_ERRORS = (CheckoutUnavailableError, RepositoryTooLargeError, GitHubAuthError)
# Errors from reading a published checkout mid-review: the review falls back to the diff.
READ_ERRORS = (CheckoutReadError, UnsafePathError)
# Errors from the model call. Each carries a fixed, user-safe message; the raw output stays out.
PROVIDER_ERRORS = (
    ProviderTimeoutError,
    ProviderInvalidOutputError,
    ProviderFailedError,
    ProviderUnavailableError,
)


class StandardReview:
    def __init__(
        self,
        provider: LLMProvider,
        checkouts: CheckoutCache,
        store: PacketStore,
        *,
        new_boundary: Callable[[], str] = lambda: secrets.token_hex(8),
        budgets: Budgets = DEFAULT_BUDGETS,
        max_claims_chars: int = MAX_CLAIMS_CHARS,
    ) -> None:
        self._provider = provider
        self._assessor = ClaimAssessor(provider, new_boundary, max_claims_chars)
        self._checkouts = checkouts
        self._store = store
        self._budgets = budgets

    async def run(
        self,
        snapshot: PullRequestSnapshot,
        claims: list[Claim],
        *,
        on_evidence_ready: Callable[[], None] | None = None,
    ) -> VerdictSet:
        """One model call for all claims that fit. A provider error marks every claim analysis
        failed; it is never a verdict. `on_evidence_ready` is called once, after the packet is
        built (with or without the repository) and before the model is asked."""
        if not claims:
            return VerdictSet(head_sha=snapshot.head.sha, verdicts=[], notes=[NO_CLAIMS_NOTE])
        sent = self._assessor.claims_to_send(claims)
        problem: str | None = None
        try:
            async with self._checkouts.lease(checkout_target(snapshot)) as checkout:
                reader = CheckoutReader(checkout)
                try:
                    packet = await asyncio.to_thread(
                        build_packet, snapshot, reader, sent, self._budgets
                    )
                except READ_ERRORS as error:
                    problem = read_problem(error)
                    logger.warning(
                        "Reviewing without the repository",
                        extra={"reason": type(error).__name__},
                    )
                else:
                    return await self._review(claims, sent, packet, reader, on_evidence_ready)
        except CHECKOUT_ERRORS as error:
            logger.warning("Reviewing without the repository", extra={"reason": error.code})
            problem = error.message
        packet = await asyncio.to_thread(
            build_packet, snapshot, None, sent, self._budgets, checkout_problem=problem
        )
        return await self._review(claims, sent, packet, None, on_evidence_ready)

    async def _review(
        self,
        claims: list[Claim],
        sent: list[Claim],
        packet: EvidencePacket,
        reader: CheckoutReader | None,
        on_evidence_ready: Callable[[], None] | None,
    ) -> VerdictSet:
        saved = await asyncio.to_thread(self._store.save, packet)
        text, shown = render_packet(packet)
        if on_evidence_ready is not None:
            on_evidence_ready()
        try:
            result = await self._assessor.ask(sent, text)
        except PROVIDER_ERRORS as error:
            # Only the code: the error's cause can hold the model's reply or the CLI's output.
            logger.warning(
                "Couldn't assess the claims",
                extra={"reason": error.code, "provider": self._provider.id},
            )
            return provider_failed(claims, packet.snapshot.head_sha, self._provider, error.message)
        checker: CitationChecker = (
            SnapshotCitationChecker(shown)
            if reader is None
            else CheckoutCitationChecker(reader, packet.snapshot.head_sha, shown, index=shown)
        )
        try:
            verdicts = await asyncio.to_thread(verdict_set, claims, sent, result, packet, checker)
        except READ_ERRORS as error:
            # The cached copy changed under the lease (another process cleared it). Check the
            # citations against the diff and CI only, and say the evidence is incomplete.
            logger.warning(
                "Checking citations without the repository",
                extra={"reason": type(error).__name__},
            )
            verdicts = verdict_set(
                claims, sent, result, packet, SnapshotCitationChecker(shown), incomplete=True
            )
        if saved:
            return verdicts
        return verdicts.model_copy(update={"notes": [*verdicts.notes, NOT_SAVED_NOTE]})


def read_problem(error: CheckoutReadError | UnsafePathError) -> str:
    """The user-safe reason for a gap; the error's own text is internal and never shown."""
    return UNSAFE_NAME if isinstance(error, UnsafePathError) else CHANGED_WHILE_READING


def checkout_target(snapshot: PullRequestSnapshot) -> CheckoutTarget:
    """The head commit, fetched from the fork it comes from when there is one."""
    fork = split_repo_full_name(snapshot.head_repo)
    return CheckoutTarget(
        owner=snapshot.ref.owner,
        repo=snapshot.ref.repo,
        sha=snapshot.head.sha,
        head_repo=RepoName(*fork) if fork is not None else None,
    )
