"""Picks the model provider for a review: the one the person chose, or else the first that's ready.

Every endpoint that calls a model resolves its provider here, so the rules and messages stay the same.
Status checks are cheap (no model call), but some do bounded blocking I/O: a CLI lookup on disk, or
Ollama's one short local HTTP probe. Async code calls `resolve_provider`, which runs them in a worker
thread so they never hold up the event loop.

Deep review has its own rule (`resolve_deep_provider`): only a provider whose id is in
`DEEP_PROVIDER_IDS` *and* that implements `AgentExplorer` may explore a repository. The protocol
check alone only proves the attributes exist (threat T5). Any other provider is refused before its
status is checked and before GitHub is called, never quietly run as a standard review.
"""

import asyncio
from collections.abc import Sequence

from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.errors import (
    DeepReviewUnsupportedError,
    ProviderUnavailableError,
    UnknownProviderError,
)
from pr_evidence_reviewer.llm.base import AgentExplorer, LLMProvider
from pr_evidence_reviewer.llm.claude_code import PROVIDER_ID as CLAUDE_CODE_ID
from pr_evidence_reviewer.llm.claude_code import ClaudeCodeProvider
from pr_evidence_reviewer.llm.codex import PROVIDER_ID as CODEX_ID
from pr_evidence_reviewer.llm.codex import CodexProvider
from pr_evidence_reviewer.llm.gemini import GeminiCliProvider
from pr_evidence_reviewer.llm.ollama import OllamaProvider

# The providers whose read-only exploration has been reviewed. Codex is left out on purpose: it
# can only read files through its shell (ADR 0006).
DEEP_PROVIDER_IDS = frozenset({CLAUDE_CODE_ID})
_DEEP_HINT = "Choose Claude Code for a deep review, or run a standard review."
CODEX_DEEP_REFUSAL = (
    "Codex can't do a deep review: it can only read a repository through its shell, which could "
    f"run the pull request's code. {_DEEP_HINT}"
)
NO_DEEP_PROVIDER = "No model provider here offers deep review. Run a standard review instead."


def default_providers(settings: Settings) -> list[LLMProvider]:
    """The signed-in CLI providers first, then the local model, which is opt-in (needs a model).
    The app and `prev eval` both build their providers here."""
    return [
        ClaudeCodeProvider(),
        CodexProvider(),
        GeminiCliProvider(),
        OllamaProvider(
            base_url=settings.ollama_url,
            model=settings.ollama_model,
            allow_remote=settings.ollama_allow_remote,
        ),
    ]


def select_provider(
    providers: Sequence[LLMProvider], provider_id: str | None = None
) -> LLMProvider:
    """Return the chosen provider if it's ready, or the first ready one when nothing was chosen.

    Raises UnknownProviderError (422) for an id this runner doesn't offer, and
    ProviderUnavailableError (503) with the provider's own reason when it isn't ready.
    """
    if provider_id is None:
        return _first_ready(providers)
    chosen = _find(providers, provider_id)
    _require_ready(chosen)
    return chosen


async def resolve_provider(
    providers: Sequence[LLMProvider], provider_id: str | None = None
) -> LLMProvider:
    """`select_provider` in a worker thread. The thread inherits the review id for the logs."""
    return await asyncio.to_thread(select_provider, providers, provider_id)


def select_deep_provider(
    providers: Sequence[LLMProvider], provider_id: str | None = None
) -> AgentExplorer:
    """Return the provider that will explore the repository for a deep review.

    A named provider that can't explore is refused with DeepReviewUnsupportedError (422) before
    its status is checked. With no name, the first ready explorer is used, and if none is offered
    at all the request is refused. Unknown ids and providers that aren't ready fail as in
    `select_provider`.
    """
    if provider_id is None:
        offered = [provider for provider in providers if _offers_deep_review(provider)]
        if not offered:
            raise DeepReviewUnsupportedError(NO_DEEP_PROVIDER)
        return _as_explorer(_first_ready(offered))
    chosen = _find(providers, provider_id)
    explorer = _as_explorer(chosen)
    _require_ready(chosen)
    return explorer


async def resolve_deep_provider(
    providers: Sequence[LLMProvider], provider_id: str | None = None
) -> AgentExplorer:
    """`select_deep_provider` in a worker thread, so status checks never block the event loop."""
    return await asyncio.to_thread(select_deep_provider, providers, provider_id)


def _offers_deep_review(provider: LLMProvider) -> bool:
    return provider.id in DEEP_PROVIDER_IDS and isinstance(provider, AgentExplorer)


def _as_explorer(provider: LLMProvider) -> AgentExplorer:
    if provider.id in DEEP_PROVIDER_IDS and isinstance(provider, AgentExplorer):
        return provider
    if provider.id == CODEX_ID:
        raise DeepReviewUnsupportedError(CODEX_DEEP_REFUSAL)
    raise DeepReviewUnsupportedError(f"{provider.name} doesn't offer deep review. {_DEEP_HINT}")


def _find(providers: Sequence[LLMProvider], provider_id: str) -> LLMProvider:
    chosen = next((provider for provider in providers if provider.id == provider_id), None)
    if chosen is None:
        # The id comes from the request, so it is never echoed back.
        names = ", ".join(provider.name for provider in providers)
        raise UnknownProviderError(
            f"That model provider isn't offered here. Choose one of: {names}."
        )
    return chosen


def _require_ready(provider: LLMProvider) -> None:
    status = provider.status()
    if not status.available:
        raise ProviderUnavailableError(status.detail)


def _first_ready(providers: Sequence[LLMProvider]) -> LLMProvider:
    statuses = [(provider, provider.status()) for provider in providers]
    for provider, status in statuses:
        if status.available:
            return provider
    details = " ".join(status.detail for _, status in statuses)
    raise ProviderUnavailableError(f"No model provider is ready. {details}".strip())
