"""One JSON line per log record, with the review id attached and every rendered string redacted.

Redaction sits in the formatter of the only root handler, so it covers every logger: ours, uvicorn's,
and third-party ones. If anything goes wrong while rendering a record, a fixed line is written instead
of the record (fail closed), and logging never raises into the app.
"""

import json
import logging
import math
import sys
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from types import TracebackType
from typing import TextIO, override

from pr_evidence_reviewer.observability.context import current_review_id
from pr_evidence_reviewer.observability.redaction import SecretRegistry, redact

DROPPED_MESSAGE = "log record dropped: redaction failed"
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")
CRASH_LOGGER = "pr_evidence_reviewer.crash"
QUIET_HTTP_LOGGERS = ("httpx", "httpcore")

# Attributes every LogRecord has; anything else on a record came from `extra=`. uvicorn's
# `color_message` is the message again with terminal colour codes, so it's left out too.
_RECORD_ATTRIBUTES = frozenset(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {
    "message",
    "asctime",
    "color_message",
}
_MAX_DEPTH = 6


class JsonFormatter(logging.Formatter):
    """Renders a record as one JSON object: ts, level, logger, message, review_id, extras, exc, stack."""

    def __init__(self, registry: SecretRegistry | None = None) -> None:
        super().__init__()
        self._registry = registry

    @override
    def format(self, record: logging.LogRecord) -> str:
        try:
            return self._render(record)
        except Exception:
            return _dropped_line()

    def _render(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": _timestamp(record.created),
            "level": record.levelname,
            "logger": record.name,
            "message": self._redact(record.getMessage()),
            "review_id": current_review_id(),
        }
        for key, value in vars(record).items():
            if key not in _RECORD_ATTRIBUTES and key not in payload:
                payload[key] = self._clean(value)
        # Rendered here rather than cached on the record, so no other handler can pick up raw text.
        if record.exc_info:
            payload["exc"] = self._redact(self.formatException(record.exc_info))
        elif record.exc_text:
            payload["exc"] = self._redact(record.exc_text)
        if record.stack_info:
            payload["stack"] = self._redact(self.formatStack(record.stack_info))

        line = json.dumps(payload, allow_nan=False)
        # Belt and braces: mask the finished line too. Patterns never span quotes or backslashes, but
        # a registered secret could, so a line that no longer parses is dropped.
        masked = self._redact(line)
        if masked != line:
            json.loads(masked)
        return masked

    def _redact(self, text: str) -> str:
        return redact(text, self._registry)

    def _clean(self, value: object, depth: int = 0) -> object:
        """A JSON-ready copy of an extra value with every string in it redacted."""
        if value is None or isinstance(value, bool | int):
            return value
        if isinstance(value, float):
            return value if math.isfinite(value) else str(value)
        if isinstance(value, str):
            return self._redact(value)
        if depth < _MAX_DEPTH and isinstance(value, Mapping):
            return {self._redact(str(k)): self._clean(v, depth + 1) for k, v in value.items()}
        if depth < _MAX_DEPTH and isinstance(value, list | tuple | set | frozenset):
            return [self._clean(item, depth + 1) for item in value]
        return self._redact(str(value))


class _JsonStreamHandler(logging.StreamHandler[TextIO]):
    @override
    def handleError(self, record: logging.LogRecord) -> None:
        """The default prints the raw message and args to stderr, which could hold a secret.
        A stream that can't be written to can't report its own failure either, so stay quiet."""


def quiet_http_loggers() -> None:
    """httpx logs every request URL at INFO, and a repository download URL carries a short-lived
    token (threat T3) while any request URL names the repository. Keep the HTTP client loggers at
    WARNING whatever the root level is."""
    for name in QUIET_HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def configure_logging(level: int | str = "INFO", stream: TextIO | None = None) -> None:
    """Send every log record, uvicorn's included, through one JSON handler on stderr (or `stream`).

    Warnings and uncaught exceptions (main thread and other threads) are logged too, so their text is
    redacted like any other line. Safe to call more than once: each call replaces the root handlers
    rather than adding to them, and installs the same hooks again.
    """
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    handler = _JsonStreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)
    for name in UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    logging.captureWarnings(True)
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_uncaught_in_thread


def _log_uncaught(
    exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None
) -> None:
    """Uncaught exceptions would otherwise print raw to stderr. Ctrl+C keeps its usual output."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    logging.getLogger(CRASH_LOGGER).critical("Uncaught error", exc_info=(exc_type, exc, tb))


def _log_uncaught_in_thread(args: threading.ExceptHookArgs) -> None:
    if args.exc_value is None or issubclass(args.exc_type, SystemExit):
        return
    logging.getLogger(CRASH_LOGGER).critical(
        "Uncaught error in a background thread",
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        extra={"thread_name": args.thread.name if args.thread else None},
    )


def _timestamp(created: float) -> str:
    stamp = datetime.fromtimestamp(created, tz=UTC).isoformat(timespec="milliseconds")
    return stamp.replace("+00:00", "Z")


def _dropped_line() -> str:
    return json.dumps(
        {
            "ts": _timestamp(datetime.now(tz=UTC).timestamp()),
            "level": "ERROR",
            "logger": __name__,
            "message": DROPPED_MESSAGE,
            "review_id": current_review_id(),
        }
    )
