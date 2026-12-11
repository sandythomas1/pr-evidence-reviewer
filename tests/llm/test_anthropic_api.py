"""The Anthropic Messages API adapter (api-key-adapters task 5).

Threats: T1 terminal states, T2/T7 exact body, headers and URL, T10 system slot, L1 key binding,
L3 configured model, L4 usage, L8 schema keywords.
"""

import json
from typing import Any

import httpx
import pytest

from pr_evidence_reviewer.domain.claims import ExtractionOutput
from pr_evidence_reviewer.domain.verdicts import AssessmentOutput
from pr_evidence_reviewer.errors import (
    ProviderFailedError,
    ProviderInvalidOutputError,
    ProviderUnavailableError,
)
from pr_evidence_reviewer.keys.store import KeyProvider
from pr_evidence_reviewer.llm import anthropic_api
from pr_evidence_reviewer.llm.anthropic_api import (
    API_VERSION,
    BODY_KEYS,
    DEFAULT_MODEL,
    UNSUPPORTED_SCHEMA_KEYWORDS,
    VENDOR,
)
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
from pr_evidence_reviewer.llm.schema import strict_json_schema
from tests.llm.hosted_fakes import (
    CANARY_KEY,
    GOOD,
    KEY,
    REQUEST,
    SPOOF,
    SYSTEM,
    Answer,
    answer,
    hosted,
    schema_keywords,
)

pytestmark = pytest.mark.anyio

TEXT = json.dumps(GOOD)


def message(
    *blocks: dict[str, Any], stop_reason: object = "end_turn", **extra: object
) -> dict[str, Any]:
    return {
        "id": "msg_01",
        "type": "message",
        "role": "assistant",
        "model": "claude-something-else",
        "content": list(blocks) if blocks else [text_block()],
        "stop_reason": stop_reason,
        "usage": {"input_tokens": 120, "output_tokens": 30},
        **extra,
    }


def text_block(text: str = TEXT) -> dict[str, Any]:
    return {"type": "text", "text": text}


def error(kind: str, text: str = "An error.") -> dict[str, Any]:
    return {"type": "error", "error": {"type": kind, "message": text}}


# --- the request (T2, T7, T10, L8) -------------------------------------------------------------


async def test_the_body_has_exactly_the_allowlisted_keys() -> None:
    provider, recorder = hosted(VENDOR, answer(message()))

    await provider.complete_structured(REQUEST)

    [body] = recorder.bodies
    assert set(body) == BODY_KEYS == {"model", "max_tokens", "system", "messages", "output_config"}
    assert body["model"] == DEFAULT_MODEL
    assert body["max_tokens"] == MAX_OUTPUT_TOKENS
    assert body["system"] == SYSTEM
    assert body["messages"] == [{"role": "user", "content": REQUEST.user_content}]
    assert body["output_config"] == {
        "format": {"type": "json_schema", "schema": strict_json_schema(Answer.model_json_schema())}
    }


async def test_the_request_goes_to_the_messages_url_with_only_the_vendor_headers() -> None:
    provider, recorder = hosted(VENDOR, answer(message()))

    await provider.complete_structured(REQUEST)

    [request] = recorder.requests
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.url.query == b""
    assert request.headers["x-api-key"] == KEY
    assert request.headers["anthropic-version"] == API_VERSION == "2023-06-01"
    assert "authorization" not in request.headers
    assert "x-goog-api-key" not in request.headers
    assert KEY not in str(request.url)
    assert KEY.encode() not in request.content
    assert VENDOR.auth_headers(KEY) == {"x-api-key": KEY, "anthropic-version": API_VERSION}


def test_the_origin_is_anthropics_over_https() -> None:
    assert VENDOR.origin == httpx.URL("https://api.anthropic.com")
    assert VENDOR.key is KeyProvider.ANTHROPIC
    assert VENDOR.provider_id == "anthropic_api"
    assert VENDOR.name == "Anthropic API"


@pytest.mark.parametrize("output_type", [AssessmentOutput, ExtractionOutput])
async def test_the_schema_drops_the_constraints_anthropic_doesnt_support(
    output_type: type[Any],
) -> None:
    request = StructuredRequest(system_prompt="s", user_content="u", output_type=output_type)

    _, body = VENDOR.build(request, DEFAULT_MODEL)

    schema = body["output_config"]["format"]["schema"]
    keywords = schema_keywords(schema)
    assert not keywords & UNSUPPORTED_SCHEMA_KEYWORDS
    assert "additionalProperties" in keywords
    assert {"minimum", "maximum"} <= schema_keywords(
        strict_json_schema(AssessmentOutput.model_json_schema())
    )


def test_the_unsupported_set_is_the_documented_one() -> None:
    assert {
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
    } == UNSUPPORTED_SCHEMA_KEYWORDS


async def test_pr_text_that_spoofs_a_system_turn_stays_one_user_message() -> None:
    request = StructuredRequest(system_prompt=SYSTEM, user_content=SPOOF, output_type=Answer)
    provider, recorder = hosted(VENDOR, answer(message()))

    await provider.complete_structured(request)

    [sent] = recorder.requests
    body = json.loads(sent.content)
    assert body["system"] == SYSTEM
    [turn] = body["messages"]
    assert turn == {"role": "user", "content": SPOOF}
    assert turn["content"].encode() == SPOOF.encode()
    assert sent.content.count(b'"system"') == 1


def test_nothing_in_the_body_asks_for_tools() -> None:
    _, body = VENDOR.build(REQUEST, DEFAULT_MODEL)

    assert not {"tools", "tool_choice", "mcp_servers", "temperature", "stream"} & set(body)


# --- the reply (T1, L3, L4) --------------------------------------------------------------------


async def test_a_finished_text_reply_is_used_with_usage_and_the_configured_model() -> None:
    provider, _ = hosted(VENDOR, answer(message()))

    result = await provider.complete_structured(REQUEST)

    assert result.output == Answer.model_validate(GOOD)
    assert result.provider == "anthropic_api"
    assert result.model == DEFAULT_MODEL
    assert result.usage == Usage(input_tokens=120, output_tokens=30)


@pytest.mark.parametrize(
    ("envelope", "kind"),
    [
        pytest.param(message(stop_reason="max_tokens"), "truncated", id="max_tokens"),
        pytest.param(message(stop_reason="refusal"), "refused", id="refusal"),
        pytest.param(message(stop_reason="tool_use"), "unreadable", id="tool_use-stop"),
        pytest.param(message(stop_reason="pause_turn"), "unreadable", id="pause_turn"),
        pytest.param(message(stop_reason="stop_sequence"), "unreadable", id="stop_sequence"),
        pytest.param(message(stop_reason=None), "unreadable", id="no-stop-reason"),
        pytest.param(
            message(text_block(), {"type": "tool_use", "id": "t", "name": "x", "input": {}}),
            "unreadable",
            id="tool_use-block",
        ),
        pytest.param(message(text_block(), text_block()), "unreadable", id="two-blocks"),
        pytest.param(
            message({"type": "thinking", "thinking": "hm", "signature": "s"}, text_block()),
            "unreadable",
            id="thinking-block",
        ),
        pytest.param(
            message({"type": "redacted_thinking", "data": "x"}, text_block()),
            "unreadable",
            id="redacted-thinking",
        ),
        pytest.param(message({"type": "text", "text": 5}), "unreadable", id="text-not-a-string"),
        pytest.param({**message(), "content": []}, "unreadable", id="no-blocks"),
        pytest.param({**message(), "content": "x"}, "unreadable", id="content-not-a-list"),
        pytest.param(message("x"), "unreadable", id="block-not-an-object"),  # type: ignore[arg-type]
        pytest.param([message()], "unreadable", id="not-an-object"),
    ],
)
def test_anything_but_one_finished_text_block_fails(envelope: object, kind: str) -> None:
    assert VENDOR.parse(envelope) == Failure(kind)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("stop_reason", "template"),
    [("max_tokens", TRUNCATED), ("refusal", REFUSED), ("tool_use", UNREADABLE)],
)
async def test_schema_valid_json_under_a_bad_stop_reason_is_never_returned(
    stop_reason: str, template: str
) -> None:
    provider, recorder = hosted(VENDOR, answer(message(stop_reason=stop_reason)))

    with pytest.raises(ProviderInvalidOutputError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == template.format(vendor="Anthropic")
    assert len(recorder.requests) == 1


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"input_tokens": 1, "output_tokens": 2}, Usage(input_tokens=1, output_tokens=2)),
        ({"input_tokens": -1, "output_tokens": True}, Usage()),
        ({"input_tokens": 10**10, "output_tokens": "3"}, Usage()),
        ("lots", Usage()),
        (None, Usage()),
    ],
)
def test_usage_is_kept_only_when_plausible(usage: object, expected: Usage) -> None:
    parsed = VENDOR.parse(message(usage=usage))

    assert isinstance(parsed, Text)
    assert parsed.usage == expected


# --- errors ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, error("authentication_error"), "key_rejected"),
        (402, error("billing_error"), "quota"),
        (402, None, "quota"),
        (400, error("billing_error"), "quota"),
        (
            400,
            error("invalid_request_error", "Your credit balance is too low to access the API."),
            "quota",
        ),
        (400, error("invalid_request_error", "Your Credit Balance is too low."), "quota"),
        (400, error("invalid_request_error", "max_tokens: too large"), "bad_request"),
        (403, error("permission_error"), "no_access"),
        (404, error("not_found_error"), "model_unknown"),
        (413, error("request_too_large"), "too_large"),
        (429, error("rate_limit_error"), "rate_limited"),
        (422, None, "bad_request"),
        (500, error("api_error"), "overloaded"),
        (529, error("overloaded_error"), "overloaded"),
        (418, None, "vendor_error"),
        (307, None, "vendor_error"),
    ],
)
def test_errors_are_classified(status: int, body: object, kind: str) -> None:
    assert VENDOR.classify(status, httpx.Headers(), body) == Failure(kind)  # type: ignore[arg-type]


async def test_a_low_credit_reply_says_quota_and_never_echoes_the_vendor_text() -> None:
    text = f"Your credit balance is too low. Key {CANARY_KEY}."
    provider, recorder = hosted(VENDOR, answer(error("invalid_request_error", text), 400))

    with pytest.raises(ProviderUnavailableError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == (
        "Your Anthropic account is out of credit or quota. Check billing in the Anthropic "
        "Console, then try again."
    )
    assert CANARY_KEY not in str(raised.value)
    assert len(recorder.requests) == 1


async def test_overloaded_is_retried() -> None:
    provider, recorder = hosted(VENDOR, answer(error("overloaded_error"), 529), answer(message()))

    await provider.complete_structured(REQUEST)

    assert len(recorder.requests) == 2


async def test_a_bad_request_is_not_retried() -> None:
    provider, recorder = hosted(VENDOR, answer(error("invalid_request_error"), 400))

    with pytest.raises(ProviderFailedError):
        await provider.complete_structured(REQUEST)

    assert len(recorder.requests) == 1


# --- the model name ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", [DEFAULT_MODEL, "claude-opus-4-1", "claude-3.5-sonnet", "a"])
def test_good_model_names_are_accepted(name: str) -> None:
    assert validate_model(VENDOR, name) == name


@pytest.mark.parametrize(
    "name", ["", "Claude", "claude/x", "claude?x", "claude#x", "m%2f", "..", "-m", "m x", "m:x"]
)
def test_bad_model_names_are_refused(name: str) -> None:
    with pytest.raises(HostedSettingsError) as raised:
        validate_model(VENDOR, name)

    assert str(raised.value) == (
        "The value given to --anthropic-model isn't a valid Anthropic model name. Use one such "
        "as claude-sonnet-5-5, with only lowercase letters, digits, '.' or '-'."
    )


def test_the_default_model_is_the_known_good_one() -> None:
    assert DEFAULT_MODEL == "claude-sonnet-5-5"
    assert anthropic_api.VENDOR.default_model == DEFAULT_MODEL
