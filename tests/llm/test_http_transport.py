"""The shared HTTP transport rules for every HTTP model provider (ADR 0004, threat T9, L6)."""

import gzip
import json
import ssl
from collections.abc import AsyncIterator

import httpx
import pytest

from pr_evidence_reviewer.llm.http_transport import (
    IDENTITY_ENCODING,
    MAX_TOKEN_COUNT,
    DeadlinePassedError,
    count_or_none,
    hardened_client,
    load_json,
    plain_body,
    read_capped,
    token_count,
)

pytestmark = pytest.mark.anyio

ORIGIN = httpx.URL("https://api.example.test")


def response(headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(200, headers=headers or {})


class Chunks:
    """An async body that counts how many chunks were taken from it."""

    def __init__(self, *chunks: bytes) -> None:
        self._chunks = chunks
        self.taken = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            self.taken += 1
            yield chunk


class SteppingClock:
    def __init__(self, step: float) -> None:
        self._now = 0.0
        self._step = step

    def __call__(self) -> float:
        self._now += self._step
        return self._now


def still() -> float:
    return 0.0


# --- read_capped / plain_body ------------------------------------------------------------------


@pytest.mark.parametrize("encoding", ["gzip", "br", "identity, gzip", "deflate"])
async def test_a_compressed_body_is_refused_without_reading_it(encoding: str) -> None:
    body = Chunks(gzip.compress(b"{}"))

    raw = await read_capped(response({"Content-Encoding": encoding}), body, 1024, 10.0, still)

    assert raw is None
    assert body.taken == 0


async def test_an_identity_body_is_read_whole() -> None:
    raw = await read_capped(
        response({"Content-Encoding": "Identity"}), Chunks(b"ab", b"cd"), 1024, 10.0, still
    )

    assert raw == b"abcd"


async def test_a_declared_length_over_the_cap_is_refused_before_reading() -> None:
    body = Chunks(b"x")

    raw = await read_capped(response({"Content-Length": "1025"}), body, 1024, 10.0, still)

    assert raw is None
    assert body.taken == 0


async def test_a_body_exactly_at_the_cap_is_kept() -> None:
    raw = await read_capped(response(), Chunks(b"x" * 1024), 1024, 10.0, still)

    assert raw == b"x" * 1024


async def test_a_streamed_body_over_the_cap_stops_at_the_cap() -> None:
    body = Chunks(b"x" * 600, b"x" * 600, b"x" * 600)

    raw = await read_capped(response(), body, 1024, 10.0, still)

    assert raw is None
    assert body.taken == 2


async def test_a_slow_drip_passes_the_deadline() -> None:
    with pytest.raises(DeadlinePassedError):
        await read_capped(response(), Chunks(*[b" "] * 10), 1024, 2.0, SteppingClock(step=0.5))


def test_plain_body_accepts_no_encoding_and_a_small_declared_length() -> None:
    assert plain_body(response({"Content-Length": "10"}), 10) is True
    assert plain_body(response({"Content-Length": "11"}), 10) is False


# --- load_json ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b"[" * 100_000, id="10^5-nesting"),
        pytest.param(b"{" * 100_000, id="10^5-object-nesting"),
        pytest.param(b"not json", id="malformed"),
        pytest.param(b"\xff\xfe", id="bad-bytes"),
        pytest.param(b"null", id="null"),
    ],
)
def test_unreadable_json_is_none(raw: bytes) -> None:
    assert load_json(raw) is None


def test_json_is_parsed() -> None:
    assert load_json(json.dumps({"a": [1]})) == {"a": [1]}


# --- counts ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, 0),
        (12, 12),
        (MAX_TOKEN_COUNT, MAX_TOKEN_COUNT),
        (MAX_TOKEN_COUNT + 1, None),
        (-1, None),
        (True, None),
        (1.0, None),
        ("5", None),
        (None, None),
    ],
)
def test_token_count_keeps_only_plausible_whole_numbers(
    value: object, expected: int | None
) -> None:
    assert token_count(value) == expected


def test_count_or_none_has_no_upper_bound() -> None:
    assert count_or_none(10**12) == 10**12
    assert count_or_none(False) is None


# --- hardened_client (L6) ----------------------------------------------------------------------


def test_the_real_client_ignores_the_environment_never_redirects_and_verifies_certificates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    client = hardened_client(ORIGIN, timeout=httpx.Timeout(5.0))

    assert client.trust_env is False
    assert client.follow_redirects is False
    assert client.base_url == ORIGIN
    assert client.headers["accept-encoding"] == IDENTITY_ENCODING["Accept-Encoding"]
    transport = client._transport
    assert isinstance(transport, httpx.AsyncHTTPTransport)
    context = transport._pool._ssl_context
    assert context is not None
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert client._mounts == {}


async def test_a_redirect_is_returned_not_followed() -> None:
    seen: list[httpx.URL] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(307, headers={"Location": "https://elsewhere.invalid/steal"})

    async with hardened_client(
        ORIGIN, transport=httpx.MockTransport(respond), timeout=httpx.Timeout(5.0)
    ) as client:
        reply = await client.post("/v1/x", content=b"{}")

    assert reply.status_code == 307
    assert seen == [httpx.URL("https://api.example.test/v1/x")]


async def test_every_request_asks_for_an_uncompressed_body() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    async with hardened_client(
        ORIGIN, transport=httpx.MockTransport(respond), timeout=httpx.Timeout(5.0)
    ) as client:
        await client.get("/")

    [request] = seen
    assert request.headers["accept-encoding"] == "identity"
