"""Threat T2 (audit H1): the context window comes from the model itself, and fails closed.

Ollama quietly shrinks `num_ctx` to the model's trained length and cuts what doesn't fit, so the
adapter asks `POST /api/show` for that length before it sends any PR text.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from pr_evidence_reviewer.errors import (
    ProviderFailedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ReviewerError,
)
from pr_evidence_reviewer.llm.ollama import (
    CONTEXT_UNKNOWN,
    HTTP_ERROR,
    MAX_CONTEXT_TOKENS,
    MAX_SHOW_BYTES,
    MODEL_MISSING,
    TOO_LONG,
    UNREACHABLE,
)
from tests.llm.test_ollama import (
    GOOD,
    MODEL,
    REQUEST,
    SYSTEM,
    Answer,
    Handler,
    answer,
    chat,
    fail_with,
    provider,
    request_with,
    sent,
    show_body,
    streamed,
)

pytestmark = pytest.mark.anyio


def schema_bytes() -> int:
    return len(REQUEST.json_schema_text().encode())


def needing(tokens: int) -> str:
    """ASCII PR text whose estimate, ceil(bytes / 2) + 4096, is exactly `tokens`."""
    return "a" * (2 * (tokens - 4096) - len(SYSTEM.encode()) - schema_bytes())


async def test_a_prompt_too_big_for_an_8k_model_is_refused_before_any_pr_text_is_sent() -> None:
    ollama, recorder = provider(answer(chat()), context_length=8192)

    with pytest.raises(ProviderFailedError) as raised:
        await ollama.complete_structured(request_with(needing(16384)))

    assert raised.value.message == TOO_LONG
    assert recorder.requests == []
    [show] = recorder.shows
    assert show.method == "POST"
    assert json.loads(show.content) == {"model": MODEL}
    assert show.headers["accept-encoding"] == "identity"


async def test_a_small_prompt_on_an_8k_model_uses_the_whole_8k_window() -> None:
    ollama, recorder = provider(answer(chat()), context_length=8192)

    await ollama.complete_structured(REQUEST)

    assert sent(recorder)["options"]["num_ctx"] == 8192


async def test_a_prompt_that_just_fits_an_8k_model_is_sent() -> None:
    ollama, recorder = provider(answer(chat(prompt_eval_count=4000)), context_length=8192)

    await ollama.complete_structured(request_with(needing(8192)))

    assert sent(recorder)["options"]["num_ctx"] == 8192


@pytest.mark.parametrize(
    ("context_length", "needed", "num_ctx"),
    [
        pytest.param(32768, 20000, 32768, id="window-is-the-model"),
        pytest.param(24576, 20000, 24576, id="not-a-power-of-two"),
        pytest.param(131072, 40000, MAX_CONTEXT_TOKENS, id="ceiling-below-the-model"),
    ],
)
async def test_num_ctx_never_goes_past_the_models_own_window(
    context_length: int, needed: int, num_ctx: int
) -> None:
    ollama, recorder = provider(answer(chat()), context_length=context_length)

    await ollama.complete_structured(request_with(needing(needed)))

    assert sent(recorder)["options"]["num_ctx"] == num_ctx


async def test_a_model_with_no_room_for_a_reply_is_never_sent_anything() -> None:
    ollama, recorder = provider(answer(chat()), context_length=4096)

    with pytest.raises(ProviderFailedError) as raised:
        await ollama.complete_structured(REQUEST)

    assert raised.value.message == TOO_LONG
    assert recorder.requests == []


async def test_the_after_reply_check_uses_the_models_window() -> None:
    """On an 8k model, counts that would be fine in 16k are past the edge."""
    ollama, _ = provider(answer(chat(prompt_eval_count=7900, eval_count=36)), context_length=8192)

    with pytest.raises(ProviderFailedError) as raised:
        await ollama.complete_structured(REQUEST)

    assert raised.value.message == TOO_LONG


# Missing or implausible counts fail closed: one token per UTF-8 byte of the prompt.


def without_counts(**counts: Any) -> dict[str, Any]:
    envelope = chat()
    del envelope["prompt_eval_count"], envelope["eval_count"]
    envelope.update(counts)
    return envelope


@pytest.mark.parametrize(
    "counts",
    [
        pytest.param({}, id="missing"),
        pytest.param({"prompt_eval_count": "15000"}, id="text"),
        pytest.param({"prompt_eval_count": 10**12}, id="absurd"),
        pytest.param({"prompt_eval_count": True}, id="bool"),
    ],
)
async def test_a_large_prompt_without_usable_counts_is_refused(counts: dict[str, Any]) -> None:
    # About 14k tokens estimated, so a 16k window; 20k bytes could be 20k tokens.
    ollama, recorder = provider(answer(without_counts(**counts)))

    with pytest.raises(ProviderFailedError) as raised:
        await ollama.complete_structured(request_with("a" * 20000))

    assert raised.value.message == TOO_LONG
    assert sent(recorder)["options"]["num_ctx"] == 16384


async def test_without_counts_a_prompt_that_fits_at_a_token_per_byte_is_accepted() -> None:
    ollama, recorder = provider(answer(without_counts()))

    result = await ollama.complete_structured(request_with("a" * 10000))

    assert result.output == Answer.model_validate(GOOD)
    assert sent(recorder)["options"]["num_ctx"] == 16384


async def test_the_same_large_prompt_is_accepted_when_ollama_reports_its_counts() -> None:
    ollama, _ = provider(answer(chat(prompt_eval_count=10000, eval_count=15)))

    result = await ollama.complete_structured(request_with("a" * 20000))

    assert result.output == Answer.model_validate(GOOD)


async def test_a_missing_reply_count_counts_the_reply_at_a_token_per_byte() -> None:
    """16384 - 256 = 16128; a 200-byte reply after 16000 prompt tokens is past it."""
    content = json.dumps({"claims": ["x" * 200]})
    envelope = without_counts(prompt_eval_count=16000)
    envelope["message"]["content"] = content
    ollama, _ = provider(answer(envelope))

    with pytest.raises(ProviderFailedError) as raised:
        await ollama.complete_structured(request_with("a" * 12000))

    assert raised.value.message == TOO_LONG


# /api/show failures: nothing is guessed, and no PR text is sent.


def stalled_show(_: httpx.Request) -> httpx.Response:
    async def stall() -> AsyncIterator[bytes]:
        await asyncio.sleep(30)
        yield b"{}"

    return httpx.Response(200, content=stall())


@pytest.mark.parametrize(
    ("show", "error_type", "message"),
    [
        pytest.param(
            answer({"error": "boom"}, status=500),
            ProviderFailedError,
            HTTP_ERROR.format(status=500),
            id="http-500",
        ),
        pytest.param(
            answer({"error": "model not found"}, status=404),
            ProviderUnavailableError,
            MODEL_MISSING.format(model=MODEL),
            id="http-404",
        ),
        pytest.param(
            fail_with(httpx.ConnectError), ProviderUnavailableError, UNREACHABLE, id="refused"
        ),
        pytest.param(
            answer({"license": "MIT"}),
            ProviderFailedError,
            CONTEXT_UNKNOWN.format(model=MODEL),
            id="no-model-info",
        ),
        pytest.param(
            answer(show_body(architecture=None)),
            ProviderFailedError,
            CONTEXT_UNKNOWN.format(model=MODEL),
            id="no-architecture",
        ),
        pytest.param(
            answer({"model_info": {"general.architecture": "llama"}}),
            ProviderFailedError,
            CONTEXT_UNKNOWN.format(model=MODEL),
            id="no-context-length",
        ),
        pytest.param(
            answer(show_body(context_length="131072")),
            ProviderFailedError,
            CONTEXT_UNKNOWN.format(model=MODEL),
            id="length-as-text",
        ),
        pytest.param(
            answer(show_body(context_length=0)),
            ProviderFailedError,
            CONTEXT_UNKNOWN.format(model=MODEL),
            id="length-zero",
        ),
        pytest.param(
            answer(show_body(context_length=-8192)),
            ProviderFailedError,
            CONTEXT_UNKNOWN.format(model=MODEL),
            id="length-negative",
        ),
        pytest.param(
            answer(show_body(context_length=True)),
            ProviderFailedError,
            CONTEXT_UNKNOWN.format(model=MODEL),
            id="length-bool",
        ),
        pytest.param(
            answer(show_body(context_length=8192.5)),
            ProviderFailedError,
            CONTEXT_UNKNOWN.format(model=MODEL),
            id="length-float",
        ),
        pytest.param(
            lambda _: streamed(200, b"<html>"),
            ProviderFailedError,
            CONTEXT_UNKNOWN.format(model=MODEL),
            id="not-json",
        ),
        pytest.param(
            lambda _: streamed(200, b" " * (MAX_SHOW_BYTES + 1)),
            ProviderFailedError,
            CONTEXT_UNKNOWN.format(model=MODEL),
            id="oversized",
        ),
    ],
)
async def test_when_the_model_details_fail_nothing_is_sent_and_the_error_is_fixed(
    show: Handler, error_type: type[ReviewerError], message: str
) -> None:
    ollama, recorder = provider(answer(chat()), show=show)

    with pytest.raises(error_type) as raised:
        await ollama.complete_structured(REQUEST)

    assert raised.value.message == message
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert recorder.requests == []
    assert len(recorder.shows) == 1


async def test_model_details_that_never_arrive_run_into_the_review_deadline() -> None:
    ollama, recorder = provider(answer(chat()), show=stalled_show, timeout=0.05)

    with pytest.raises(ProviderTimeoutError):
        await ollama.complete_structured(REQUEST)

    assert recorder.requests == []


def test_the_unknown_context_message_says_what_to_do() -> None:
    message = CONTEXT_UNKNOWN.format(model=MODEL)

    assert MODEL in message
    assert "Update Ollama" in message
    assert "--ollama-model" in message


async def test_the_window_is_asked_for_once_per_provider() -> None:
    ollama, recorder = provider(answer(chat()), context_length=8192)

    await ollama.complete_structured(REQUEST)
    await ollama.complete_structured(REQUEST)

    assert len(recorder.shows) == 1
    assert len(recorder.requests) == 2


async def test_a_failed_lookup_is_not_remembered() -> None:
    answers = iter([answer({"error": "busy"}, status=503), answer(show_body(8192))])
    ollama, recorder = provider(answer(chat()), show=lambda request: next(answers)(request))

    with pytest.raises(ProviderFailedError):
        await ollama.complete_structured(REQUEST)
    await ollama.complete_structured(REQUEST)

    assert len(recorder.shows) == 2
    assert sent(recorder)["options"]["num_ctx"] == 8192


async def test_a_prompt_over_the_ceiling_asks_ollama_nothing_at_all() -> None:
    ollama, recorder = provider(answer(chat()))

    with pytest.raises(ProviderFailedError) as raised:
        await ollama.complete_structured(request_with(needing(MAX_CONTEXT_TOKENS + 1)))

    assert raised.value.message == TOO_LONG
    assert recorder.requests == []
    assert recorder.shows == []
