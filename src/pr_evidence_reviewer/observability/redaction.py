"""Masks token and key shapes, and secrets registered at runtime, before text reaches a log line.

Every pattern only spans characters that can't end a JSON string (no quotes, no backslashes), so
masking a serialized JSON line never breaks it. A masked secret becomes `[REDACTED:<kind>]`; no part
of the secret is kept.
"""

import re
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

MIN_SECRET_LENGTH = 12

# A key starts after anything but a letter or digit, so prose like "risk-…" or "task-…" never starts a
# match. It also starts right after a written escape (`\n`, `\t`, `\r`, `\x0b`, `\u00e9` in a repr) or a
# URL-encoded byte (`%3D`, `%20`), whose last character is a letter or digit.
_START = (
    r"(?:(?<![A-Za-z0-9])|(?<=\\[ntr])|(?<=\\x[0-9A-Fa-f]{2})|(?<=\\u[0-9A-Fa-f]{4})"
    r"|(?<=\\U[0-9A-Fa-f]{8})|(?<=%[0-9A-Fa-f]{2}))"
)

# A credential header name, then whatever joins it to its value, in any of the forms a header turns
# up in a log line:
#   `Authorization: Bearer x`, `'Authorization': 'token x'`, `"authorization": ["Basic x"]`,
#   `(b'authorization', b'Basic x')`, `Authorization%3A%20Bearer%20x`, `x-api-key: x`, and the
#   JSON-escaped `\"authorization\": \"…\"`.
_HEADER_NAME = r"(?:authorization|(?:x-goog-|x-)?api[-_]key)"
_SPACE = r"(?:\s|%20|\+)"
_HEADER_PREFIX = (
    _HEADER_NAME
    + r"(?:\\?[\"']?\s*(?:[:=]|%3A|%3D)|\\?[\"']\s*,)"  # `name:`, `"name":`, `name%3A`, `'name',`
    + _SPACE
    # Then an optional list bracket and opening (bytes) quote. Possessive, so text that's already
    # masked can't be re-matched by skipping them.
    + r"*+(?:\[(?!REDACTED)\s*)?+(?:b?\\?[\"'])?+"
)


@dataclass(frozen=True)
class _Pattern:
    kind: str
    regex: re.Pattern[str]
    group: int = 0  # the part of the match that holds the secret


_PATTERNS: tuple[_Pattern, ...] = (
    _Pattern("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    _Pattern("github_token", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    # `sk-ant-` never occurs in prose, so it needs no start guard: it is masked even when glued to a
    # word (`key1sk-ant-…`).
    _Pattern("anthropic_key", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")),
    # Covers legacy `sk-…` keys and the newer `sk-proj-…` / `sk-svcacct-…` shapes.
    _Pattern("openai_key", re.compile(_START + r"sk-[A-Za-z0-9_-]{20,}")),
    _Pattern("google_key", re.compile(r"AIza[0-9A-Za-z_-]{30,}")),
    # A Digest value is a list of quoted parameters; mask all of them, up to the quote that closes
    # the whole value (or the end of the line). Already-masked text is left as it is.
    _Pattern(
        "authorization",
        re.compile(
            _HEADER_PREFIX
            + r"digest"
            + _SPACE
            + r"+(?!\[REDACTED)((?:=\\?[\"'][^\"'\\\r\n]*\\?[\"']|[^\r\n\"'\\])+)",
            re.IGNORECASE,
        ),
        group=1,
    ),
    # Every other credential: the scheme word stays, the credential is masked.
    _Pattern(
        "authorization",
        re.compile(
            _HEADER_PREFIX
            + r"(?:(?:bearer|token|basic)"
            + _SPACE
            + r"+)?+"
            + r"(?!digest\b)([^\s\"'\\,;{}\[\]]+)",
            re.IGNORECASE,
        ),
        group=1,
    ),
    # Secrets in URL parameters, e.g. codeload's `?token=…` (threat T3) or an OAuth fragment.
    _Pattern(
        "url_token",
        re.compile(
            r"[?&#](?:access_token|token|api_key|apikey|key|client_secret|signature|sig)="
            r"([^&#\s\"'\\\[\]]+)",
            re.IGNORECASE,
        ),
        group=1,
    ),
)


class SecretRegistry:
    """Exact secret values known at runtime (a loaded API key, the token read from gh).

    Thread-safe: writers swap in a new tuple under a lock, readers take the current one.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._secrets: tuple[str, ...] = ()

    def register(self, value: str) -> None:
        """Mask every later occurrence of `value`. Short values are refused: they'd mask ordinary
        text everywhere."""
        if len(value) < MIN_SECRET_LENGTH:
            raise ValueError(
                f"Secret value is too short to register (minimum {MIN_SECRET_LENGTH} characters)."
            )
        with self._lock:
            if value in self._secrets:
                return
            self._secrets = tuple(sorted((*self._secrets, value), key=len, reverse=True))

    def secrets(self) -> tuple[str, ...]:
        """Registered values, longest first."""
        return self._secrets


_default_registry = SecretRegistry()


def register_secret(value: str) -> None:
    """Register a secret with the process-wide registry every log line is masked with."""
    _default_registry.register(value)


def redact(text: str, registry: SecretRegistry | None = None) -> str:
    """Return `text` with every registered secret and every known token or key shape masked."""
    if not text:
        return text
    spans = list(_secret_spans(text, (registry or _default_registry).secrets()))
    spans.extend(_pattern_spans(text))
    if not spans:
        return text
    return _mask(text, _merge(spans))


def _secret_spans(text: str, secrets: Iterable[str]) -> Iterator[tuple[int, int, str]]:
    for secret in secrets:
        start = text.find(secret)
        while start != -1:
            yield start, start + len(secret), "secret"
            start = text.find(secret, start + 1)


def _pattern_spans(text: str) -> Iterator[tuple[int, int, str]]:
    for pattern in _PATTERNS:
        for match in pattern.regex.finditer(text):
            yield match.start(pattern.group), match.end(pattern.group), pattern.kind


def _merge(spans: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """Union overlapping spans so a secret split across two matches is masked whole. The kind of
    the earliest-starting span is kept (registered secrets win ties: they're listed first)."""
    merged: list[tuple[int, int, str]] = []
    for start, end, kind in sorted(spans, key=lambda span: span[0]):
        if merged and start < merged[-1][1]:
            last_start, last_end, last_kind = merged[-1]
            merged[-1] = (last_start, max(last_end, end), last_kind)
        else:
            merged.append((start, end, kind))
    return merged


def _mask(text: str, spans: list[tuple[int, int, str]]) -> str:
    parts: list[str] = []
    position = 0
    for start, end, kind in spans:
        parts.append(text[position:start])
        parts.append(f"[REDACTED:{kind}]")
        position = end
    parts.append(text[position:])
    return "".join(parts)
