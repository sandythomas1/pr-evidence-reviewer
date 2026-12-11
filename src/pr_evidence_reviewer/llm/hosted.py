"""Hosted model APIs reached with the person's own API key: Anthropic, OpenAI and Gemini.

`HostedApiProvider` does what the three vendors share. Each vendor module supplies one `Vendor`: its
fixed origin, its auth header, and pure functions that build the request body and read the reply.

What is sent, and where (ADR 0004, ADR 0005, threats T2 and T7):
- One `POST` to the vendor's hard-coded https origin. Nothing in a request or the environment can
  change it, and before anything is sent the URL is checked again: same scheme, host and port as the
  origin, the vendor's path prefix, no query, fragment or percent-escapes.
- The body is built from a fixed key allowlist (never tools) and serialised once as ASCII JSON.
- The key is read from the key store on every call, off the event loop, and goes only into the
  vendor's auth header. It is never cached, logged, put in a URL or an error.

What comes back (threats T1, T5, T9):
- Raw bytes are capped (2 MiB for a reply, 64 KiB for an error body), transfer compression is refused
  and one total deadline covers every attempt and every wait.
- An error is classified from its status and a few enum-like codes in the capped body. The body is
  never quoted or logged.
- Rate limits, overload and connect failures are retried (at most three attempts, `llm/retry.py`).
  Nothing is retried once the request may have been processed: a read timeout, a broken connection,
  a cut-off or unreadable body, or a reply that fails our checks.
- The vendor's terminal state is checked before its text is used, and the text is validated against
  the requested pydantic model. Nothing partial or unvalidated is returned.

Failures (threat T3): every failure becomes a `Provider*Error` with fixed copy, raised with no cause or
context, so no httpx request (whose headers hold the key) or validation error (whose input holds the
reply) rides along. Log lines carry the provider id, the attempt, the HTTP status and the failure
kind only: never a URL, header, body, prompt or reply.

`status()` is local only (threat T6): it reads the key store and builds no client. It shows the last
four characters of the saved key so a swapped key is visible (T4), and remembers only a SHA-256
digest of a key the vendor rejected.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final, Literal

import httpx
from pydantic import BaseModel

from pr_evidence_reviewer.errors import (
    ProviderFailedError,
    ProviderInvalidOutputError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ReviewerError,
)
from pr_evidence_reviewer.keys.store import ApiKeySource, KeyProvider
from pr_evidence_reviewer.llm.base import (
    ProviderStatus,
    StructuredRequest,
    StructuredResult,
    Usage,
    validate_output,
)
from pr_evidence_reviewer.llm.http_transport import (
    Clock,
    DeadlinePassedError,
    hardened_client,
    load_json,
    read_capped,
)
from pr_evidence_reviewer.llm.retry import RetryPolicy, next_delay, retry_after_seconds

logger = logging.getLogger(__name__)

# The same as the CLI adapters: one structured reply can take minutes on a large pull request.
DEFAULT_TIMEOUT_SECONDS: Final = 300.0
CONNECT_TIMEOUT_SECONDS: Final = 10.0
MAX_REPLY_BYTES: Final = 2 * 1024 * 1024
MAX_ERROR_BYTES: Final = 64 * 1024
# A fixed ceiling on the reply. On reasoning models it also covers thinking tokens.
MAX_OUTPUT_TOKENS: Final = 32768
DEFAULT_RETRY_POLICY: Final = RetryPolicy()

# Copy. {vendor}, {company}, {console}, {flag} and {model} come only from constants and validated
# settings, {status} from the HTTP status code and {seconds} from the configured timeout (L12).
# Nothing from a vendor reply, so every error built from these is marked `fixed_copy`.
NO_KEY: Final = (
    'No {vendor} API key is saved. Add one (see "API keys" in the README), then try again.'
)
# Saving the same key again doesn't clear a rejection (the digest still matches), so this asks for
# a new key or a restart.
KEY_REJECTED: Final = (
    "{vendor} didn't accept the saved API key. Save a new key from {console}, or restart the "
    "reviewer if you've fixed this one."
)
NO_ACCESS: Final = (
    "Your {vendor} API key can't use {model}. Check the key's permissions, or start the reviewer "
    "with {flag} <name> to use another model."
)
MODEL_UNKNOWN: Final = (
    "{vendor} doesn't offer a model called {model}. Start the reviewer with {flag} <name> to use "
    "another."
)
QUOTA: Final = (
    "Your {company} account is out of credit or quota. Check billing in {console}, then try again."
)
RATE_LIMITED: Final = (
    "{vendor} is limiting how often this key can send requests. Wait a minute, then try again."
)
VENDOR_ERROR: Final = "{vendor} returned an error (HTTP {status}). Try again in a few minutes."
TOO_LARGE: Final = "This pull request is too large for {model}. Choose another model provider."
BAD_REQUEST: Final = (
    "{vendor} turned down the request (HTTP {status}). {model} may not support structured replies. "
    "Start the reviewer with {flag} <name> to use another model, or choose another model provider."
)
REFUSED: Final = (
    "{vendor} declined to answer this review, so there's no result. Try again, or choose another "
    "model provider."
)
TRUNCATED: Final = (
    "{vendor}'s reply was cut off before it finished, so it wasn't used. Try again, or choose "
    "another model provider."
)
UNREADABLE: Final = "{vendor} returned a reply that couldn't be read. Try again."
# The same text `validate_output` uses, built here so no validation error is ever chained.
OFF_SCHEMA: Final = "{vendor} returned a reply that didn't match the expected format. Try again."
TIMEOUT: Final = "{vendor} didn't finish within {seconds} seconds. Try again."
UNREACHABLE: Final = "Couldn't reach {vendor}. Check your internet connection, then try again."
CONNECTION_BROKE: Final = "The connection to {vendor} broke before it answered. Try again."
READY: Final = (
    "Uses {model} with your saved {vendor} API key ending \u2026{last4}. Reviews send the pull "
    "request's code to {company}."
)
# Appended to the Gemini API's ready status (threat T8).
FREE_TIER_NOTE: Final = " On Google's free tier, Google may use it to improve its products."
BAD_MODEL: Final = (
    "The value given to {flag} isn't a valid {vendor} model name. Use one such as {example}, with "
    "only {rule}."
)

FailureKind = Literal[
    "key_rejected",
    "no_access",
    "model_unknown",
    "quota",
    "rate_limited",
    "overloaded",
    "too_large",
    "bad_request",
    "vendor_error",
    "refused",
    "truncated",
    "unreadable",
]
# Failures that aren't a vendor verdict: the transport's, and our own check of the reply.
_LocalKind = Literal["off_schema", "timeout", "unreachable", "broke"]

_ERRORS: Final[dict[FailureKind | _LocalKind, tuple[type[ReviewerError], str]]] = {
    "key_rejected": (ProviderUnavailableError, KEY_REJECTED),
    "no_access": (ProviderUnavailableError, NO_ACCESS),
    "model_unknown": (ProviderUnavailableError, MODEL_UNKNOWN),
    "quota": (ProviderUnavailableError, QUOTA),
    "rate_limited": (ProviderFailedError, RATE_LIMITED),
    "overloaded": (ProviderFailedError, VENDOR_ERROR),
    "vendor_error": (ProviderFailedError, VENDOR_ERROR),
    "too_large": (ProviderFailedError, TOO_LARGE),
    "bad_request": (ProviderFailedError, BAD_REQUEST),
    "refused": (ProviderInvalidOutputError, REFUSED),
    "truncated": (ProviderInvalidOutputError, TRUNCATED),
    "unreadable": (ProviderInvalidOutputError, UNREADABLE),
    "off_schema": (ProviderInvalidOutputError, OFF_SCHEMA),
    "timeout": (ProviderTimeoutError, TIMEOUT),
    "unreachable": (ProviderUnavailableError, UNREACHABLE),
    "broke": (ProviderFailedError, CONNECTION_BROKE),
}
_STATUS_KINDS: Final[dict[int, FailureKind]] = {
    400: "bad_request",
    401: "key_rejected",
    403: "no_access",
    404: "model_unknown",
    413: "too_large",
    422: "bad_request",
    429: "rate_limited",
}
_OVERLOADED_STATUSES: Final = frozenset({500, 502, 503, 504, 529})
_RETRYABLE: Final[frozenset[FailureKind]] = frozenset({"rate_limited", "overloaded"})
_PROVIDER_ERRORS: Final = (
    ProviderUnavailableError,
    ProviderFailedError,
    ProviderInvalidOutputError,
    ProviderTimeoutError,
)

Sleep = Callable[[float], Awaitable[None]]


class HostedSettingsError(ValueError):
    """A hosted provider's startup setting is unusable. The message is fixed and never quotes it."""


@dataclass(frozen=True)
class Failure:
    """A vendor reply that can't be used, and why."""

    kind: FailureKind


@dataclass(frozen=True)
class Text:
    """The vendor's reply text, after its terminal state checked out, and its usage counts."""

    text: str
    usage: Usage


@dataclass(frozen=True)
class Vendor:
    """Everything that differs between the hosted APIs. The functions are pure."""

    provider_id: str
    name: str
    vendor: str
    # Who receives the pull request's code ("Google" for Gemini), and where the person manages the
    # key and billing ("the Anthropic Console").
    company: str
    console: str
    key: KeyProvider
    origin: httpx.URL
    path_prefix: str
    model_flag: str
    model_pattern: re.Pattern[str]
    default_model: str
    model_rule: str
    # The exact top-level keys of every request body (threat T2).
    body_keys: frozenset[str]
    build: Callable[[StructuredRequest[Any], str], tuple[str, dict[str, Any]]]
    auth_headers: Callable[[str], dict[str, str]]
    parse: Callable[[object], Text | Failure]
    classify: Callable[[int, httpx.Headers, object | None], Failure]
    # Appended to the ready status, e.g. a data-use note.
    status_note: str = ""


def validate_model(vendor: Vendor, raw: str) -> str:
    """`raw` if it's a valid model id for `vendor`. Raises HostedSettingsError with fixed copy."""
    if not vendor.model_pattern.fullmatch(raw):
        raise HostedSettingsError(
            BAD_MODEL.format(
                vendor=vendor.vendor,
                flag=vendor.model_flag,
                example=vendor.default_model,
                rule=vendor.model_rule,
            )
        )
    return raw


def status_failure(status: int) -> Failure:
    """The failure an HTTP status means when the vendor's body adds nothing more specific."""
    if status in _OVERLOADED_STATUSES:
        return Failure("overloaded")
    return Failure(_STATUS_KINDS.get(status, "vendor_error"))


def error_string(body: object | None, name: str) -> str | None:
    """`body["error"][name]` when it's a string, else None. For comparing with fixed values only:
    the result is never logged, quoted or put in an error."""
    error = body.get("error") if isinstance(body, dict) else None
    value = error.get(name) if isinstance(error, dict) else None
    return value if isinstance(value, str) else None


class UnsafeRequestError(Exception):
    """A built request broke the vendor's fixed rules, so it was not sent. A programming error."""


@dataclass(frozen=True)
class _Reply:
    """HTTP 200. `envelope` is None when the body was compressed, over the cap or not JSON."""

    envelope: object | None


@dataclass(frozen=True)
class _Refusal:
    """Any other HTTP status, classified by the vendor."""

    failure: Failure
    status: int
    vendor_delay: float | None


class _Unreachable:
    """The connection was never made, so the vendor did no work."""


_UNREACHABLE: Final = _Unreachable()


class HostedApiProvider:
    def __init__(
        self,
        vendor: Vendor,
        keys: ApiKeySource,
        model: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        policy: RetryPolicy = DEFAULT_RETRY_POLICY,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.id = vendor.provider_id
        self.name = vendor.name
        self._vendor = vendor
        self._keys = keys
        self._model = validate_model(vendor, model)
        self._transport = transport
        self._timeout = timeout
        self._policy = policy
        self._clock = clock
        self._sleep = sleep
        self._rng = rng
        # SHA-256 of the last key the vendor rejected, never the key itself.
        self._rejected: bytes | None = None

    @property
    def model(self) -> str:
        return self._model

    def status(self) -> ProviderStatus:
        """Local only: reads the key store, builds no client and sends nothing."""
        try:
            secret = self._keys.get(self._vendor.key)
        except ReviewerError as error:
            return self._status(available=False, detail=error.message)
        if secret is None:
            return self._status(available=False, detail=self._copy(NO_KEY))
        key = secret.get_secret_value()
        if self._rejected is not None and hmac.compare_digest(self._rejected, _digest(key)):
            return self._status(available=False, detail=self._copy(KEY_REJECTED))
        ready = self._copy(READY, last4=key[-4:]) + self._vendor.status_note
        return self._status(available=True, detail=ready)

    async def complete_structured[T: BaseModel](
        self, request: StructuredRequest[T]
    ) -> StructuredResult[T]:
        """The failure boundary. Every error is rebuilt and raised outside the `except` block, so
        it has no cause or context. Cancellation (a BaseException) passes straight through."""
        try:
            return await self._complete(request)
        except _PROVIDER_ERRORS as raised:
            failure: ReviewerError = type(raised)(raised.message, fixed_copy=raised.fixed_copy)
        except UnsafeRequestError:
            # Our own request broke the vendor's rules: a bug, not a flaky vendor (security S2).
            logger.error(
                "Model request refused before sending",
                extra={
                    "provider": self.id,
                    "kind": "unsafe_request",
                    "error_type": UnsafeRequestError.__name__,
                },
            )
            failure = ProviderInvalidOutputError(self._copy(UNREADABLE), fixed_copy=True)
        except Exception as unexpected:
            logger.warning(
                "Model request failed",
                extra={
                    "provider": self.id,
                    "kind": "unreadable",
                    "error_type": type(unexpected).__name__,
                },
            )
            failure = ProviderInvalidOutputError(self._copy(UNREADABLE), fixed_copy=True)
        raise failure

    async def _complete[T: BaseModel](self, request: StructuredRequest[T]) -> StructuredResult[T]:
        key = await self._key()
        path, body = self._vendor.build(request, self._model)
        url = self._checked_url(path, body)
        content = json.dumps(body).encode("ascii")
        envelope = await self._send(key, url, content)
        if envelope is None:
            raise self._failure("unreadable")
        parsed = self._vendor.parse(envelope)
        if isinstance(parsed, Failure):
            raise self._failure(parsed.kind)
        output = _validated(parsed.text, request.output_type, self._vendor.vendor)
        if output is None:
            raise self._failure("off_schema")
        return StructuredResult(
            output=output, provider=self.id, model=self._model, usage=parsed.usage
        )

    async def _key(self) -> str:
        """The key, read per call in a worker thread: the store does file I/O under a lock (L2)."""
        try:
            secret = await asyncio.to_thread(self._keys.get, self._vendor.key)
        except ReviewerError as error:
            message = error.message
        else:
            if secret is None:
                raise ProviderUnavailableError(self._copy(NO_KEY), fixed_copy=True)
            return secret.get_secret_value()
        # The store's own fix-it message (L11), without its exception attached. It names the key
        # file's path, so it isn't marked fixed copy.
        raise ProviderUnavailableError(message)

    def _checked_url(self, path: str, body: dict[str, Any]) -> httpx.URL:
        """The URL to send to, once it's proven to be on the vendor's origin (T2, T7)."""
        vendor = self._vendor
        origin = vendor.origin
        url = origin.join(path) if path.isascii() and "%" not in path else None
        if (
            url is None
            or set(body) != vendor.body_keys
            or origin.scheme != "https"
            or (url.scheme, url.host, url.port) != (origin.scheme, origin.host, origin.port)
            or url.raw_path != path.encode("ascii")
            or not url.path.startswith(vendor.path_prefix)
            or url.query
            or url.fragment
        ):
            raise UnsafeRequestError
        return url

    async def _send(self, key: str, url: httpx.URL, content: bytes) -> object | None:
        """The parsed 200 reply (None if unreadable) after any retries, under one deadline."""
        try:
            async with asyncio.timeout(self._timeout):
                return await self._exchange(key, url, content)
        except (TimeoutError, httpx.TimeoutException, DeadlinePassedError):
            failure = self._failure("timeout")
        except (httpx.TransportError, httpx.StreamError):
            failure = self._failure("broke")
        raise failure

    async def _exchange(self, key: str, url: httpx.URL, content: bytes) -> object | None:
        deadline = self._clock() + self._timeout
        headers = {"Content-Type": "application/json", **self._vendor.auth_headers(key)}
        client_timeout = httpx.Timeout(self._timeout, connect=CONNECT_TIMEOUT_SECONDS)
        async with hardened_client(
            self._vendor.origin, transport=self._transport, timeout=client_timeout
        ) as client:
            attempt = 1
            while True:
                outcome = await self._attempt(client, url, content, headers, deadline)
                if isinstance(outcome, _Reply):
                    self._rejected = None
                    return outcome.envelope
                delay = self._retry_delay(outcome, attempt, deadline)
                if delay is None:
                    raise self._give_up(outcome, key)
                logger.info(
                    "Retrying model request",
                    extra={
                        "provider": self.id,
                        "attempt": attempt,
                        "reason": _reason(outcome),
                        "delay_ms": round(delay * 1000),
                    },
                )
                await self._sleep(delay)
                attempt += 1

    async def _attempt(
        self,
        client: httpx.AsyncClient,
        url: httpx.URL,
        content: bytes,
        headers: dict[str, str],
        deadline: float,
    ) -> _Reply | _Refusal | _Unreachable:
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise DeadlinePassedError
        timeout = httpx.Timeout(remaining, connect=min(CONNECT_TIMEOUT_SECONDS, remaining))
        try:
            async with client.stream(
                "POST", url, content=content, headers=headers, timeout=timeout
            ) as response:
                status = response.status_code
                cap = MAX_REPLY_BYTES if status == 200 else MAX_ERROR_BYTES
                body = await read_capped(response, response.aiter_raw(), cap, deadline, self._clock)
                parsed = load_json(body) if body is not None else None
                if status == 200:
                    return _Reply(parsed)
                failure = self._vendor.classify(status, response.headers, parsed)
                return _Refusal(failure, status, retry_after_seconds(response.headers, parsed))
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return _UNREACHABLE

    def _retry_delay(
        self, outcome: _Refusal | _Unreachable, attempt: int, deadline: float
    ) -> float | None:
        if isinstance(outcome, _Refusal) and outcome.failure.kind not in _RETRYABLE:
            return None
        return next_delay(
            self._policy,
            attempt=attempt,
            vendor_delay=outcome.vendor_delay if isinstance(outcome, _Refusal) else None,
            now=self._clock(),
            deadline=deadline,
            rng=self._rng,
        )

    def _give_up(self, outcome: _Refusal | _Unreachable, key: str) -> ReviewerError:
        if isinstance(outcome, _Unreachable):
            return self._failure("unreachable")
        if outcome.failure.kind == "key_rejected":
            self._rejected = _digest(key)
        return self._failure(outcome.failure.kind, status=outcome.status)

    def _failure(self, kind: FailureKind | _LocalKind, status: int | None = None) -> ReviewerError:
        """Log the failure (kind and status only) and build its fixed error."""
        extra: dict[str, object] = {"provider": self.id, "kind": kind}
        if status is not None:
            extra["status_code"] = status
        logger.warning("Model request failed", extra=extra)
        error_type, template = _ERRORS[kind]
        return error_type(self._copy(template, status=status), fixed_copy=True)

    def _copy(self, template: str, **values: object) -> str:
        return template.format(
            vendor=self._vendor.vendor,
            company=self._vendor.company,
            console=self._vendor.console,
            model=self._model,
            flag=self._vendor.model_flag,
            seconds=f"{self._timeout:.0f}",
            **values,
        )

    def _status(self, *, available: bool, detail: str) -> ProviderStatus:
        return ProviderStatus(id=self.id, name=self.name, available=available, detail=detail)


def _reason(outcome: _Refusal | _Unreachable) -> str:
    return str(outcome.status) if isinstance(outcome, _Refusal) else "connect"


def _digest(key: str) -> bytes:
    return hashlib.sha256(key.encode("utf-8")).digest()


def _validated[T: BaseModel](text: str, output_type: type[T], vendor: str) -> T | None:
    """The reply as `output_type`, or None. The model's text never reaches an error."""
    try:
        return validate_output(load_json(text), output_type, vendor)
    except (ProviderInvalidOutputError, RecursionError):
        return None
