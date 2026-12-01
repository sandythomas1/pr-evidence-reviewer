"""Ollama adapter: a model running on the person's own machine, through Ollama's HTTP API.

Where the PR's code goes (ADR 0004):
- The URL is fixed at startup by `--ollama-url` and checked once by `ollama_endpoint`. Nothing in a
  request can change it. Only http or https, a host and an optional port: no user name, password,
  path, query or fragment, no whitespace, control characters, backslashes or non-ASCII, and no port 0.
  The connect URL is rebuilt from the checked parts, so the check and httpx agree on the host.
- Loopback only (127.0.0.0/8, ::1, `localhost`) unless the person passes `--ollama-allow-remote`. The
  check is textual, with no DNS. `localhost` is trusted to the machine's own resolver.
- Clients are built with `trust_env=False` (no proxy from the environment) and no redirects.
- Any local process can listen on Ollama's port before Ollama does, read the PR's code and shape the
  reply. That comes with an unauthenticated local service; replies are still validated and every
  citation is checked against the checkout.

What the model sees (threat T2: evidence must never be cut silently):
- `POST /api/show` once per model, for the context length the model was trained on. The window is that
  length, at most 65536 tokens. If Ollama doesn't report it, the review is refused (CONTEXT_UNKNOWN)
  rather than guessed, because Ollama quietly shrinks a larger `num_ctx` to the model's own limit.
- Then one `POST /api/chat`: `stream`, `truncate` and `shift` false, `temperature` 0, the JSON Schema
  as `format`. `num_ctx` is an estimate, `ceil(bytes / 2) + 4096` rounded up to a power of two and
  kept within the window; a prompt whose estimate doesn't fit is refused before sending. `num_keep`
  covers the system prompt.
- The estimate is not a bound: some text costs a token per byte. The real control is the check after
  the reply. Ollama's token counts must leave 256 tokens of the window unused, and a missing or
  implausible count is replaced by its worst case (one token per UTF-8 byte), so a reply without
  counts is accepted only when the whole prompt would fit even at that rate.
- Chat-template and other special tokens (`<|...|>`, `<s>`, `[INST]`, `<start_of_turn>`, `<think>`,
  `<tool_call>` and similar) in the PR text get a zero-width space after the opening bracket, so they
  can't become real turn boundaries. Zero-width spaces already in that spot are escaped the same way
  (one more is added), so the change is exactly reversible. The system prompt is never rewritten.
  Strings in the reply are reversed the same way, so a quote of the PR text still matches the
  checkout when citations are checked.

What comes back:
- Raw bytes are capped (1 MiB for the model list, 4 MiB for model details, 2 MiB for a reply),
  transfer compression is refused, and a total deadline bounds a server that sends slowly, headers
  included (1.5 s for status, the review timeout for a review). JSON that is malformed or nested
  deeply enough to exhaust the parser counts as unreadable.
- The reply is validated against the requested schema. Nothing partial or unvalidated is returned.
- Usage counts are kept only when they are whole numbers between 0 and 10^9.

Status is a blocking call (it runs in a worker thread through `resolve_provider`). It runs the async
client in its own event loop under one deadline, so a server that drips its headers can't hold a
worker for longer than that.

Never logged or put in an error: the URL, the prompt, the PR text, a response body or a model name
from Ollama. Errors use fixed messages and carry no cause or context; the only log lines are the HTTP
status code of a failed request and the type of an unexpected status failure.
"""

import asyncio
import ipaddress
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import SplitResult, urlsplit

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from pr_evidence_reviewer.config import DEFAULT_OLLAMA_URL
from pr_evidence_reviewer.errors import (
    ProviderFailedError,
    ProviderInvalidOutputError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ReviewerError,
)
from pr_evidence_reviewer.llm.base import (
    ProviderStatus,
    StructuredRequest,
    StructuredResult,
    Usage,
    validate_output,
)

logger = logging.getLogger(__name__)

PROVIDER_ID = "ollama"
PROVIDER_NAME = "Ollama"
TAGS_PATH = "/api/tags"
SHOW_PATH = "/api/show"
CHAT_PATH = "/api/chat"
# The same values as the CLI adapters: local models are slow, and a reply is one JSON document.
DEFAULT_TIMEOUT_SECONDS = 300.0
MAX_REPLY_BYTES = 2 * 1024 * 1024
# Model details carry the licence text and the Modelfile as well as the model info.
MAX_SHOW_BYTES = 4 * 1024 * 1024
CONNECT_TIMEOUT_SECONDS = 5.0
STATUS_TIMEOUT_SECONDS = 1.0
# The whole status probe, headers included, however the bytes trickle in (threat T3).
STATUS_DEADLINE_SECONDS = 1.5
MAX_TAGS_BYTES = 1024 * 1024
MAX_LISTED_MODELS = 1000
MAX_LISTED_NAME_CHARS = 256
MAX_TOKEN_COUNT = 10**9
# Context window, in tokens (threat T2). `num_ctx` is estimated at two UTF-8 bytes per token, which
# fits typical code and prose but is not a bound: some text costs a token per byte. The check after
# the reply, against the real counts, is what keeps a cut prompt from being trusted.
MIN_CONTEXT_TOKENS = 8192
MAX_CONTEXT_TOKENS = 65536
REPLY_ROOM_TOKENS = 4096
CONTEXT_MARGIN_TOKENS = 256
# No transfer compression: a size cap counted after decompression can't stop a compression bomb.
IDENTITY_ENCODING = {"Accept-Encoding": "identity"}

# Startup settings. Fixed text: a URL can carry a password, so it is never quoted back.
BAD_URL = (
    "The Ollama URL must look like http://127.0.0.1:11434: http or https, a host and an optional "
    "port, with no user name, password, path, query or fragment."
)
NON_LOOPBACK = (
    "The Ollama URL points at another machine, and every review sends the pull request's code to "
    "Ollama. Use 127.0.0.1, localhost or ::1, or add --ollama-allow-remote if you mean to send it "
    "there."
)
BAD_MODEL = "The Ollama model name isn't valid. Use a name from `ollama list`, such as llama3.1:8b."

# Status and errors. {model} and {host} only ever come from the validated startup settings.
NO_MODEL = (
    "Ollama needs a model. Start the reviewer with --ollama-model <name>; `ollama list` shows the "
    "installed ones."
)
UNREACHABLE = "Ollama isn't running at the configured address. Start Ollama, then try again."
STATUS_TIMEOUT = "Ollama didn't answer in time. Check that it's running, then try again."
UNEXPECTED = (
    "Ollama answered in an unexpected way. Check --ollama-url and that Ollama is up to date."
)
MODEL_MISSING = (
    "The model {model} isn't installed in Ollama. Run `ollama pull {model}`, or choose another with "
    "--ollama-model."
)
READY_HERE = (
    "Runs on this computer with {model}. The pull request's code doesn't leave this computer."
)
READY_REMOTE = "Uses Ollama on {host} with {model}. Reviews send the pull request's code there."
CHAT_TIMEOUT = (
    "Ollama didn't finish within {seconds} seconds. A smaller model is faster. Try again."
)
CONNECTION_BROKE = "The connection to Ollama broke before it answered. Try again."
HTTP_ERROR = "Ollama returned an error (HTTP {status}). Try again, or try a smaller model."
OUTPUT_UNREADABLE = "Ollama returned a reply that couldn't be read. Try again."
MODEL_FORMAT = (
    "Ollama ({model}) returned a reply that didn't match the expected format. This model may not "
    "support structured output. Try a larger model or another one with --ollama-model."
)
TOO_LONG = "This review is too large for a local model's context. Try another provider."
CONTEXT_UNKNOWN = (
    "Ollama didn't say how much text {model} can read at once, so the review can't make sure no "
    "evidence is cut off. Update Ollama, or choose another model with --ollama-model."
)

# Special tokens (threat T1). Ollama renders the messages through the model's template and tokenizes
# the result with special tokens on, so these shapes in PR text would become real turn boundaries or
# control tokens. A zero-width space after the opening bracket keeps the text readable and stops it
# from matching any special token. A "site" is an opening bracket, any zero-width spaces already
# there, then a token shape; every site gains exactly one, and restoring removes exactly one.
BREAK = "\u200b"
_BAR_INNER = r"[^\n<>\[\]|\uff5c]{1,64}"
_ANGLE_NAMES = (
    r"s|bos|eos|BOS_TOKEN|EOS_TOKEN|sop|eop|think|tool_call|tool_response|seed:bos|seed:eos"
    r"|(?:start|end)_of_turn"
)
_ANGLE_TAIL = rf"(?:\|{_BAR_INNER}\||\uff5c{_BAR_INNER}\uff5c|/?(?:{_ANGLE_NAMES}))>"
_SQUARE_TAIL = (
    r"/?(?:INST|SYSTEM_PROMPT|AVAILABLE_TOOLS|TOOL_RESULTS|TOOL_CALLS|TOOL_CONTENT|THINK"
    r"|gMASK|sMASK)\]"
)
_TOKEN_SITE = re.compile(rf"(<)({BREAK}*)(?={_ANGLE_TAIL})|(\[)({BREAK}*)(?={_SQUARE_TAIL})")

_SCHEMES = frozenset({"http", "https"})
# Characters that would smuggle credentials, a query, a fragment or another host past the parser.
_FORBIDDEN_URL_CHARACTERS = frozenset("@?#\\")
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")
_TIMESTAMP: TypeAdapter[datetime] = TypeAdapter(datetime)

Clock = Callable[[], float]


class OllamaSettingsError(ValueError):
    """The Ollama startup settings are unusable. The message is fixed and never quotes the URL."""


@dataclass(frozen=True)
class OllamaEndpoint:
    url: httpx.URL
    model: str | None
    remote: bool

    @property
    def host(self) -> str:
        """The host for messages. Validated at startup, so it holds no user name or password."""
        host = self.url.host
        return f"[{host}]" if ":" in host else host

    @property
    def encrypted(self) -> bool:
        return self.url.scheme == "https"


class InstalledModel(BaseModel, frozen=True):
    name: str
    size_bytes: int | None = None
    modified_at: datetime | None = None


def ollama_endpoint(raw_url: str, model: str | None, *, allow_remote: bool) -> OllamaEndpoint:
    """Validate the startup settings once. Raises OllamaSettingsError with a fixed message."""
    url = _base_url(raw_url)
    remote = not _is_loopback(url.host)
    if remote and not allow_remote:
        raise OllamaSettingsError(NON_LOOPBACK)
    if model is not None and not _MODEL_NAME.fullmatch(model):
        raise OllamaSettingsError(BAD_MODEL)
    return OllamaEndpoint(url=url, model=model, remote=remote)


def neutralise_template_tokens(text: str) -> str:
    """Add one zero-width space after the opening bracket of every special-token site."""

    def escape(match: re.Match[str]) -> str:
        bracket, run = _site(match)
        return bracket + BREAK + run

    return _TOKEN_SITE.sub(escape, text)


def restore_template_tokens(text: str) -> str:
    """Exactly undo `neutralise_template_tokens`, so a quote the model copies matches the source."""

    def unescape(match: re.Match[str]) -> str:
        bracket, run = _site(match)
        return bracket + run[1:]

    return _TOKEN_SITE.sub(unescape, text)


def _site(match: re.Match[str]) -> tuple[str, str]:
    if match.group(1) is not None:
        return match.group(1), match.group(2)
    return match.group(3), match.group(4)


def context_window(needed: int, window: int) -> int:
    """The `num_ctx` for an estimated `needed` tokens in a model `window`, or TOO_LONG.

    `needed` rounded up to a power of two, at least 8192, never more than the window.
    """
    if needed > window:
        raise ProviderFailedError(TOO_LONG)
    return min(window, max(MIN_CONTEXT_TOKENS, 1 << (needed - 1).bit_length()))


@dataclass(frozen=True)
class _Prompt:
    """What is sent, with its sizes. Only the untrusted part is rewritten."""

    system: str
    user: str
    schema: dict[str, Any]
    needed_tokens: int
    worst_case_tokens: int

    @classmethod
    def of[T: BaseModel](cls, request: StructuredRequest[T]) -> "_Prompt":
        user = neutralise_template_tokens(request.user_content)
        system_bytes = _utf8_size(request.system_prompt)
        prompt_bytes = system_bytes + _utf8_size(user)
        estimate_bytes = prompt_bytes + _utf8_size(request.json_schema_text())
        return cls(
            system=request.system_prompt,
            user=user,
            schema=request.json_schema(),
            needed_tokens=-(-estimate_bytes // 2) + REPLY_ROOM_TOKENS,
            worst_case_tokens=prompt_bytes,
        )

    @property
    def system_size(self) -> int:
        return _utf8_size(self.system)


class OllamaProvider:
    id = PROVIDER_ID
    name = PROVIDER_NAME

    def __init__(
        self,
        base_url: str = DEFAULT_OLLAMA_URL,
        model: str | None = None,
        *,
        allow_remote: bool = False,
        async_transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        status_deadline: float = STATUS_DEADLINE_SECONDS,
        clock: Clock = time.monotonic,
    ) -> None:
        # Fixed here, once. Nothing in a request can change where the PR's code is sent.
        self._endpoint = ollama_endpoint(base_url, model, allow_remote=allow_remote)
        self._transport = async_transport
        self._timeout = timeout
        self._status_deadline = status_deadline
        self._clock = clock
        # The context window per model, from /api/show. A model's trained length doesn't change.
        self._windows: dict[str, int] = {}

    @property
    def model(self) -> str | None:
        return self._endpoint.model

    def status(self) -> ProviderStatus:
        """One short GET /api/tags when a model is set, none otherwise. Blocks for at most ~1.5 s."""
        model = self._endpoint.model
        if model is None:
            return self._status(available=False, detail=NO_MODEL)
        try:
            installed = self.installed_models()
        except ReviewerError as error:
            detail = error.message
        except Exception as error:
            logger.warning("Ollama status check failed", extra={"error_type": type(error).__name__})
            detail = UNEXPECTED
        else:
            if not _is_installed(model, {entry.name for entry in installed}):
                detail = MODEL_MISSING.format(model=model)
            elif self._endpoint.remote:
                return self._ready(READY_REMOTE.format(host=self._endpoint.host, model=model))
            else:
                return self._ready(READY_HERE.format(model=model))
        return self._status(available=False, detail=detail)

    def installed_models(self) -> list[InstalledModel]:
        """The models Ollama has installed, sorted by name. Blocking, so never call it on the loop.

        Raises ProviderUnavailableError when Ollama can't be reached or answers oddly, and
        ProviderTimeoutError when it doesn't answer in time. Messages are fixed.
        """
        try:
            body = _run_blocking(self._get_tags)
        except (TimeoutError, httpx.TimeoutException, _DeadlinePassedError):
            failure: ReviewerError = ProviderTimeoutError(STATUS_TIMEOUT)
        except httpx.ConnectError:
            failure = ProviderUnavailableError(UNREACHABLE)
        except (httpx.TransportError, httpx.StreamError):
            failure = ProviderUnavailableError(UNEXPECTED)
        else:
            return _parse_models(body)
        raise failure from None

    async def complete_structured[T: BaseModel](
        self, request: StructuredRequest[T]
    ) -> StructuredResult[T]:
        model = self._endpoint.model
        if model is None:
            raise ProviderUnavailableError(NO_MODEL)
        prompt = _Prompt.of(request)
        if prompt.needed_tokens > MAX_CONTEXT_TOKENS:
            raise ProviderFailedError(TOO_LONG)
        raw, num_ctx = await self._review(prompt, model)
        return self._parse_chat(raw, request.output_type, model, num_ctx, prompt)

    def _async_client(self, timeout: httpx.Timeout) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._endpoint.url,
            transport=self._transport,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            headers=IDENTITY_ENCODING,
        )

    def _status_client(self) -> httpx.AsyncClient:
        return self._async_client(httpx.Timeout(STATUS_TIMEOUT_SECONDS))

    def _review_client(self) -> httpx.AsyncClient:
        return self._async_client(httpx.Timeout(self._timeout, connect=CONNECT_TIMEOUT_SECONDS))

    async def _get_tags(self) -> object:
        async with asyncio.timeout(self._status_deadline):
            deadline = self._clock() + self._status_deadline
            async with (
                self._status_client() as client,
                client.stream("GET", TAGS_PATH) as response,
            ):
                if response.status_code != 200:
                    _log_http_error(response)
                    raise ProviderUnavailableError(UNEXPECTED)
                raw = await _read_capped(
                    response, response.aiter_raw(), MAX_TAGS_BYTES, deadline, self._clock
                )
        parsed = _load_json(raw) if raw is not None else None
        if parsed is None:
            raise ProviderUnavailableError(UNEXPECTED)
        return parsed

    async def _review(self, prompt: _Prompt, model: str) -> tuple[bytes, int]:
        try:
            async with asyncio.timeout(self._timeout):
                result = await self._exchange(prompt, model)
        except (TimeoutError, httpx.TimeoutException, _DeadlinePassedError):
            failure: ReviewerError = ProviderTimeoutError(
                CHAT_TIMEOUT.format(seconds=f"{self._timeout:.0f}")
            )
        except httpx.ConnectError:
            failure = ProviderUnavailableError(UNREACHABLE)
        except (httpx.TransportError, httpx.StreamError):
            failure = ProviderFailedError(CONNECTION_BROKE)
        else:
            return result
        raise failure from None

    async def _exchange(self, prompt: _Prompt, model: str) -> tuple[bytes, int]:
        deadline = self._clock() + self._timeout
        async with self._review_client() as client:
            window = await self._window(client, model, deadline)
            num_ctx = context_window(prompt.needed_tokens, window)
            body = _chat_body(prompt, model, num_ctx)
            raw = await self._post(client, CHAT_PATH, body, MAX_REPLY_BYTES, deadline, model)
        if raw is None:
            raise ProviderInvalidOutputError(OUTPUT_UNREADABLE)
        return raw, num_ctx

    async def _window(self, client: httpx.AsyncClient, model: str, deadline: float) -> int:
        """The usable context window: the model's trained length, at most MAX_CONTEXT_TOKENS."""
        cached = self._windows.get(model)
        if cached is not None:
            return cached
        raw = await self._post(client, SHOW_PATH, {"model": model}, MAX_SHOW_BYTES, deadline, model)
        length = _context_length(_load_json(raw) if raw is not None else None)
        if length is None:
            raise ProviderFailedError(CONTEXT_UNKNOWN.format(model=model))
        window = min(MAX_CONTEXT_TOKENS, length)
        self._windows[model] = window
        return window

    async def _post(
        self,
        client: httpx.AsyncClient,
        path: str,
        body: dict[str, Any],
        max_bytes: int,
        deadline: float,
        model: str,
    ) -> bytes | None:
        # Serialised here with ASCII escapes, so text with a lone surrogate still encodes.
        content = json.dumps(body).encode("ascii")
        headers = {"Content-Type": "application/json"}
        async with client.stream("POST", path, content=content, headers=headers) as response:
            if response.status_code != 200:
                _log_http_error(response)
                if response.status_code == 404:
                    raise ProviderUnavailableError(MODEL_MISSING.format(model=model))
                raise ProviderFailedError(HTTP_ERROR.format(status=response.status_code))
            return await _read_capped(
                response, response.aiter_raw(), max_bytes, deadline, self._clock
            )

    def _parse_chat[T: BaseModel](
        self, raw: bytes, output_type: type[T], model: str, num_ctx: int, prompt: _Prompt
    ) -> StructuredResult[T]:
        envelope = _load_json(raw)
        message = envelope.get("message") if isinstance(envelope, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(envelope, dict) or not isinstance(content, str):
            raise ProviderInvalidOutputError(OUTPUT_UNREADABLE)
        usage = Usage(
            input_tokens=_token_count(envelope.get("prompt_eval_count")),
            output_tokens=_token_count(envelope.get("eval_count")),
        )
        # Ollama cuts a prompt that overflows the window, and the cut can take evidence with it. A
        # reply that reached the edge is not trusted; an unknown count counts at its worst (T2).
        prompt_tokens = usage.input_tokens
        reply_tokens = usage.output_tokens
        used = (prompt.worst_case_tokens if prompt_tokens is None else prompt_tokens) + (
            _utf8_size(content) if reply_tokens is None else reply_tokens
        )
        if used >= num_ctx - CONTEXT_MARGIN_TOKENS:
            raise ProviderFailedError(TOO_LONG)
        output = self._validated(content, output_type)
        if output is None:
            raise ProviderInvalidOutputError(MODEL_FORMAT.format(model=model))
        return StructuredResult(output=output, provider=self.id, model=model, usage=usage)

    def _validated[T: BaseModel](self, content: str, output_type: type[T]) -> T | None:
        """The reply as `output_type`, or None. The model's text never reaches an error."""
        try:
            return validate_output(_restore_strings(_load_json(content)), output_type, self.name)
        except (ProviderInvalidOutputError, RecursionError):
            return None

    def _ready(self, detail: str) -> ProviderStatus:
        return self._status(available=True, detail=detail)

    def _status(self, *, available: bool, detail: str) -> ProviderStatus:
        return ProviderStatus(id=self.id, name=self.name, available=available, detail=detail)


class _DeadlinePassedError(Exception):
    """The total deadline passed while the body was still arriving."""


def _run_blocking[R](make: Callable[[], Coroutine[Any, Any, R]]) -> R:
    """Run a coroutine to completion from sync code, in its own event loop.

    Status runs in a worker thread, where no loop is running. Should it ever be called from a
    coroutine, it runs on a separate thread instead of nesting loops; that still blocks the caller,
    but only until the probe's own deadline.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(make())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(make())).result()


def _chat_body(prompt: _Prompt, model: str, num_ctx: int) -> dict[str, Any]:
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt.system},
            {"role": "user", "content": prompt.user},
        ],
        "format": prompt.schema,
        "stream": False,
        # Ask Ollama to fail instead of cutting the prompt or shifting the window, where it can.
        "truncate": False,
        "shift": False,
        "options": {
            "temperature": 0,
            "num_ctx": num_ctx,
            # If Ollama has to cut the prompt anyway, it cuts evidence, never the instructions.
            "num_keep": min(prompt.system_size, num_ctx - REPLY_ROOM_TOKENS),
        },
    }


def _context_length(details: object) -> int | None:
    """`model_info["<general.architecture>.context_length"]` from /api/show, if it's plausible."""
    info = details.get("model_info") if isinstance(details, dict) else None
    architecture = info.get("general.architecture") if isinstance(info, dict) else None
    if not isinstance(info, dict) or not isinstance(architecture, str):
        return None
    length = _token_count(info.get(f"{architecture}.context_length"))
    return length if length else None


def _log_http_error(response: httpx.Response) -> None:
    """The status code only: never the URL, the body or anything from the request."""
    logger.warning("Ollama request failed", extra={"status_code": response.status_code})


def _is_installed(model: str, names: set[str]) -> bool:
    """Ollama treats a name without a tag as `:latest`."""
    return model in names or (":" not in model and f"{model}:latest" in names)


async def _read_capped(
    response: httpx.Response,
    chunks: AsyncIterator[bytes],
    max_bytes: int,
    deadline: float,
    clock: Clock,
) -> bytes | None:
    """The raw body, or None when it's compressed or over `max_bytes`. Stops reading at the cap.

    Chunks are taken as they arrive (no re-chunking), so the deadline is checked on every read.
    """
    if not _plain_body(response, max_bytes):
        return None
    body = bytearray()
    async for chunk in chunks:
        if clock() > deadline:
            raise _DeadlinePassedError
        body += chunk
        if len(body) > max_bytes:
            return None
    return bytes(body)


def _plain_body(response: httpx.Response, max_bytes: int) -> bool:
    """No transfer compression at all (`identity, gzip` included), and no declared length over the cap."""
    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
        return False
    declared = response.headers.get("content-length", "")
    return not (declared.isdigit() and int(declared) > max_bytes)


def _load_json(raw: str | bytes) -> object | None:
    """Parsed JSON, or None (JSON null too: no caller accepts it). Deep nesting can exhaust the
    parser's recursion, so RecursionError counts as unreadable as well (threat T5)."""
    try:
        parsed: object = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return parsed


def _utf8_size(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))


def _restore_strings(value: object) -> object:
    if isinstance(value, str):
        return restore_template_tokens(value)
    if isinstance(value, list):
        return [_restore_strings(item) for item in value]
    if isinstance(value, dict):
        return {key: _restore_strings(item) for key, item in value.items()}
    return value


def _parse_models(body: object) -> list[InstalledModel]:
    """Keep only well-formed entries. Ollama's own field names: name, size, modified_at."""
    entries = body.get("models") if isinstance(body, dict) else None
    if not isinstance(entries, list):
        raise ProviderUnavailableError(UNEXPECTED)
    models = [model for entry in entries if (model := _parse_model(entry)) is not None]
    return sorted(models, key=lambda model: model.name)[:MAX_LISTED_MODELS]


def _parse_model(entry: object) -> InstalledModel | None:
    if not isinstance(entry, dict):
        return None
    name = entry.get("name")
    if not isinstance(name, str) or not 0 < len(name) <= MAX_LISTED_NAME_CHARS:
        return None
    return InstalledModel(
        name=name,
        size_bytes=_count_or_none(entry.get("size")),
        modified_at=_timestamp_or_none(entry.get("modified_at")),
    )


def _count_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _token_count(value: object) -> int | None:
    count = _count_or_none(value)
    return count if count is not None and count <= MAX_TOKEN_COUNT else None


def _timestamp_or_none(value: object) -> datetime | None:
    """Ollama sends RFC 3339 with nanoseconds; pydantic keeps the microseconds."""
    if not isinstance(value, str):
        return None
    try:
        return _TIMESTAMP.validate_python(value)
    except ValidationError:
        return None


def _base_url(raw: str) -> httpx.URL:
    """The connect URL, rebuilt from the validated parts so both parsers agree (threat T4).

    Every refusal is raised outside an except block, so no parser error rides along as context.
    """
    parts = _split(raw) if _plain_ascii(raw) and not _FORBIDDEN_URL_CHARACTERS & set(raw) else None
    if parts is None:
        raise OllamaSettingsError(BAD_URL)
    scheme, host, port = parts
    url = _build_url(scheme, host, port)
    if url is None or url.host != host:
        raise OllamaSettingsError(BAD_URL)
    return url


def _split(raw: str) -> tuple[str, str, int | None] | None:
    """Scheme, normalised host and port, or None when any part is unusable."""
    try:
        parts: SplitResult = urlsplit(raw)
        port = parts.port  # Raises for a port that isn't a number in range.
    except ValueError:
        return None
    host = (parts.hostname or "").removesuffix(".")
    if (
        parts.scheme not in _SCHEMES
        or not host
        or host.endswith(".")
        or parts.path not in {"", "/"}
        or port == 0
    ):
        return None
    return parts.scheme, host, port


def _build_url(scheme: str, host: str, port: int | None) -> httpx.URL | None:
    try:
        return httpx.URL(scheme=scheme, host=host, port=port)
    except httpx.InvalidURL:
        return None


def _plain_ascii(text: str) -> bool:
    """Printable ASCII with no spaces. urlsplit quietly drops tabs and newlines, so check first."""
    return bool(text) and all("!" <= character <= "~" for character in text)


def _is_loopback(host: str) -> bool:
    """A textual check with no DNS: a name could resolve somewhere else by the time we connect.

    `host` is already lower-case with no trailing dot.
    """
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if address.is_loopback:
        return True
    # Older 3.12 patch releases don't treat ::ffff:127.0.0.1 as loopback.
    mapped = address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) else None
    return mapped is not None and mapped.is_loopback
