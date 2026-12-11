"""The shared hosted API provider, driven through a fake vendor (api-key-adapters task 4).

Threats: T2/T7 pre-send checks, T3/L5 failure boundary, T4 last four, T5 retries, T6 local status,
L2 key read off the loop, L3 configured model, L11 store errors in a review.
"""

import asyncio
import dataclasses
import json
import logging
import re
import threading
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from pr_evidence_reviewer.errors import (
    KeyStoreCorruptError,
    KeyStoreUnsafeError,
    ProviderFailedError,
    ProviderInvalidOutputError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ReviewerError,
)
from pr_evidence_reviewer.keys.store import KeyProvider
from pr_evidence_reviewer.llm import hosted
from pr_evidence_reviewer.llm.base import StructuredRequest, Usage, validate_output
from pr_evidence_reviewer.llm.hosted import (
    BAD_MODEL,
    BAD_REQUEST,
    CONNECTION_BROKE,
    KEY_REJECTED,
    MAX_REPLY_BYTES,
    MODEL_UNKNOWN,
    NO_ACCESS,
    NO_KEY,
    OFF_SCHEMA,
    QUOTA,
    RATE_LIMITED,
    READY,
    REFUSED,
    TIMEOUT,
    TOO_LARGE,
    TRUNCATED,
    UNREACHABLE,
    UNREADABLE,
    VENDOR_ERROR,
    Failure,
    HostedApiProvider,
    HostedSettingsError,
    Text,
    Vendor,
    error_string,
    status_failure,
    validate_model,
)
from pr_evidence_reviewer.llm.http_transport import token_count
from tests.llm.hosted_fakes import (
    CANARY_KEY,
    CANARY_TEXT,
    GOOD,
    KEY,
    OTHER_KEY,
    REQUEST,
    Answer,
    FakeKeys,
    FakeTime,
    Handler,
    Recorder,
    answer,
    echo,
    fail_with,
    raw,
    streamed,
)

pytestmark = pytest.mark.anyio

MODEL = "fake-model-1"
ORIGIN = httpx.URL("https://api.vendor.test")
PATH = "/v1/reply"


def build(request: StructuredRequest[Any], model: str) -> tuple[str, dict[str, Any]]:
    return PATH, {"model": model, "system": request.system_prompt, "user": request.user_content}


def parse(envelope: object) -> Text | Failure:
    if not isinstance(envelope, dict):
        return Failure("unreadable")
    if envelope.get("refused"):
        return Failure("refused")
    if envelope.get("cut"):
        return Failure("truncated")
    text = envelope.get("text")
    if not isinstance(text, str):
        return Failure("unreadable")
    usage = Usage(input_tokens=token_count(envelope.get("in")), output_tokens=None)
    return Text(text=text, usage=usage)


def classify(status: int, headers: httpx.Headers, body: object | None) -> Failure:
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    simple: dict[int, hosted.FailureKind] = {
        401: "key_rejected",
        403: "no_access",
        404: "model_unknown",
        413: "too_large",
        400: "bad_request",
    }
    if status == 429:
        return Failure("quota" if code == "quota" else "rate_limited")
    if status in simple:
        return Failure(simple[status])
    if status in {500, 502, 503, 504, 529}:
        return Failure("overloaded")
    return Failure("vendor_error")


VENDOR = Vendor(
    provider_id="fake_api",
    name="Fake API",
    vendor="Fakeco",
    company="Fakeco Inc",
    console="the Fakeco Console",
    key=KeyProvider.OPENAI,
    origin=ORIGIN,
    path_prefix="/v1/",
    model_flag="--fake-model",
    model_pattern=re.compile(r"[a-z0-9][a-z0-9.-]{0,40}"),
    default_model="fake-model-1",
    model_rule="lowercase letters, digits, '.' or '-'",
    body_keys=frozenset({"model", "system", "user"}),
    build=build,
    auth_headers=lambda key: {"x-api-key": key},
    parse=parse,
    classify=classify,
)


def reply(text: str = '{"claims": ["adds retries"]}', **extra: object) -> Handler:
    return answer({"text": text, **extra})


def make(
    *handlers: Handler,
    keys: FakeKeys | None = None,
    vendor: Vendor = VENDOR,
    timeout: float = 300.0,
    time: FakeTime | None = None,
    rng: float = 0.5,
) -> tuple[HostedApiProvider, Recorder, FakeTime]:
    recorder = Recorder(*handlers)
    clock = time or FakeTime()
    provider = HostedApiProvider(
        vendor,
        keys or FakeKeys({KeyProvider.OPENAI: KEY}),
        MODEL,
        transport=httpx.MockTransport(recorder),
        timeout=timeout,
        clock=clock.clock,
        sleep=clock.sleep,
        rng=lambda: rng,
    )
    return provider, recorder, clock


def copy(template: str, **values: object) -> str:
    return template.format(
        vendor="Fakeco",
        company="Fakeco Inc",
        console="the Fakeco Console",
        model=MODEL,
        flag="--fake-model",
        **values,
    )


# --- status (T6, T4) ---------------------------------------------------------------------------


def no_client(*_: object, **__: object) -> httpx.AsyncClient:
    raise AssertionError("status() must not build an HTTP client")


def test_status_never_builds_a_client_or_sends_anything(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hosted, "hardened_client", no_client)
    provider, recorder, _ = make(fail_with(httpx.ConnectError))

    status = provider.status()

    assert status.available is True
    assert recorder.requests == []


def test_status_without_a_key_says_how_to_add_one() -> None:
    provider, _, _ = make(reply(), keys=FakeKeys())

    status = provider.status()

    assert status.id == "fake_api"
    assert status.name == "Fake API"
    assert status.available is False
    assert status.detail == copy(NO_KEY)
    assert "README" in status.detail


@pytest.mark.parametrize(
    "error",
    [
        KeyStoreUnsafeError("The key file can be opened by other accounts. Delete it."),
        KeyStoreCorruptError("The key file is damaged. Delete it."),
    ],
)
def test_status_with_an_unusable_key_file_is_unavailable_with_its_message(
    error: ReviewerError,
) -> None:
    keys = FakeKeys()
    keys.error = error
    provider, _, _ = make(reply(), keys=keys)

    status = provider.status()

    assert status.available is False
    assert status.detail == error.message


def test_status_with_a_key_shows_its_last_four_and_nothing_more_of_it() -> None:
    provider, _, _ = make(reply())

    status = provider.status()

    assert status.available is True
    assert status.detail == copy(READY, last4="WXYZ")
    assert "…WXYZ" in status.detail
    assert KEY[:-4] not in status.detail
    assert KEY[-5:] not in status.detail


def test_status_appends_the_vendors_note() -> None:
    vendor = dataclasses.replace(VENDOR, status_note=" Free tier note.")
    provider, _, _ = make(reply(), vendor=vendor)

    assert provider.status().detail == copy(READY, last4="WXYZ") + " Free tier note."


def test_status_reads_the_vendors_own_key() -> None:
    keys = FakeKeys({KeyProvider.OPENAI: KEY, KeyProvider.ANTHROPIC: OTHER_KEY})
    provider, _, _ = make(reply(), keys=keys)

    provider.status()

    assert keys.reads == [KeyProvider.OPENAI]


async def test_a_rejected_key_makes_status_unavailable_until_the_key_changes() -> None:
    keys = FakeKeys({KeyProvider.OPENAI: KEY})
    provider, _, _ = make(answer({}, status=401), keys=keys)
    with pytest.raises(ProviderUnavailableError):
        await provider.complete_structured(REQUEST)

    rejected = provider.status()
    keys.keys[KeyProvider.OPENAI] = OTHER_KEY
    replaced = provider.status()

    assert rejected.available is False
    assert rejected.detail == copy(KEY_REJECTED)
    assert replaced.available is True
    assert replaced.detail == copy(READY, last4="LMNO")


async def test_a_later_success_clears_the_rejected_key() -> None:
    provider, _, _ = make(answer({}, status=401), reply())
    with pytest.raises(ProviderUnavailableError):
        await provider.complete_structured(REQUEST)
    assert provider.status().available is False

    await provider.complete_structured(REQUEST)

    assert provider.status().available is True


async def test_the_provider_never_keeps_the_rejected_key_itself() -> None:
    provider, _, _ = make(answer({}, status=401))
    with pytest.raises(ProviderUnavailableError):
        await provider.complete_structured(REQUEST)

    held = repr(vars(provider))

    assert KEY not in held
    assert KEY.encode() not in b"".join(
        value for value in vars(provider).values() if isinstance(value, bytes)
    )


async def test_quota_is_not_remembered() -> None:
    provider, _, _ = make(answer({"error": {"code": "quota"}}, status=429))
    with pytest.raises(ProviderUnavailableError):
        await provider.complete_structured(REQUEST)

    assert provider.status().available is True


# --- the key, per call (L2, L11, L1) -----------------------------------------------------------


async def test_the_key_is_read_off_the_event_loop_on_every_call() -> None:
    keys = FakeKeys({KeyProvider.OPENAI: KEY})
    provider, recorder, _ = make(reply(), keys=keys)

    await provider.complete_structured(REQUEST)
    keys.keys[KeyProvider.OPENAI] = OTHER_KEY
    await provider.complete_structured(REQUEST)

    assert [request.headers["x-api-key"] for request in recorder.requests] == [KEY, OTHER_KEY]
    assert keys.reads == [KeyProvider.OPENAI, KeyProvider.OPENAI]
    assert threading.get_ident() not in keys.threads


async def test_a_missing_key_in_a_review_is_unavailable_and_sends_nothing() -> None:
    provider, recorder, _ = make(reply(), keys=FakeKeys())

    with pytest.raises(ProviderUnavailableError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == copy(NO_KEY)
    assert recorder.requests == []


async def test_a_key_store_error_in_a_review_is_unavailable_with_its_message() -> None:
    keys = FakeKeys()
    keys.error = KeyStoreUnsafeError("The key file can be opened by other accounts. Delete it.")
    provider, recorder, _ = make(reply(), keys=keys)

    with pytest.raises(ProviderUnavailableError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == keys.error.message
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert recorder.requests == []


async def test_the_key_goes_only_into_the_auth_header() -> None:
    provider, recorder, _ = make(reply())

    await provider.complete_structured(REQUEST)

    [request] = recorder.requests
    assert request.headers["x-api-key"] == KEY
    assert KEY not in str(request.url)
    assert KEY.encode() not in request.content
    assert [name for name, value in request.headers.items() if value == KEY] == ["x-api-key"]


# --- pre-send checks (T2, T7) ------------------------------------------------------------------


def built(path: str, body_extra: dict[str, Any] | None = None) -> Vendor:
    def build_bad(request: StructuredRequest[Any], model: str) -> tuple[str, dict[str, Any]]:
        _, body = build(request, model)
        return path, {**body, **(body_extra or {})}

    return dataclasses.replace(VENDOR, build=build_bad)


@pytest.mark.parametrize(
    "vendor",
    [
        pytest.param(built(PATH, {"tools": [{"type": "web_search"}]}), id="extra-body-key"),
        pytest.param(dataclasses.replace(VENDOR, body_keys=frozenset({"model"})), id="missing"),
        pytest.param(built("/v2/reply"), id="outside-the-path-prefix"),
        pytest.param(built("/v1/reply?key=x"), id="query"),
        pytest.param(built("/v1/reply#frag"), id="fragment"),
        pytest.param(built("//evil.test/v1/reply"), id="other-host"),
        pytest.param(built("https://evil.test/v1/reply"), id="absolute-url"),
        pytest.param(built("/v1/../admin"), id="dot-segments"),
        pytest.param(
            dataclasses.replace(VENDOR, origin=httpx.URL("http://api.vendor.test")), id="http"
        ),
    ],
)
async def test_a_request_that_breaks_the_vendors_rules_is_never_sent(vendor: Vendor) -> None:
    provider, recorder, _ = make(reply(), vendor=vendor)

    with pytest.raises(ProviderInvalidOutputError) as raised:
        await provider.complete_structured(REQUEST)

    assert recorder.requests == []
    assert raised.value.message == copy(UNREADABLE)


async def test_the_request_goes_to_the_fixed_origin_with_the_allowlisted_body() -> None:
    provider, recorder, _ = make(reply())

    await provider.complete_structured(REQUEST)

    [request] = recorder.requests
    assert request.url == httpx.URL("https://api.vendor.test/v1/reply")
    assert request.method == "POST"
    assert request.headers["content-type"] == "application/json"
    assert request.headers["accept-encoding"] == "identity"
    assert recorder.bodies == [
        {"model": MODEL, "system": REQUEST.system_prompt, "user": REQUEST.user_content}
    ]


async def test_the_body_is_ascii_json() -> None:
    request = StructuredRequest(system_prompt="s", user_content="café \ud800 ☃", output_type=Answer)
    provider, recorder, _ = make(reply())

    await provider.complete_structured(request)

    [sent] = recorder.requests
    assert sent.content.isascii()


# --- results (L3) ------------------------------------------------------------------------------


async def test_a_valid_reply_is_validated_and_carries_the_configured_model() -> None:
    provider, _, _ = make(reply(model="something-else", **{"in": 12}))

    result = await provider.complete_structured(REQUEST)

    assert result.output == Answer.model_validate(GOOD)
    assert result.provider == "fake_api"
    assert result.model == MODEL
    assert result.usage == Usage(input_tokens=12)


@pytest.mark.parametrize(
    ("handler", "template"),
    [
        pytest.param(answer({"refused": True}), REFUSED, id="refused"),
        pytest.param(answer({"cut": True}), TRUNCATED, id="truncated"),
        pytest.param(answer({"nothing": 1}), UNREADABLE, id="unreadable-envelope"),
        pytest.param(raw(200, b"not json"), UNREADABLE, id="malformed"),
        pytest.param(raw(200, b"[" * 100_000), UNREADABLE, id="deeply-nested"),
        pytest.param(raw(200, b"{}", {"Content-Encoding": "gzip"}), UNREADABLE, id="compressed"),
        pytest.param(
            lambda _: streamed(200, b" " * (MAX_REPLY_BYTES + 1)), UNREADABLE, id="oversized"
        ),
    ],
)
async def test_a_reply_that_cant_be_used_fails_once_without_a_retry(
    handler: Handler, template: str
) -> None:
    provider, recorder, time = make(handler)

    with pytest.raises(ProviderInvalidOutputError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == copy(template)
    assert len(recorder.requests) == 1
    assert time.sleeps == []


@pytest.mark.parametrize(
    "text",
    [
        pytest.param('{"claims": "not a list"}', id="off-schema"),
        pytest.param('{"claims": [], "extra": 1}', id="extra-field"),
        pytest.param("not json", id="not-json"),
        pytest.param("[" * 100_000, id="deeply-nested"),
    ],
)
async def test_an_off_schema_reply_fails_with_the_format_message(text: str) -> None:
    provider, recorder, _ = make(reply(text))

    with pytest.raises(ProviderInvalidOutputError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == (
        "Fakeco returned a reply that didn't match the expected format. Try again."
    )
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert len(recorder.requests) == 1


# --- retries (T5) ------------------------------------------------------------------------------


async def test_overloaded_twice_then_ok_takes_three_requests() -> None:
    provider, recorder, time = make(answer({}, 503), answer({}, 503), reply(), rng=0.5)

    result = await provider.complete_structured(REQUEST)

    assert result.output == Answer.model_validate(GOOD)
    assert len(recorder.requests) == 3
    assert time.sleeps == [0.25, 0.5]


async def test_overloaded_every_time_stops_after_three_requests() -> None:
    provider, recorder, time = make(answer({}, 503))

    with pytest.raises(ProviderFailedError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == copy(VENDOR_ERROR, status=503)
    assert len(recorder.requests) == 3
    assert len(time.sleeps) == 2


async def test_rate_limited_every_time_says_so_after_three_requests() -> None:
    provider, recorder, _ = make(answer({}, 429))

    with pytest.raises(ProviderFailedError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == copy(RATE_LIMITED)
    assert len(recorder.requests) == 3


async def test_a_vendor_retry_after_is_honoured() -> None:
    provider, recorder, time = make(answer({}, 429, {"retry-after": "7"}), reply())

    await provider.complete_structured(REQUEST)

    assert time.sleeps == [7.0]
    assert len(recorder.requests) == 2


@pytest.mark.parametrize(
    "headers",
    [{"retry-after": "999999"}, {"retry-after": "61"}, {"x-should-retry": "false"}],
)
async def test_a_vendor_that_asks_for_a_long_wait_or_no_retry_gets_one_request(
    headers: dict[str, str],
) -> None:
    provider, recorder, time = make(answer({}, 503, headers), reply())

    with pytest.raises(ProviderFailedError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == copy(VENDOR_ERROR, status=503)
    assert len(recorder.requests) == 1
    assert time.sleeps == []


async def test_the_total_deadline_bounds_attempts_and_sleeps() -> None:
    provider, recorder, time = make(answer({}, 503, {"retry-after": "15"}), reply(), timeout=20.0)
    provider_two, recorder_two, time_two = make(
        answer({}, 503, {"retry-after": "15"}), timeout=35.0
    )

    with pytest.raises(ProviderFailedError) as first:
        await provider.complete_structured(REQUEST)
    with pytest.raises(ProviderFailedError) as second:
        await provider_two.complete_structured(REQUEST)

    # 0 + 15 + 10 > 20: no room to wait, so the vendor's own error is reported, not a timeout.
    assert len(recorder.requests) == 1
    assert time.sleeps == []
    assert first.value.message == copy(VENDOR_ERROR, status=503)
    # 0 + 15 + 10 <= 35, then 15 + 15 + 10 > 35.
    assert len(recorder_two.requests) == 2
    assert time_two.sleeps == [15.0]
    assert second.value.message == copy(VENDOR_ERROR, status=503)


async def test_a_deadline_already_passed_sends_nothing_more() -> None:
    time = FakeTime()

    def slow_overload(_: httpx.Request) -> httpx.Response:
        time.now += 25.0
        return streamed(503, b"{}")

    provider, recorder, _ = make(slow_overload, timeout=30.0, time=time)

    with pytest.raises(ProviderFailedError):
        await provider.complete_structured(REQUEST)

    assert len(recorder.requests) == 1


@pytest.mark.parametrize(
    ("error", "kind", "template"),
    [
        pytest.param(httpx.ReadTimeout, ProviderTimeoutError, TIMEOUT, id="read-timeout"),
        pytest.param(httpx.WriteTimeout, ProviderTimeoutError, TIMEOUT, id="write-timeout"),
        pytest.param(httpx.PoolTimeout, ProviderTimeoutError, TIMEOUT, id="pool-timeout"),
        pytest.param(
            httpx.RemoteProtocolError, ProviderFailedError, CONNECTION_BROKE, id="protocol"
        ),
        pytest.param(httpx.ReadError, ProviderFailedError, CONNECTION_BROKE, id="read-error"),
    ],
)
async def test_a_failure_after_the_request_went_out_is_never_retried(
    error: type[httpx.TransportError], kind: type[ReviewerError], template: str
) -> None:
    provider, recorder, time = make(fail_with(error), reply())

    with pytest.raises(kind) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == copy(template, seconds="300")
    assert len(recorder.requests) == 1
    assert time.sleeps == []


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
async def test_a_connect_failure_is_retried(error: type[httpx.TransportError]) -> None:
    provider, recorder, _ = make(fail_with(error), reply())

    result = await provider.complete_structured(REQUEST)

    assert result.output == Answer.model_validate(GOOD)
    assert len(recorder.requests) == 2


async def test_a_vendor_that_cant_be_reached_three_times_is_unavailable() -> None:
    provider, recorder, _ = make(fail_with(httpx.ConnectError))

    with pytest.raises(ProviderUnavailableError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == copy(UNREACHABLE)
    assert len(recorder.requests) == 3


@pytest.mark.parametrize(
    ("status", "body", "kind", "template"),
    [
        pytest.param(401, {}, ProviderUnavailableError, KEY_REJECTED, id="401"),
        pytest.param(403, {}, ProviderUnavailableError, NO_ACCESS, id="403"),
        pytest.param(404, {}, ProviderUnavailableError, MODEL_UNKNOWN, id="404"),
        pytest.param(
            429, {"error": {"code": "quota"}}, ProviderUnavailableError, QUOTA, id="quota"
        ),
        pytest.param(413, {}, ProviderFailedError, TOO_LARGE, id="413"),
        pytest.param(400, {}, ProviderFailedError, BAD_REQUEST, id="400"),
        pytest.param(418, {}, ProviderFailedError, VENDOR_ERROR, id="other"),
        pytest.param(307, {}, ProviderFailedError, VENDOR_ERROR, id="redirect"),
    ],
)
async def test_errors_that_wont_change_on_a_retry_take_one_request(
    status: int, body: object, kind: type[ReviewerError], template: str
) -> None:
    def respond(_: httpx.Request) -> httpx.Response:
        return streamed(
            status, json_bytes(body), {"Location": "https://elsewhere.invalid/", "retry-after": "1"}
        )

    provider, recorder, time = make(respond, reply())

    with pytest.raises(kind) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == copy(template, status=status)
    assert len(recorder.requests) == 1
    assert time.sleeps == []


def json_bytes(body: object) -> bytes:
    return json.dumps(body).encode()


async def test_an_error_body_over_its_cap_is_classified_by_status_alone() -> None:
    provider, recorder, _ = make(raw(429, b"{" + b" " * 70_000 + b"}"), reply())

    await provider.complete_structured(REQUEST)

    assert len(recorder.requests) == 2


async def test_a_slow_drip_reply_times_out() -> None:
    time = FakeTime()

    class Drip(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(10):
                time.now += 100.0
                yield b" "

    provider, _, _ = make(lambda _: httpx.Response(200, stream=Drip()), time=time)

    with pytest.raises(ProviderTimeoutError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == copy(TIMEOUT, seconds="300")


async def test_retries_and_failures_are_logged_without_any_request_detail(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    provider, _, _ = make(answer({}, 503), fail_with(httpx.ConnectError), answer({}, 401))

    with pytest.raises(ProviderUnavailableError):
        await provider.complete_structured(REQUEST)

    records = [r for r in caplog.records if r.name == "pr_evidence_reviewer.llm.hosted"]
    assert [(r.levelname, r.getMessage()) for r in records] == [
        ("INFO", "Retrying model request"),
        ("INFO", "Retrying model request"),
        ("WARNING", "Model request failed"),
    ]
    assert [r.__dict__["reason"] for r in records[:2]] == ["503", "connect"]
    assert [r.__dict__["attempt"] for r in records[:2]] == [1, 2]
    assert records[0].__dict__["delay_ms"] == 250
    assert records[2].__dict__["kind"] == "key_rejected"
    assert records[2].__dict__["status_code"] == 401
    assert {r.__dict__["provider"] for r in records} == {"fake_api"}
    assert KEY not in caplog.text
    assert "api.vendor.test" not in "".join(r.getMessage() for r in records)


# --- failure boundary (T3, L5) -----------------------------------------------------------------

CANARY_REQUEST = StructuredRequest(
    system_prompt="Extract claims.", user_content=f"PR text {CANARY_TEXT}", output_type=Answer
)


def echo_reply(text: str) -> Handler:
    def respond(request: httpx.Request) -> httpx.Response:
        return answer({"text": text + request.content.decode()})(request)

    return respond


@pytest.mark.parametrize(
    "handler",
    [
        pytest.param(echo(400), id="400"),
        pytest.param(echo(401), id="401"),
        pytest.param(echo(403), id="403"),
        pytest.param(echo(404), id="404"),
        pytest.param(echo(429), id="429"),
        pytest.param(echo(500), id="500"),
        pytest.param(echo(200), id="malformed-envelope"),
        pytest.param(echo_reply('{"claims": "'), id="malformed-json"),
        pytest.param(
            lambda request: answer({"text": json_text({"claims": request.content.decode()})})(
                request
            ),
            id="off-schema",
        ),
        pytest.param(
            lambda request: (_ for _ in ()).throw(
                httpx.ConnectError(f"{CANARY_KEY} {CANARY_TEXT}", request=request)
            ),
            id="transport-error",
        ),
        pytest.param(
            lambda request: (_ for _ in ()).throw(
                httpx.ReadError(f"{CANARY_KEY} {CANARY_TEXT}", request=request)
            ),
            id="read-error",
        ),
    ],
)
async def test_no_failure_carries_the_key_or_the_pr_text(
    handler: Handler, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    keys = FakeKeys({KeyProvider.OPENAI: CANARY_KEY})
    provider, recorder, _ = make(handler, keys=keys)

    with pytest.raises(ReviewerError) as raised:
        await provider.complete_structured(CANARY_REQUEST)

    assert recorder.requests
    error = raised.value
    for text in (str(error), repr(error), caplog.text, error.message):
        assert CANARY_KEY not in text
        assert CANARY_TEXT not in text
    assert error.__cause__ is None
    assert error.__context__ is None


def json_text(value: object) -> str:
    return json.dumps(value)


async def test_an_unexpected_error_is_unreadable_and_logs_only_its_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    def broken_parse(_: object) -> Text | Failure:
        raise KeyError(CANARY_TEXT)

    provider, _, _ = make(reply(), vendor=dataclasses.replace(VENDOR, parse=broken_parse))

    with pytest.raises(ProviderInvalidOutputError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == copy(UNREADABLE)
    assert raised.value.__context__ is None
    assert CANARY_TEXT not in caplog.text
    [record] = [r for r in caplog.records if r.name == "pr_evidence_reviewer.llm.hosted"]
    assert record.__dict__["error_type"] == "KeyError"
    assert record.exc_info is None


async def test_cancelling_mid_reply_closes_the_stream_and_re_raises() -> None:
    started = asyncio.Event()
    closed = asyncio.Event()

    class Hanging(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"{"
            started.set()
            await asyncio.Event().wait()

        async def aclose(self) -> None:
            closed.set()

    provider, _, _ = make(lambda _: httpx.Response(200, stream=Hanging()))
    task = asyncio.create_task(provider.complete_structured(REQUEST))
    await started.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert closed.is_set()


async def test_cancelling_during_a_retry_wait_re_raises() -> None:
    waiting = asyncio.Event()

    async def hang(_: float) -> None:
        waiting.set()
        await asyncio.Event().wait()

    recorder = Recorder(answer({}, 503))
    provider = HostedApiProvider(
        VENDOR,
        FakeKeys({KeyProvider.OPENAI: KEY}),
        MODEL,
        transport=httpx.MockTransport(recorder),
        sleep=hang,
    )
    task = asyncio.create_task(provider.complete_structured(REQUEST))
    await waiting.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# --- model names (T7) --------------------------------------------------------------------------


def test_a_valid_model_name_is_returned() -> None:
    assert validate_model(VENDOR, "fake-model-2.1") == "fake-model-2.1"


@pytest.mark.parametrize("name", ["", "a/b", "m?x", "m#x", "m%2f", "..", "m x", "M", "-m", "m:x"])
def test_a_bad_model_name_is_refused_without_echoing_it(name: str) -> None:
    with pytest.raises(HostedSettingsError) as raised:
        validate_model(VENDOR, name)

    message = str(raised.value)
    assert message == BAD_MODEL.format(
        vendor="Fakeco",
        flag="--fake-model",
        example="fake-model-1",
        rule="lowercase letters, digits, '.' or '-'",
    )
    assert "--fake-model" in message
    assert isinstance(raised.value, ValueError)


def test_the_constructor_validates_the_model() -> None:
    with pytest.raises(HostedSettingsError):
        HostedApiProvider(VENDOR, FakeKeys(), "a/../b")


def test_the_provider_takes_its_id_and_name_from_the_vendor() -> None:
    provider = HostedApiProvider(VENDOR, FakeKeys(), MODEL)

    assert provider.id == "fake_api"
    assert provider.name == "Fake API"
    assert provider.model == MODEL


# --- shared vendor helpers ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, "bad_request"),
        (401, "key_rejected"),
        (403, "no_access"),
        (404, "model_unknown"),
        (413, "too_large"),
        (422, "bad_request"),
        (429, "rate_limited"),
        (500, "overloaded"),
        (502, "overloaded"),
        (503, "overloaded"),
        (504, "overloaded"),
        (529, "overloaded"),
        (501, "vendor_error"),
        (307, "vendor_error"),
        (201, "vendor_error"),
        (418, "vendor_error"),
    ],
)
def test_status_failure_maps_every_status(status: int, kind: str) -> None:
    assert status_failure(status) == Failure(kind)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"error": {"type": "billing_error"}}, "billing_error"),
        ({"error": {"type": 3}}, None),
        ({"error": "billing_error"}, None),
        (["error"], None),
        (None, None),
    ],
)
def test_error_string_reads_only_a_string_field(body: object, expected: str | None) -> None:
    assert error_string(body, "type") == expected


def test_the_off_schema_copy_matches_validate_output() -> None:
    with pytest.raises(ProviderInvalidOutputError) as raised:
        validate_output({"claims": 1}, Answer, "Fakeco")

    assert raised.value.message == OFF_SCHEMA.format(vendor="Fakeco")


# --- fix round 1: copy, the fixed-copy mark (B1), unsafe requests (security S2) ---------------


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        (
            KEY_REJECTED,
            "Fakeco didn't accept the saved API key. Save a new key from the Fakeco Console, or "
            "restart the reviewer if you've fixed this one.",
        ),
        (
            QUOTA,
            "Your Fakeco Inc account is out of credit or quota. Check billing in the Fakeco Console, "
            "then try again.",
        ),
        (
            NO_ACCESS,
            "Your Fakeco API key can't use fake-model-1. Check the key's permissions, or start the "
            "reviewer with --fake-model <name> to use another model.",
        ),
        (
            MODEL_UNKNOWN,
            "Fakeco doesn't offer a model called fake-model-1. Start the reviewer with "
            "--fake-model <name> to use another.",
        ),
        (
            BAD_REQUEST,
            "Fakeco turned down the request (HTTP 400). fake-model-1 may not support structured "
            "replies. Start the reviewer with --fake-model <name> to use another model, or choose "
            "another model provider.",
        ),
        (
            TOO_LARGE,
            "This pull request is too large for fake-model-1. Choose another model provider.",
        ),
        (
            REFUSED,
            "Fakeco declined to answer this review, so there's no result. Try again, or choose "
            "another model provider.",
        ),
        (
            TRUNCATED,
            "Fakeco's reply was cut off before it finished, so it wasn't used. Try again, or choose "
            "another model provider.",
        ),
        (
            READY,
            "Uses fake-model-1 with your saved Fakeco API key ending \u2026WXYZ. Reviews send the "
            "pull request's code to Fakeco Inc.",
        ),
    ],
)
def test_the_copy_reads_as_reviewed(template: str, expected: str) -> None:
    assert copy(template, status=400, last4="WXYZ") == expected


def test_the_bad_model_copy_reads_as_reviewed() -> None:
    with pytest.raises(HostedSettingsError) as raised:
        validate_model(VENDOR, "a/b")

    assert str(raised.value) == (
        "The value given to --fake-model isn't a valid Fakeco model name. Use one such as "
        "fake-model-1, with only lowercase letters, digits, '.' or '-'."
    )


@pytest.mark.parametrize(
    "handler",
    [
        pytest.param(answer({}, 401), id="key_rejected"),
        pytest.param(answer({"error": {"code": "quota"}}, 429), id="quota"),
        pytest.param(answer({}, 503), id="overloaded"),
        pytest.param(answer({}, 400), id="bad_request"),
        pytest.param(answer({"refused": True}), id="refused"),
        pytest.param(reply('{"claims": 1}'), id="off_schema"),
        pytest.param(raw(200, b"nope"), id="unreadable"),
        pytest.param(fail_with(httpx.ReadTimeout), id="timeout"),
        pytest.param(fail_with(httpx.ConnectError), id="unreachable"),
        pytest.param(fail_with(httpx.ReadError), id="broke"),
    ],
)
async def test_every_failure_from_the_copy_tables_is_marked_fixed_copy(handler: Handler) -> None:
    provider, _, _ = make(handler)

    with pytest.raises(ReviewerError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.fixed_copy is True


async def test_no_key_is_marked_fixed_copy() -> None:
    provider, _, _ = make(reply(), keys=FakeKeys())

    with pytest.raises(ProviderUnavailableError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.fixed_copy is True


async def test_a_key_store_message_is_not_marked_fixed_copy() -> None:
    # It names a file path; the job view keeps its generic reason for it.
    keys = FakeKeys()
    keys.error = KeyStoreUnsafeError("The key file C:/Users/someone/ai_keys.json is unsafe.")
    provider, _, _ = make(reply(), keys=keys)

    with pytest.raises(ProviderUnavailableError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.fixed_copy is False


def test_errors_are_not_fixed_copy_by_default() -> None:
    assert ProviderUnavailableError("anything").fixed_copy is False


async def test_saving_the_same_key_again_keeps_it_rejected() -> None:
    keys = FakeKeys({KeyProvider.OPENAI: KEY})
    provider, _, _ = make(answer({}, 401), keys=keys)
    with pytest.raises(ProviderUnavailableError):
        await provider.complete_structured(REQUEST)

    keys.keys[KeyProvider.OPENAI] = "".join(KEY)

    assert provider.status().available is False
    assert provider.status().detail == copy(KEY_REJECTED)


async def test_an_unsafe_request_is_logged_as_an_error_by_type_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    provider, recorder, _ = make(reply(), vendor=built(f"/v2/{CANARY_TEXT}"))

    with pytest.raises(ProviderInvalidOutputError) as raised:
        await provider.complete_structured(REQUEST)

    assert raised.value.message == copy(UNREADABLE)
    assert raised.value.fixed_copy is True
    assert recorder.requests == []
    [record] = [r for r in caplog.records if r.name == "pr_evidence_reviewer.llm.hosted"]
    assert record.levelname == "ERROR"
    assert record.getMessage() == "Model request refused before sending"
    assert record.__dict__["kind"] == "unsafe_request"
    assert record.__dict__["error_type"] == "UnsafeRequestError"
    assert record.exc_info is None
    assert CANARY_TEXT not in caplog.text
