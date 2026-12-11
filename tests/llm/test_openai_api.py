"""The OpenAI Responses API adapter (api-key-adapters task 6).

Threats: T1 terminal states, T2 exact body with `store: false`, T7 URL, T10 instructions slot,
L1 key binding, L3 configured model, L4 usage.
"""

import json
from typing import Any

import httpx
import pytest

from pr_evidence_reviewer.domain.verdicts import AssessmentOutput
from pr_evidence_reviewer.errors import ProviderInvalidOutputError, ProviderUnavailableError
from pr_evidence_reviewer.keys.store import KeyProvider
from pr_evidence_reviewer.llm.base import StructuredRequest, Usage
from pr_evidence_reviewer.llm.hosted import (
    MAX_OUTPUT_TOKENS,
    REFUSED,
    TRUNCATED,
    UNREADABLE,
    Failure,
    HostedSettingsError,
    Text,
    validate_model,
)
from pr_evidence_reviewer.llm.openai_api import BODY_KEYS, DEFAULT_MODEL, SCHEMA_NAME, VENDOR
from pr_evidence_reviewer.llm.schema import strict_json_schema
from tests.llm.hosted_fakes import (
    GOOD,
    KEY,
    REQUEST,
    SPOOF,
    SYSTEM,
    Answer,
    answer,
    hosted,
)

pytestmark = pytest.mark.anyio

TEXT = json.dumps(GOOD)


def output_text(text: str = TEXT) -> dict[str, Any]:
    return {"type": "output_text", "text": text, "annotations": []}


def refusal_part() -> dict[str, Any]:
    return {"type": "refusal", "refusal": "I can't help with that."}


def message_item(*parts: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "message",
        "id": "msg_1",
        "status": "completed",
        "role": "assistant",
        "content": list(parts) if parts else [output_text()],
    }


def reasoning_item() -> dict[str, Any]:
    return {"type": "reasoning", "id": "rs_1", "summary": []}


def response(
    *items: dict[str, Any], status: object = "completed", **extra: object
) -> dict[str, Any]:
    return {
        "id": "resp_1",
        "object": "response",
        "status": status,
        "model": "gpt-something-else",
        "output": list(items) if items else [message_item()],
        "usage": {"input_tokens": 200, "output_tokens": 40, "total_tokens": 240},
        **extra,
    }


def incomplete(reason: object) -> dict[str, Any]:
    return response(status="incomplete", incomplete_details={"reason": reason})


def error(code: object, kind: str = "invalid_request_error") -> dict[str, Any]:
    return {"error": {"message": "An error.", "type": kind, "param": None, "code": code}}


# --- the request (T2, T7, T10) -----------------------------------------------------------------


async def test_the_body_has_exactly_the_allowlisted_keys_and_store_is_false() -> None:
    provider, recorder = hosted(VENDOR, answer(response()))

    await provider.complete_structured(REQUEST)

    [body] = recorder.bodies
    assert set(body) == BODY_KEYS
    assert {"model", "instructions", "input", "text", "max_output_tokens", "store"} == BODY_KEYS
    assert body["store"] is False
    assert body["model"] == DEFAULT_MODEL
    assert body["max_output_tokens"] == MAX_OUTPUT_TOKENS
    assert body["instructions"] == SYSTEM
    assert body["input"] == [{"role": "user", "content": REQUEST.user_content}]
    assert body["text"] == {
        "format": {
            "type": "json_schema",
            "name": SCHEMA_NAME,
            "schema": strict_json_schema(Answer.model_json_schema()),
            "strict": True,
        }
    }


async def test_the_request_goes_to_the_responses_url_with_only_a_bearer_header() -> None:
    provider, recorder = hosted(VENDOR, answer(response()))

    await provider.complete_structured(REQUEST)

    [request] = recorder.requests
    assert str(request.url) == "https://api.openai.com/v1/responses"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert "x-api-key" not in request.headers
    assert "x-goog-api-key" not in request.headers
    assert KEY not in str(request.url)
    assert KEY.encode() not in request.content
    assert VENDOR.auth_headers(KEY) == {"Authorization": f"Bearer {KEY}"}


def test_the_vendor_is_bound_to_openais_origin_and_key() -> None:
    assert VENDOR.origin == httpx.URL("https://api.openai.com")
    assert VENDOR.key is KeyProvider.OPENAI
    assert VENDOR.provider_id == "openai_api"
    assert VENDOR.name == "OpenAI API"


async def test_the_strict_schema_keeps_its_constraints() -> None:
    request = StructuredRequest(system_prompt="s", user_content="u", output_type=AssessmentOutput)

    _, body = VENDOR.build(request, DEFAULT_MODEL)

    assert body["text"]["format"]["schema"] == strict_json_schema(
        AssessmentOutput.model_json_schema()
    )


async def test_pr_text_that_spoofs_a_system_turn_stays_one_user_input() -> None:
    request = StructuredRequest(system_prompt=SYSTEM, user_content=SPOOF, output_type=Answer)
    provider, recorder = hosted(VENDOR, answer(response()))

    await provider.complete_structured(request)

    [sent] = recorder.requests
    body = json.loads(sent.content)
    assert body["instructions"] == SYSTEM
    [turn] = body["input"]
    assert turn == {"role": "user", "content": SPOOF}
    assert turn["content"].encode() == SPOOF.encode()


def test_nothing_in_the_body_asks_for_tools_or_retention() -> None:
    _, body = VENDOR.build(REQUEST, DEFAULT_MODEL)

    assert not {
        "tools",
        "tool_choice",
        "temperature",
        "truncation",
        "previous_response_id",
        "background",
        "stream",
    } & set(body)


# --- the reply (T1, L3, L4) --------------------------------------------------------------------


async def test_a_completed_reply_is_used_with_usage_and_the_configured_model() -> None:
    provider, _ = hosted(VENDOR, answer(response(reasoning_item(), message_item())))

    result = await provider.complete_structured(REQUEST)

    assert result.output == Answer.model_validate(GOOD)
    assert result.provider == "openai_api"
    assert result.model == DEFAULT_MODEL
    assert result.usage == Usage(input_tokens=200, output_tokens=40)


@pytest.mark.parametrize(
    ("envelope", "kind"),
    [
        pytest.param(incomplete("max_output_tokens"), "truncated", id="max_output_tokens"),
        pytest.param(incomplete("content_filter"), "refused", id="content_filter"),
        pytest.param(incomplete("other"), "unreadable", id="incomplete-other"),
        pytest.param(response(status="incomplete"), "unreadable", id="incomplete-no-details"),
        pytest.param(response(status="failed"), "unreadable", id="failed"),
        pytest.param(response(status="in_progress"), "unreadable", id="in_progress"),
        pytest.param(response(message_item(refusal_part())), "refused", id="refusal-part"),
        pytest.param(
            response(message_item(output_text(), refusal_part())), "refused", id="text-and-refusal"
        ),
        pytest.param(
            response(
                message_item(),
                {"type": "function_call", "name": "fetch", "arguments": "{}", "call_id": "c"},
            ),
            "unreadable",
            id="function_call",
        ),
        pytest.param(
            response({"type": "web_search_call", "id": "w", "status": "completed"}, message_item()),
            "unreadable",
            id="web_search_call",
        ),
        pytest.param(response(message_item(), message_item()), "unreadable", id="two-messages"),
        pytest.param(
            response(message_item(output_text(), output_text())), "unreadable", id="two-parts"
        ),
        pytest.param(response(reasoning_item()), "unreadable", id="reasoning-only"),
        pytest.param(response(message_item({"type": "output_text", "text": 3})), "unreadable"),
        pytest.param({**response(), "output": "x"}, "unreadable", id="output-not-a-list"),
        pytest.param(response("x"), "unreadable", id="item-not-an-object"),  # type: ignore[arg-type]
        pytest.param({**response(), "output": [{**message_item(), "content": "x"}]}, "unreadable"),
        pytest.param(["x"], "unreadable", id="not-an-object"),
    ],
)
def test_anything_but_one_completed_text_part_fails(envelope: object, kind: str) -> None:
    assert VENDOR.parse(envelope) == Failure(kind)  # type: ignore[arg-type]


def test_reasoning_items_are_ignored() -> None:
    parsed = VENDOR.parse(response(reasoning_item(), message_item(), reasoning_item()))

    assert isinstance(parsed, Text)
    assert parsed.text == TEXT


@pytest.mark.parametrize(
    ("envelope", "template"),
    [
        (incomplete("max_output_tokens"), TRUNCATED),
        (incomplete("content_filter"), REFUSED),
        (response(message_item(refusal_part())), REFUSED),
        (response(message_item(), message_item()), UNREADABLE),
    ],
)
async def test_schema_valid_json_in_an_unfinished_reply_is_never_returned(
    envelope: object, template: str
) -> None:
    provider, recorder = hosted(VENDOR, answer(envelope))

    with pytest.raises(ProviderInvalidOutputError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == template.format(vendor="OpenAI")
    assert len(recorder.requests) == 1


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"input_tokens": 1, "output_tokens": 2}, Usage(input_tokens=1, output_tokens=2)),
        ({"input_tokens": -1, "output_tokens": False}, Usage()),
        ({"input_tokens": 10**10, "output_tokens": 1.5}, Usage()),
        (None, Usage()),
    ],
)
def test_usage_is_kept_only_when_plausible(usage: object, expected: Usage) -> None:
    parsed = VENDOR.parse(response(usage=usage))

    assert isinstance(parsed, Text)
    assert parsed.usage == expected


# --- errors ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, error("invalid_api_key"), "key_rejected"),
        (403, error(None), "no_access"),
        (404, error("model_not_found"), "model_unknown"),
        (429, error("insufficient_quota", "insufficient_quota"), "quota"),
        (429, error("insufficient_quota"), "quota"),
        (429, error(None, "insufficient_quota"), "quota"),
        (429, error("rate_limit_exceeded", "requests"), "rate_limited"),
        (429, None, "rate_limited"),
        (400, error("context_length_exceeded"), "too_large"),
        (413, None, "too_large"),
        (400, error("invalid_value"), "bad_request"),
        (400, error("insufficient_quota"), "bad_request"),
        (500, error(None, "server_error"), "overloaded"),
        (503, None, "overloaded"),
        (418, None, "vendor_error"),
    ],
)
def test_errors_are_classified(status: int, body: object, kind: str) -> None:
    assert VENDOR.classify(status, httpx.Headers(), body) == Failure(kind)  # type: ignore[arg-type]


async def test_insufficient_quota_takes_one_request_and_says_quota() -> None:
    provider, recorder = hosted(
        VENDOR, answer(error("insufficient_quota", "insufficient_quota"), 429), answer(response())
    )

    with pytest.raises(ProviderUnavailableError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == (
        "Your OpenAI account is out of credit or quota. Check billing in the OpenAI Platform, "
        "then try again."
    )
    assert len(recorder.requests) == 1


async def test_a_plain_rate_limit_is_retried() -> None:
    provider, recorder = hosted(
        VENDOR, answer(error("rate_limit_exceeded", "requests"), 429), answer(response())
    )

    await provider.complete_structured(REQUEST)

    assert len(recorder.requests) == 2


# --- the model name ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", [DEFAULT_MODEL, "gpt-4.1-mini", "o3", "ft:gpt-4o-mini:org:custom:abc123", "GPT_X"]
)
def test_good_model_names_are_accepted(name: str) -> None:
    assert validate_model(VENDOR, name) == name


@pytest.mark.parametrize("name", ["", "a/b", "m?x", "m#x", "m%2f", "..", "m x", ":m", "a" * 129])
def test_bad_model_names_are_refused(name: str) -> None:
    with pytest.raises(HostedSettingsError) as raised:
        validate_model(VENDOR, name)

    assert "--openai-model" in str(raised.value)
