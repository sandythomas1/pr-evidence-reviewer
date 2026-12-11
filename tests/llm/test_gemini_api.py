"""The Gemini API adapter, `generateContent` with an API key (api-key-adapters task 7).

Threats: T1 terminal states, T2 exact body, T7 model in the URL path, key-store T11 (header, never a
query), T8 free-tier note, T10 system slot, L1 key binding, L3 configured model, L4 usage,
L8 `responseJsonSchema`.
"""

import json
from typing import Any

import httpx
import pytest

from pr_evidence_reviewer.domain.verdicts import AssessmentOutput
from pr_evidence_reviewer.errors import ProviderInvalidOutputError, ProviderUnavailableError
from pr_evidence_reviewer.keys.store import KeyProvider
from pr_evidence_reviewer.llm.base import StructuredRequest, Usage
from pr_evidence_reviewer.llm.gemini_api import (
    BODY_KEYS,
    DEFAULT_MODEL,
    GENERATION_CONFIG_KEYS,
    VENDOR,
)
from pr_evidence_reviewer.llm.hosted import (
    FREE_TIER_NOTE,
    KEY_REJECTED,
    MAX_OUTPUT_TOKENS,
    READY,
    REFUSED,
    TRUNCATED,
    UNREADABLE,
    Failure,
    HostedApiProvider,
    HostedSettingsError,
    Text,
    validate_model,
)
from pr_evidence_reviewer.llm.schema import strict_json_schema
from tests.llm.hosted_fakes import (
    GOOD,
    KEY,
    REQUEST,
    SPOOF,
    SYSTEM,
    Answer,
    FakeKeys,
    FakeTime,
    Recorder,
    answer,
    hosted,
)

pytestmark = pytest.mark.anyio

TEXT = json.dumps(GOOD)
GOOGLE = "type.googleapis.com/google.rpc."


def part(text: object = TEXT, **extra: object) -> dict[str, Any]:
    return {"text": text, **extra}


def candidate(*parts: dict[str, Any], finish: object = "STOP") -> dict[str, Any]:
    return {
        "content": {"role": "model", "parts": list(parts) if parts else [part()]},
        "finishReason": finish,
        "index": 0,
    }


def reply(*candidates: dict[str, Any], **extra: object) -> dict[str, Any]:
    return {
        "candidates": list(candidates) if candidates else [candidate()],
        "usageMetadata": {
            "promptTokenCount": 300,
            "candidatesTokenCount": 50,
            "thoughtsTokenCount": 20,
            "totalTokenCount": 370,
        },
        "modelVersion": "gemini-something-else",
        **extra,
    }


def error(status: int, *details: dict[str, Any], name: str = "INVALID_ARGUMENT") -> dict[str, Any]:
    return {
        "error": {"code": status, "message": "An error.", "status": name, "details": list(details)}
    }


def error_info(reason: str) -> dict[str, Any]:
    return {"@type": GOOGLE + "ErrorInfo", "reason": reason, "domain": "googleapis.com"}


def quota_failure(*quota_ids: str) -> dict[str, Any]:
    return {
        "@type": GOOGLE + "QuotaFailure",
        "violations": [{"quotaMetric": "m", "quotaId": quota_id} for quota_id in quota_ids],
    }


def retry_info(delay: str) -> dict[str, Any]:
    return {"@type": GOOGLE + "RetryInfo", "retryDelay": delay}


# --- the request (T2, T7, T10, T11, L8) --------------------------------------------------------


async def test_the_body_and_generation_config_have_exactly_the_allowlisted_keys() -> None:
    provider, recorder = hosted(VENDOR, answer(reply()))

    await provider.complete_structured(REQUEST)

    [body] = recorder.bodies
    assert set(body) == BODY_KEYS == {"systemInstruction", "contents", "generationConfig"}
    config = body["generationConfig"]
    assert isinstance(config, dict)
    assert set(config) == GENERATION_CONFIG_KEYS
    assert {"responseMimeType", "responseJsonSchema", "maxOutputTokens"} == GENERATION_CONFIG_KEYS
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"] == strict_json_schema(Answer.model_json_schema())
    assert "responseSchema" not in config
    assert config["maxOutputTokens"] == MAX_OUTPUT_TOKENS
    assert body["systemInstruction"] == {"parts": [{"text": SYSTEM}]}
    assert body["contents"] == [{"role": "user", "parts": [{"text": REQUEST.user_content}]}]


async def test_the_url_is_the_models_generate_content_path_with_no_query_and_no_key() -> None:
    provider, recorder = hosted(VENDOR, answer(reply()))

    await provider.complete_structured(REQUEST)

    [request] = recorder.requests
    assert str(request.url) == (
        f"https://generativelanguage.googleapis.com/v1beta/models/{DEFAULT_MODEL}:generateContent"
    )
    assert request.url.query == b""
    assert KEY not in str(request.url)
    assert KEY.encode() not in request.content
    assert request.headers["x-goog-api-key"] == KEY
    assert "authorization" not in request.headers
    assert "x-api-key" not in request.headers
    assert VENDOR.auth_headers(KEY) == {"x-goog-api-key": KEY}


async def test_a_configured_model_is_the_one_in_the_path() -> None:
    provider, recorder = hosted(VENDOR, answer(reply()), model="gemini-2.5-pro")

    await provider.complete_structured(REQUEST)

    [request] = recorder.requests
    assert request.url.path == "/v1beta/models/gemini-2.5-pro:generateContent"


def test_the_vendor_is_bound_to_googles_origin_and_key() -> None:
    assert VENDOR.origin == httpx.URL("https://generativelanguage.googleapis.com")
    assert VENDOR.key is KeyProvider.GEMINI
    assert VENDOR.provider_id == "gemini_api"
    assert VENDOR.name == "Gemini API"


def test_the_assessment_schema_is_sent_unchanged_as_a_json_schema() -> None:
    request = StructuredRequest(system_prompt="s", user_content="u", output_type=AssessmentOutput)

    _, body = VENDOR.build(request, DEFAULT_MODEL)

    assert body["generationConfig"]["responseJsonSchema"] == strict_json_schema(
        AssessmentOutput.model_json_schema()
    )


async def test_pr_text_that_spoofs_a_system_turn_stays_one_user_part() -> None:
    request = StructuredRequest(system_prompt=SYSTEM, user_content=SPOOF, output_type=Answer)
    provider, recorder = hosted(VENDOR, answer(reply()))

    await provider.complete_structured(request)

    [sent] = recorder.requests
    body = json.loads(sent.content)
    assert body["systemInstruction"] == {"parts": [{"text": SYSTEM}]}
    [turn] = body["contents"]
    assert turn == {"role": "user", "parts": [{"text": SPOOF}]}
    assert turn["parts"][0]["text"].encode() == SPOOF.encode()


def test_nothing_in_the_body_asks_for_tools() -> None:
    _, body = VENDOR.build(REQUEST, DEFAULT_MODEL)

    assert not {"tools", "toolConfig", "safetySettings", "cachedContent"} & set(body)
    assert "candidateCount" not in body["generationConfig"]
    assert "temperature" not in body["generationConfig"]


# --- status (T8) -------------------------------------------------------------------------------


def test_the_ready_status_carries_the_free_tier_note() -> None:
    provider, _ = hosted(VENDOR, answer(reply()))

    status = provider.status()

    assert status.available is True
    assert status.detail == (
        f"Uses {DEFAULT_MODEL} with your saved Gemini API key ending \u2026{KEY[-4:]}. Reviews "
        "send the pull request's code to Google. On Google's free tier, Google may use it to "
        "improve its products."
    )
    assert status.detail.endswith(FREE_TIER_NOTE)
    assert (
        READY.format(model=DEFAULT_MODEL, vendor="Gemini", company="Google", last4=KEY[-4:])
        in status.detail
    )


# --- the reply (T1, L3, L4) --------------------------------------------------------------------


async def test_a_finished_reply_is_used_with_usage_and_the_configured_model() -> None:
    provider, _ = hosted(VENDOR, answer(reply()))

    result = await provider.complete_structured(REQUEST)

    assert result.output == Answer.model_validate(GOOD)
    assert result.provider == "gemini_api"
    assert result.model == DEFAULT_MODEL
    assert result.usage == Usage(input_tokens=300, output_tokens=70)


def test_text_parts_are_joined_and_thought_parts_skipped() -> None:
    parsed = VENDOR.parse(
        reply(
            candidate(
                part("thinking about it", thought=True),
                part('{"claims": '),
                part('["adds retries"]}', thoughtSignature="c2ln"),
            )
        )
    )

    assert isinstance(parsed, Text)
    assert parsed.text == TEXT


@pytest.mark.parametrize(
    ("envelope", "kind"),
    [
        pytest.param(
            {"promptFeedback": {"blockReason": "SAFETY"}}, "refused", id="blockReason-alone"
        ),
        pytest.param(
            reply(promptFeedback={"blockReason": "OTHER"}), "refused", id="blockReason-with-text"
        ),
        pytest.param(reply(candidate(finish="SAFETY")), "refused", id="SAFETY"),
        pytest.param(reply(candidate(finish="RECITATION")), "refused", id="RECITATION"),
        pytest.param(
            reply(candidate(finish="PROHIBITED_CONTENT")), "refused", id="PROHIBITED_CONTENT"
        ),
        pytest.param(reply(candidate(finish="BLOCKLIST")), "refused", id="BLOCKLIST"),
        pytest.param(reply(candidate(finish="SPII")), "refused", id="SPII"),
        pytest.param(reply(candidate(finish="MAX_TOKENS")), "truncated", id="MAX_TOKENS"),
        pytest.param(reply(candidate(finish="OTHER")), "unreadable", id="OTHER"),
        pytest.param(
            reply(candidate(finish="MALFORMED_FUNCTION_CALL")), "unreadable", id="malformed-call"
        ),
        pytest.param(reply(candidate(finish=None)), "unreadable", id="no-finish-reason"),
        pytest.param(reply(candidate(), candidate()), "unreadable", id="two-candidates"),
        pytest.param({**reply(), "candidates": []}, "unreadable", id="no-candidates"),
        pytest.param({**reply(), "candidates": "x"}, "unreadable", id="candidates-not-a-list"),
        pytest.param(
            reply(candidate(part(TEXT, thought=True))), "unreadable", id="json-only-in-a-thought"
        ),
        pytest.param(
            reply(candidate(part(), {"functionCall": {"name": "fetch", "args": {}}})),
            "unreadable",
            id="function-call-part",
        ),
        pytest.param(
            reply(candidate(part(), {"inlineData": {"mimeType": "text/plain", "data": "eA=="}})),
            "unreadable",
            id="inline-data-part",
        ),
        pytest.param(
            reply(candidate({"executableCode": {"code": "print(1)"}})),
            "unreadable",
            id="code-part",
        ),
        pytest.param(reply(candidate(part(5))), "unreadable", id="text-not-a-string"),
        pytest.param(reply(candidate(part(thought="yes"))), "unreadable", id="odd-thought-flag"),
        pytest.param(reply(candidate("x")), "unreadable", id="part-not-an-object"),  # type: ignore[arg-type]
        pytest.param(
            reply({"finishReason": "STOP", "content": {"parts": "x"}}),
            "unreadable",
            id="parts-not-a-list",
        ),
        pytest.param(reply({"finishReason": "STOP"}), "unreadable", id="no-content"),
        pytest.param(["x"], "unreadable", id="not-an-object"),
    ],
)
def test_anything_but_one_finished_text_candidate_fails(envelope: object, kind: str) -> None:
    assert VENDOR.parse(envelope) == Failure(kind)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("envelope", "template"),
    [
        (reply(candidate(finish="SAFETY")), REFUSED),
        (reply(candidate(finish="MAX_TOKENS")), TRUNCATED),
        (reply(candidate(finish="RECITATION")), REFUSED),
        (reply(promptFeedback={"blockReason": "SAFETY"}), REFUSED),
        (reply(candidate(), candidate()), UNREADABLE),
        (reply(candidate(part(TEXT, thought=True))), UNREADABLE),
    ],
)
async def test_schema_valid_json_in_an_unfinished_reply_is_never_returned(
    envelope: object, template: str
) -> None:
    provider, recorder = hosted(VENDOR, answer(envelope))

    with pytest.raises(ProviderInvalidOutputError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == template.format(vendor="Gemini")
    assert len(recorder.requests) == 1


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (
            {"promptTokenCount": 1, "candidatesTokenCount": 2, "thoughtsTokenCount": 3},
            Usage(input_tokens=1, output_tokens=5),
        ),
        (
            {"promptTokenCount": 1, "candidatesTokenCount": 2},
            Usage(input_tokens=1, output_tokens=2),
        ),
        ({"promptTokenCount": 1}, Usage(input_tokens=1)),
        ({"candidatesTokenCount": 2, "thoughtsTokenCount": -1}, Usage()),
        ({"candidatesTokenCount": 2, "thoughtsTokenCount": True}, Usage()),
        ({"candidatesTokenCount": 10**9, "thoughtsTokenCount": 1}, Usage()),
        ({"promptTokenCount": "1"}, Usage()),
        ("lots", Usage()),
    ],
)
def test_usage_is_kept_only_when_plausible(usage: object, expected: Usage) -> None:
    parsed = VENDOR.parse(reply(usageMetadata=usage))

    assert isinstance(parsed, Text)
    assert parsed.usage == expected


# --- errors ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, error(401, name="UNAUTHENTICATED"), "key_rejected"),
        (400, error(400, error_info("API_KEY_INVALID")), "key_rejected"),
        (400, error(400, error_info("SOMETHING_ELSE")), "bad_request"),
        (400, error(400, {"@type": GOOGLE + "Help", "reason": "API_KEY_INVALID"}), "bad_request"),
        (400, error(400), "bad_request"),
        (403, error(403, name="PERMISSION_DENIED"), "no_access"),
        (404, error(404, name="NOT_FOUND"), "model_unknown"),
        (
            429,
            error(429, quota_failure("GenerateRequestsPerDayPerProjectPerModel-FreeTier")),
            "quota",
        ),
        (
            429,
            error(
                429,
                quota_failure("GenerateRequestsPerMinutePerProjectPerModel-FreeTier"),
                retry_info("37s"),
            ),
            "rate_limited",
        ),
        (429, error(429, retry_info("37s"), name="RESOURCE_EXHAUSTED"), "rate_limited"),
        (429, None, "rate_limited"),
        (413, None, "too_large"),
        (500, error(500, name="INTERNAL"), "overloaded"),
        (503, error(503, name="UNAVAILABLE"), "overloaded"),
        (418, None, "vendor_error"),
    ],
)
def test_errors_are_classified(status: int, body: object, kind: str) -> None:
    assert VENDOR.classify(status, httpx.Headers(), body) == Failure(kind)  # type: ignore[arg-type]


async def test_an_invalid_key_reported_as_400_is_a_rejected_key() -> None:
    provider, recorder = hosted(VENDOR, answer(error(400, error_info("API_KEY_INVALID")), 400))

    with pytest.raises(ProviderUnavailableError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == (
        "Gemini didn't accept the saved API key. Save a new key from Google AI Studio, or restart "
        "the reviewer if you've fixed this one."
    )
    assert raised.value.message == KEY_REJECTED.format(vendor="Gemini", console="Google AI Studio")
    assert provider.status().available is False
    assert len(recorder.requests) == 1


async def test_a_daily_quota_takes_one_request_and_says_quota() -> None:
    body = error(429, quota_failure("GenerateRequestsPerDayPerProjectPerModel-FreeTier"))
    provider, recorder = hosted(VENDOR, answer(body, 429), answer(reply()))

    with pytest.raises(ProviderUnavailableError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == (
        "Your Google account is out of credit or quota. Check billing in Google AI Studio, then "
        "try again."
    )
    assert len(recorder.requests) == 1


async def test_a_rate_limit_waits_the_retry_delay_google_gives() -> None:
    body = error(
        429,
        quota_failure("GenerateRequestsPerMinutePerProjectPerModel-FreeTier"),
        retry_info("12.5s"),
    )
    recorder = Recorder(answer(body, 429), answer(reply()))
    time = FakeTime()
    provider = HostedApiProvider(
        VENDOR,
        FakeKeys({KeyProvider.GEMINI: KEY}),
        DEFAULT_MODEL,
        transport=httpx.MockTransport(recorder),
        clock=time.clock,
        sleep=time.sleep,
    )

    await provider.complete_structured(REQUEST)

    assert len(recorder.requests) == 2
    assert time.sleeps == [13.0]


# --- the model name (T7) -----------------------------------------------------------------------


@pytest.mark.parametrize("name", [DEFAULT_MODEL, "gemini-2.5-pro", "gemini-2.0-flash-001"])
def test_good_model_names_are_accepted(name: str) -> None:
    assert validate_model(VENDOR, name) == name


@pytest.mark.parametrize(
    "name",
    ["", "a/b", "m?x", "m#x", "m%2f", "..", ".m", "m x", "m:gen", "m:generateContent", "Gemini"],
)
def test_names_that_could_change_the_url_are_refused(name: str) -> None:
    with pytest.raises(HostedSettingsError) as raised:
        validate_model(VENDOR, name)

    assert str(raised.value) == (
        "The value given to --gemini-model isn't a valid Gemini model name. Use one such as "
        f"{DEFAULT_MODEL}, with only lowercase letters, digits, '.' or '-'."
    )
