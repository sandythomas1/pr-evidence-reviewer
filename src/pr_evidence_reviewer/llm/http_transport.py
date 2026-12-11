"""Transport rules shared by every HTTP model provider (ADR 0004): Ollama and the API-key vendors.

- `hardened_client` builds the only kind of client these providers use: no proxy or certificate
  settings from the environment (`trust_env=False`), no redirects, certificate checks on, a fixed
  base URL and `Accept-Encoding: identity`.
- `read_capped` reads raw bytes up to a cap, refuses any transfer compression (a cap counted after
  decompression can't stop a compression bomb) and checks a total deadline on every chunk, so a server
  that drips its body can't hold a worker.
- `load_json` treats malformed JSON, and JSON nested deeply enough to exhaust the parser, as unreadable.
- `token_count` keeps a usage count only when it is a whole number between 0 and 10^9.

Nothing here logs. Callers decide what (if anything) to log, and never log a URL, header or body.
"""

import json
from collections.abc import AsyncIterator, Callable

import httpx

MAX_TOKEN_COUNT = 10**9
# No transfer compression: a size cap counted after decompression can't stop a compression bomb.
IDENTITY_ENCODING = {"Accept-Encoding": "identity"}

Clock = Callable[[], float]


class DeadlinePassedError(Exception):
    """The total deadline passed while the body was still arriving."""


def hardened_client(
    base_url: httpx.URL,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: httpx.Timeout,
) -> httpx.AsyncClient:
    """An async client that ignores the environment, never follows a redirect and verifies TLS.

    `transport` is for tests only (an `httpx.MockTransport`).
    """
    return httpx.AsyncClient(
        base_url=base_url,
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
        verify=True,
        headers=IDENTITY_ENCODING,
    )


async def read_capped(
    response: httpx.Response,
    chunks: AsyncIterator[bytes],
    max_bytes: int,
    deadline: float,
    clock: Clock,
) -> bytes | None:
    """The raw body, or None when it's compressed or over `max_bytes`. Stops reading at the cap.

    Chunks are taken as they arrive (no re-chunking), so the deadline is checked on every read.
    """
    if not plain_body(response, max_bytes):
        return None
    body = bytearray()
    async for chunk in chunks:
        if clock() > deadline:
            raise DeadlinePassedError
        body += chunk
        if len(body) > max_bytes:
            return None
    return bytes(body)


def plain_body(response: httpx.Response, max_bytes: int) -> bool:
    """No transfer compression at all (`identity, gzip` included), and no declared length over the cap."""
    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
        return False
    declared = response.headers.get("content-length", "")
    return not (declared.isdigit() and int(declared) > max_bytes)


def load_json(raw: str | bytes) -> object | None:
    """Parsed JSON, or None (JSON null too: no caller accepts it). Deep nesting can exhaust the
    parser's recursion, so RecursionError counts as unreadable as well (threat T5)."""
    try:
        parsed: object = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return parsed


def count_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def token_count(value: object) -> int | None:
    count = count_or_none(value)
    return count if count is not None and count <= MAX_TOKEN_COUNT else None
