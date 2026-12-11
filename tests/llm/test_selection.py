import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel

from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.errors import (
    DeepReviewUnsupportedError,
    ProviderUnavailableError,
    UnknownProviderError,
)
from pr_evidence_reviewer.keys.store import KeyProvider
from pr_evidence_reviewer.llm.anthropic_api import VENDOR as ANTHROPIC
from pr_evidence_reviewer.llm.base import ProviderStatus, StructuredRequest, StructuredResult
from pr_evidence_reviewer.llm.claude_code import ClaudeCodeProvider
from pr_evidence_reviewer.llm.codex import CodexProvider
from pr_evidence_reviewer.llm.gemini_api import VENDOR as GEMINI_API
from pr_evidence_reviewer.llm.hosted import HostedApiProvider, Vendor
from pr_evidence_reviewer.llm.openai_api import VENDOR as OPENAI
from pr_evidence_reviewer.llm.selection import (
    DEEP_PROVIDER_IDS,
    EXPLICIT_ONLY_IDS,
    default_providers,
    resolve_deep_provider,
    resolve_provider,
    select_deep_provider,
    select_provider,
)
from pr_evidence_reviewer.observability.context import current_review_id, review_context
from tests.llm.fakes import FakeProvider, StubRunner
from tests.llm.hosted_fakes import KEY, FakeKeys

MISSING = FakeProvider(available=False, provider_id="missing", name="Missing")
READY = FakeProvider(provider_id="ready", name="Ready")
ALSO_READY = FakeProvider(provider_id="also_ready", name="Also ready")


def test_without_a_choice_picks_the_first_ready_provider() -> None:
    assert select_provider([MISSING, READY, ALSO_READY]) is READY


def test_without_a_choice_and_nothing_ready_explains_each_provider() -> None:
    other = FakeProvider(available=False, provider_id="other")

    with pytest.raises(ProviderUnavailableError) as raised:
        select_provider([MISSING, other])

    assert raised.value.message == "No model provider is ready. Not installed. Not installed."


def test_without_any_providers_says_none_is_ready() -> None:
    with pytest.raises(ProviderUnavailableError, match=r"No model provider is ready."):
        select_provider([])


def test_a_choice_wins_over_order() -> None:
    assert select_provider([READY, ALSO_READY], "also_ready") is ALSO_READY


def test_a_chosen_provider_that_isnt_ready_gives_its_own_reason() -> None:
    with pytest.raises(ProviderUnavailableError) as raised:
        select_provider([READY, MISSING], "missing")

    assert raised.value.message == "Not installed."


def test_an_unknown_choice_lists_the_offered_providers_without_echoing_it() -> None:
    with pytest.raises(UnknownProviderError) as raised:
        select_provider([MISSING, READY], "<script>")

    assert raised.value.http_status == 422
    assert raised.value.message == (
        "That model provider isn't offered here. Choose one of: Missing, Ready."
    )


class LoopCheckingProvider(FakeProvider):
    """Records whether status() ran on a thread with an event loop running in it."""

    def __init__(self) -> None:
        super().__init__(provider_id="probing", name="Probing")
        self.loop_was_running: list[bool] = []
        self.review_ids: list[str | None] = []

    def status(self) -> ProviderStatus:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self.loop_was_running.append(False)
        else:
            self.loop_was_running.append(True)
        self.review_ids.append(current_review_id())
        return super().status()


@pytest.mark.anyio
async def test_resolve_provider_checks_status_off_the_event_loop() -> None:
    provider = LoopCheckingProvider()

    assert await resolve_provider([provider], None) is provider
    assert await resolve_provider([provider], "probing") is provider

    assert provider.loop_was_running == [False, False]


@pytest.mark.anyio
async def test_resolve_provider_raises_the_same_errors_as_select_provider() -> None:
    with pytest.raises(ProviderUnavailableError, match=r"Not installed\."):
        await resolve_provider([READY, MISSING], "missing")
    with pytest.raises(UnknownProviderError):
        await resolve_provider([READY], "elsewhere")


@pytest.mark.anyio
async def test_resolve_provider_keeps_the_review_id_for_the_logs() -> None:
    provider = LoopCheckingProvider()

    with review_context("review-1234"):
        await resolve_provider([provider], None)

    assert provider.review_ids == ["review-1234"]


# --- deep review (FR1, FR4, AC1, T5) -----------------------------------------------------------

CODEX_REFUSAL = (
    "Codex can't do a deep review: it can only read a repository through its shell, which could "
    "run the pull request's code. Choose Claude Code for a deep review, or run a standard review."
)


class StatusSpy(FakeProvider):
    """Counts status() calls, so a refused provider can be shown never to have been probed."""

    def __init__(self, provider_id: str, name: str, *, available: bool = True) -> None:
        super().__init__(available=available, provider_id=provider_id, name=name)
        self.status_calls = 0

    def status(self) -> ProviderStatus:
        self.status_calls += 1
        return super().status()


class FakeExplorer(StatusSpy):
    """Has every attribute of an AgentExplorer. Only its id decides whether it's trusted."""

    async def explore_structured[T: BaseModel](
        self,
        request: StructuredRequest[T],
        workdir: Path,
        *,
        timeout: float,
        max_output_bytes: int,
    ) -> StructuredResult[T]:
        raise AssertionError("never explored in selection tests")


def claude(runner: StubRunner | None = None, *, installed: bool = True) -> ClaudeCodeProvider:
    return ClaudeCodeProvider(
        which=lambda _: "/usr/local/bin/claude" if installed else None,
        runner=runner or StubRunner(AssertionError("never run")),
    )


def test_deep_review_is_offered_only_by_claude_code() -> None:
    assert frozenset({"claude_code"}) == DEEP_PROVIDER_IDS


def test_deep_review_picks_claude_code_by_name() -> None:
    chosen = claude()

    assert select_deep_provider([StatusSpy("codex", "Codex"), chosen], "claude_code") is chosen


def test_codex_is_refused_with_its_own_reason_without_being_probed() -> None:
    codex = StatusSpy("codex", "Codex")

    with pytest.raises(DeepReviewUnsupportedError) as raised:
        select_deep_provider([claude(), codex], "codex")

    assert raised.value.http_status == 422
    assert raised.value.code == "deep_review_unsupported"
    assert raised.value.message == CODEX_REFUSAL
    assert codex.status_calls == 0


def test_a_codex_stub_that_claims_to_explore_is_still_refused() -> None:
    runner = StubRunner(AssertionError("never run"))
    codex = CodexProvider(which=lambda _: "/usr/local/bin/codex", runner=runner)
    codex.explore_structured = FakeExplorer.explore_structured.__get__(codex)  # type: ignore[attr-defined]

    with pytest.raises(DeepReviewUnsupportedError, match="Codex can't do a deep review"):
        select_deep_provider([codex], "codex")
    with pytest.raises(DeepReviewUnsupportedError):
        select_deep_provider([codex])
    assert runner.argv == []


@pytest.mark.parametrize(("provider_id", "name"), [("gemini", "Gemini CLI"), ("ollama", "Ollama")])
def test_other_providers_are_refused_with_the_generic_reason(provider_id: str, name: str) -> None:
    other = FakeExplorer(provider_id, name)

    with pytest.raises(DeepReviewUnsupportedError) as raised:
        select_deep_provider([claude(), other], provider_id)

    assert raised.value.message == (
        f"{name} doesn't offer deep review. "
        "Choose Claude Code for a deep review, or run a standard review."
    )
    assert other.status_calls == 0


def test_a_mock_provider_is_refused() -> None:
    mock = MagicMock()
    mock.id = "mock"
    mock.name = "Mock"

    with pytest.raises(DeepReviewUnsupportedError):
        select_deep_provider([mock], "mock")
    with pytest.raises(DeepReviewUnsupportedError):
        select_deep_provider([mock])
    mock.status.assert_not_called()
    mock.explore_structured.assert_not_called()


def test_a_claude_code_id_without_the_explorer_method_is_refused() -> None:
    impostor = StatusSpy("claude_code", "Claude Code")

    with pytest.raises(DeepReviewUnsupportedError):
        select_deep_provider([impostor], "claude_code")
    assert impostor.status_calls == 0


def test_an_unknown_deep_provider_is_a_422_without_echoing_it() -> None:
    with pytest.raises(UnknownProviderError) as raised:
        select_deep_provider([claude()], "<script>")

    assert raised.value.http_status == 422
    assert "<script>" not in raised.value.message


def test_claude_code_not_installed_is_a_503_with_its_reason() -> None:
    with pytest.raises(ProviderUnavailableError, match="isn't installed") as raised:
        select_deep_provider([claude(installed=False)], "claude_code")

    assert raised.value.http_status == 503


def test_without_a_name_deep_review_picks_the_first_ready_explorer() -> None:
    codex = StatusSpy("codex", "Codex")
    chosen = claude()

    assert select_deep_provider([codex, chosen]) is chosen
    assert codex.status_calls == 0


def test_without_a_name_and_no_explorer_offered_deep_review_is_refused() -> None:
    codex = StatusSpy("codex", "Codex")
    gemini = StatusSpy("gemini", "Gemini CLI")

    with pytest.raises(DeepReviewUnsupportedError) as raised:
        select_deep_provider([codex, gemini])

    assert raised.value.message == (
        "No model provider here offers deep review. Run a standard review instead."
    )
    assert codex.status_calls == gemini.status_calls == 0


def test_without_a_name_and_claude_code_not_ready_explains_why() -> None:
    with pytest.raises(ProviderUnavailableError, match="isn't installed"):
        select_deep_provider([StatusSpy("codex", "Codex"), claude(installed=False)])


@pytest.mark.anyio
async def test_resolve_deep_provider_checks_status_off_the_event_loop() -> None:
    probe = LoopCheckingProvider()
    explorer = FakeExplorer("claude_code", "Claude Code")
    explorer.status = probe.status  # type: ignore[method-assign]

    assert await resolve_deep_provider([explorer], "claude_code") is explorer
    assert probe.loop_was_running == [False]


@pytest.mark.anyio
async def test_resolve_deep_provider_raises_the_refusal() -> None:
    with pytest.raises(DeepReviewUnsupportedError, match="Codex can't"):
        await resolve_deep_provider([StatusSpy("codex", "Codex")], "codex")


# --- hosted API providers (api-key-adapters tasks 8 and 11, threat T4) -------------------------


def hosted_provider(vendor: Vendor, *, key: bool = True) -> HostedApiProvider:
    keys = FakeKeys({vendor.key: KEY} if key else {})
    return HostedApiProvider(vendor, keys, vendor.default_model)


HOSTED_VENDORS = [ANTHROPIC, OPENAI, GEMINI_API]


def test_the_hosted_providers_are_pick_only() -> None:
    assert frozenset({"anthropic_api", "openai_api", "gemini_api"}) == EXPLICIT_ONLY_IDS


def test_default_providers_lists_the_hosted_ones_after_the_clis_and_before_ollama(
    tmp_path: Path,
) -> None:
    settings = Settings(
        cache_dir=tmp_path / "cache",
        data_dir=tmp_path / "data",
        anthropic_model="claude-opus-4-1",
        openai_model="gpt-4.1",
        gemini_model="gemini-2.5-pro",
    )

    providers = default_providers(settings, FakeKeys())

    assert [provider.id for provider in providers] == [
        "claude_code",
        "codex",
        "gemini",
        "anthropic_api",
        "openai_api",
        "gemini_api",
        "ollama",
    ]
    hosted = {p.id: p for p in providers if isinstance(p, HostedApiProvider)}
    assert hosted["anthropic_api"].model == "claude-opus-4-1"
    assert hosted["openai_api"].model == "gpt-4.1"
    assert hosted["gemini_api"].model == "gemini-2.5-pro"


def test_default_providers_read_keys_from_the_given_store(tmp_path: Path) -> None:
    keys = FakeKeys({KeyProvider.OPENAI: KEY})

    providers = default_providers(Settings(data_dir=tmp_path / "data"), keys)

    ready = [p.id for p in providers if p.id in EXPLICIT_ONLY_IDS and p.status().available]
    assert ready == ["openai_api"]


@pytest.mark.parametrize("vendor", HOSTED_VENDORS, ids=lambda vendor: vendor.provider_id)
def test_a_hosted_provider_is_never_picked_without_its_name(vendor: Vendor) -> None:
    chosen = hosted_provider(vendor)

    with pytest.raises(ProviderUnavailableError) as raised:
        select_provider([MISSING, chosen])

    assert raised.value.message == (
        "No model provider can be chosen for you. "
        f"{vendor.name} is ready, but a provider that uses your API key is only used when you "
        f"name it: {vendor.provider_id}."
    )


def test_every_ready_hosted_provider_is_named_in_the_message() -> None:
    providers = [hosted_provider(vendor) for vendor in HOSTED_VENDORS]

    with pytest.raises(ProviderUnavailableError) as raised:
        select_provider(providers)

    assert raised.value.message == (
        "No model provider can be chosen for you. Anthropic API, OpenAI API and Gemini API are "
        "ready, but a provider that uses your API key is only used when you name it: "
        "anthropic_api, openai_api or gemini_api."
    )


def test_a_hosted_provider_without_a_key_isnt_mentioned_when_nothing_is_ready() -> None:
    providers = [hosted_provider(vendor, key=False) for vendor in HOSTED_VENDORS]

    with pytest.raises(ProviderUnavailableError) as raised:
        select_provider([MISSING, *providers])

    assert raised.value.message == "No model provider is ready. Not installed."


def test_a_ready_provider_after_a_hosted_one_is_picked_automatically() -> None:
    assert select_provider([hosted_provider(ANTHROPIC), MISSING, READY]) is READY


@pytest.mark.parametrize("vendor", HOSTED_VENDORS, ids=lambda vendor: vendor.provider_id)
def test_a_hosted_provider_chosen_by_name_is_used(vendor: Vendor) -> None:
    chosen = hosted_provider(vendor)

    assert select_provider([READY, chosen], vendor.provider_id) is chosen


@pytest.mark.parametrize("vendor", HOSTED_VENDORS, ids=lambda vendor: vendor.provider_id)
def test_a_hosted_provider_chosen_by_name_without_a_key_says_why(vendor: Vendor) -> None:
    chosen = hosted_provider(vendor, key=False)

    with pytest.raises(ProviderUnavailableError) as raised:
        select_provider([READY, chosen], vendor.provider_id)

    assert raised.value.message.startswith(f"No {vendor.vendor} API key is saved.")


@pytest.mark.parametrize("vendor", HOSTED_VENDORS, ids=lambda vendor: vendor.provider_id)
def test_a_hosted_provider_is_refused_for_deep_review(vendor: Vendor) -> None:
    with pytest.raises(DeepReviewUnsupportedError) as raised:
        select_deep_provider([claude(), hosted_provider(vendor)], vendor.provider_id)

    assert raised.value.http_status == 422
    assert raised.value.message == (
        f"{vendor.name} doesn't offer deep review. "
        "Choose Claude Code for a deep review, or run a standard review."
    )


def test_deep_review_never_picks_a_hosted_provider_automatically() -> None:
    providers = [hosted_provider(vendor) for vendor in HOSTED_VENDORS]

    with pytest.raises(DeepReviewUnsupportedError):
        select_deep_provider(providers)
