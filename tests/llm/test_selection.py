import asyncio

import pytest

from pr_evidence_reviewer.errors import ProviderUnavailableError, UnknownProviderError
from pr_evidence_reviewer.llm.base import ProviderStatus
from pr_evidence_reviewer.llm.selection import resolve_provider, select_provider
from pr_evidence_reviewer.observability.context import current_review_id, review_context
from tests.llm.fakes import FakeProvider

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
