"""JSON log lines: one object per record, a review id on each, and nothing secret in any field."""

import io
import json
import logging
import sys
import threading
import warnings
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest

from pr_evidence_reviewer.observability import logging as log_setup
from pr_evidence_reviewer.observability.context import review_context
from pr_evidence_reviewer.observability.logging import (
    DROPPED_MESSAGE,
    UVICORN_LOGGERS,
    JsonFormatter,
    configure_logging,
)
from pr_evidence_reviewer.observability.redaction import SecretRegistry
from tests.observability.test_redaction import BODY, KEY_SHAPES

AUTH_HEADER = "Authorization: Bearer opaque.jwt-value_99"


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """configure_logging changes process-wide loggers; put them back after each test."""
    names = ["", *UVICORN_LOGGERS]
    saved = {
        name: (
            list(logging.getLogger(name).handlers),
            logging.getLogger(name).level,
            logging.getLogger(name).propagate,
        )
        for name in names
    }
    hooks = (sys.excepthook, threading.excepthook, warnings.showwarning)
    yield
    logging.captureWarnings(False)
    sys.excepthook, threading.excepthook, warnings.showwarning = hooks
    for name, (handlers, level, propagate) in saved.items():
        logger = logging.getLogger(name)
        logger.handlers = handlers
        logger.setLevel(level)
        logger.propagate = propagate


@pytest.fixture
def stream() -> io.StringIO:
    out = io.StringIO()
    configure_logging("DEBUG", stream=out)
    return out


def lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def only_line(stream: io.StringIO) -> dict[str, Any]:
    [line] = lines(stream)
    return line


def test_each_record_is_one_json_line_with_the_core_fields(stream: io.StringIO) -> None:
    logging.getLogger("prev.test").info("Checkout fetched")

    line = only_line(stream)
    assert line["level"] == "INFO"
    assert line["logger"] == "prev.test"
    assert line["message"] == "Checkout fetched"
    assert line["review_id"] is None
    stamp = datetime.fromisoformat(line["ts"])
    assert stamp.utcoffset() is not None
    assert stamp.utcoffset().total_seconds() == 0  # type: ignore[union-attr]


def test_lines_written_inside_a_review_carry_its_id(stream: io.StringIO) -> None:
    with review_context("review-1234"):
        logging.getLogger("prev.test").info("inside")
    logging.getLogger("prev.test").info("outside")

    inside, outside = lines(stream)
    assert inside["review_id"] == "review-1234"
    assert outside["review_id"] is None


def test_extra_fields_become_json_fields(stream: io.StringIO) -> None:
    logging.getLogger("prev.test").info(
        "Checkout fetched",
        extra={"event": "checkout_miss", "bytes": 12, "capped": False, "skipped": {"binary": 2}},
    )

    line = only_line(stream)
    assert line["event"] == "checkout_miss"
    assert line["bytes"] == 12
    assert line["capped"] is False
    assert line["skipped"] == {"binary": 2}
    assert "color_message" not in line


def test_a_multiline_message_stays_on_one_line(stream: io.StringIO) -> None:
    logging.getLogger("prev.test").info("first\nsecond")

    assert only_line(stream)["message"] == "first\nsecond"


@pytest.mark.parametrize("secret", [*KEY_SHAPES, AUTH_HEADER])
def test_secrets_in_formatted_args_are_masked(stream: io.StringIO, secret: str) -> None:
    logging.getLogger("prev.test").warning("request failed: %s", secret)

    assert_clean(stream, secret)
    assert only_line(stream)["message"].startswith("request failed: ")


@pytest.mark.parametrize("secret", [*KEY_SHAPES, AUTH_HEADER])
def test_secrets_in_exception_text_are_masked(stream: io.StringIO, secret: str) -> None:
    try:
        raise RuntimeError(f"upstream said {secret}")
    except RuntimeError:
        logging.getLogger("prev.test").exception("Unhandled error")

    line = only_line(stream)
    assert "RuntimeError: upstream said " in line["exc"]
    assert "[REDACTED:" in line["exc"]
    assert "Traceback" in line["exc"]
    assert_clean(stream, secret)


@pytest.mark.parametrize("secret", [*KEY_SHAPES, AUTH_HEADER])
def test_secrets_in_extra_fields_are_masked_at_any_depth(stream: io.StringIO, secret: str) -> None:
    logging.getLogger("prev.test").info(
        "nested",
        extra={
            "detail": secret,
            "headers": {"x": [secret, {"deeper": secret}], secret: "as a key"},
            "items": (secret,),
            "obj": Leaky(secret),
        },
    )

    assert_clean(stream, secret)
    assert only_line(stream)["detail"].startswith(
        "Authorization: Bearer [REDACTED" if secret == AUTH_HEADER else "[REDACTED"
    )


def test_stack_info_is_included(stream: io.StringIO) -> None:
    logging.getLogger("prev.test").info("where", stack_info=True)

    assert "Stack (most recent call last)" in only_line(stream)["stack"]


def test_secrets_in_stack_info_are_masked() -> None:
    record = make_record("where", ())
    record.stack_info = f'Stack (most recent call last):\n  File "x.py", line 1, in {KEY_SHAPES[0]}'

    output = JsonFormatter(registry=SecretRegistry()).format(record)

    assert KEY_SHAPES[0] not in output
    assert "[REDACTED:github_token]" in json.loads(output)["stack"]


def test_a_registered_secret_is_masked() -> None:
    registry = SecretRegistry()
    registry.register("plain-opaque-secret-value")
    record = make_record("loaded %s", ("plain-opaque-secret-value",))

    line = json.loads(JsonFormatter(registry=registry).format(record))

    assert line["message"] == "loaded [REDACTED:secret]"


def test_redaction_failure_writes_a_fixed_line_instead_of_the_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: Any, **__: Any) -> str:
        raise RuntimeError("redaction bug")

    monkeypatch.setattr(log_setup, "redact", broken)
    record = make_record("token %s", (KEY_SHAPES[0],))

    output = JsonFormatter().format(record)

    line = json.loads(output)
    assert line["level"] == "ERROR"
    assert line["message"] == DROPPED_MESSAGE
    assert KEY_SHAPES[0] not in output
    assert "token" not in output


def test_a_record_whose_args_dont_fit_is_dropped_safely() -> None:
    output = JsonFormatter().format(make_record("count %d", (KEY_SHAPES[0],)))

    assert json.loads(output)["message"] == DROPPED_MESSAGE
    assert KEY_SHAPES[0] not in output


def test_a_line_that_masking_would_break_is_dropped() -> None:
    registry = SecretRegistry()
    registry.register('"level": "INFO"')  # only matches the serialized line, across JSON syntax

    output = JsonFormatter(registry=registry).format(make_record("hello", ()))

    assert json.loads(output)["message"] == DROPPED_MESSAGE


def test_non_finite_numbers_still_give_valid_json(stream: io.StringIO) -> None:
    logging.getLogger("prev.test").info("ratio", extra={"ratio": float("nan")})

    assert only_line(stream)["ratio"] == "nan"


def test_configuring_twice_adds_no_duplicate_handler() -> None:
    out = io.StringIO()
    configure_logging(stream=out)
    configure_logging(stream=out)

    logging.getLogger("prev.test").warning("once")

    assert len(out.getvalue().splitlines()) == 1
    ours = [h for h in logging.getLogger().handlers if isinstance(h.formatter, JsonFormatter)]
    assert len(ours) == 1


def test_the_level_filters_lower_records() -> None:
    out = io.StringIO()
    configure_logging("WARNING", stream=out)

    logging.getLogger("prev.test").info("hidden")
    logging.getLogger("prev.test").warning("shown")

    assert [line["message"] for line in lines(out)] == ["shown"]


@pytest.mark.parametrize("name", UVICORN_LOGGERS)
def test_uvicorn_loggers_go_through_the_json_handler(name: str) -> None:
    uvicorn_logger = logging.getLogger(name)
    uvicorn_logger.addHandler(logging.StreamHandler(io.StringIO()))  # as uvicorn's own config does
    uvicorn_logger.propagate = False
    out = io.StringIO()

    configure_logging(stream=out)
    uvicorn_logger.warning("GET /api?token=OPAQUE7f3a9c")

    line = only_line(out)
    assert line["logger"] == name
    assert "OPAQUE7f3a9c" not in out.getvalue()
    assert uvicorn_logger.handlers == []


def test_a_failing_stream_never_raises_or_echoes_the_record(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(stream=BrokenStream())

    logging.getLogger("prev.test").warning("token %s", KEY_SHAPES[0])

    captured = capsys.readouterr()
    assert KEY_SHAPES[0] not in captured.err + captured.out


class Leaky:
    def __init__(self, secret: str) -> None:
        self.secret = secret

    def __str__(self) -> str:
        return f"Leaky({self.secret})"


class BrokenStream(io.StringIO):
    def write(self, _: str) -> int:
        raise OSError("disk full")


def make_record(msg: str, args: tuple[object, ...]) -> logging.LogRecord:
    return logging.LogRecord("prev.test", logging.INFO, __file__, 1, msg, args, None)


def assert_clean(stream: io.StringIO, secret: str) -> None:
    text = stream.getvalue()
    assert secret not in text
    if secret != AUTH_HEADER:
        assert BODY[:12] not in text
    else:
        assert "opaque.jwt" not in text


# Security audit round 1: a key after a written escape, in bytes, or in exception text.
@pytest.mark.parametrize("secret", KEY_SHAPES)
def test_a_key_inside_a_repr_arg_is_masked(stream: io.StringIO, secret: str) -> None:
    logging.getLogger("prev.test").warning("args %r", "x\n" + secret)

    assert_clean(stream, secret)


@pytest.mark.parametrize("secret", KEY_SHAPES)
def test_a_key_inside_a_bytes_extra_is_masked(stream: io.StringIO, secret: str) -> None:
    logging.getLogger("prev.test").warning("raw", extra={"body": ("x\n" + secret).encode()})

    assert_clean(stream, secret)


@pytest.mark.parametrize("secret", KEY_SHAPES)
def test_a_key_in_a_repr_inside_exception_text_is_masked(stream: io.StringIO, secret: str) -> None:
    try:
        raise ValueError("inner " + repr("q\n" + secret))
    except ValueError:
        logging.getLogger("prev.test").exception("failed")

    assert_clean(stream, secret)


def test_a_digest_header_in_an_extra_gives_valid_json(stream: io.StringIO) -> None:
    headers = {"Authorization": 'Digest username="Mufasa", response="6629fae49393"', "A": "b"}

    logging.getLogger("prev.test").info("sent", extra={"headers": repr(headers)})

    line = only_line(stream)
    assert "6629fae49393" not in stream.getvalue()
    assert "Mufasa" not in stream.getvalue()
    assert "'A': 'b'" in line["headers"]


def test_uncaught_exceptions_are_logged_redacted(stream: io.StringIO) -> None:
    error = RuntimeError(f"crashed with {KEY_SHAPES[0]}")

    sys.excepthook(RuntimeError, error, None)

    line = only_line(stream)
    assert line["level"] == "CRITICAL"
    assert "RuntimeError: crashed with [REDACTED:github_token]" in line["exc"]
    assert_clean(stream, KEY_SHAPES[0])


def test_keyboard_interrupt_is_not_logged_as_a_crash(
    stream: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)

    assert stream.getvalue() == ""
    assert "KeyboardInterrupt" in capsys.readouterr().err


def test_uncaught_thread_exceptions_are_logged_redacted(stream: io.StringIO) -> None:
    def crash() -> None:
        raise RuntimeError(f"thread crashed with {KEY_SHAPES[1]}")

    thread = threading.Thread(target=crash, name="worker-1")
    thread.start()
    thread.join()

    line = only_line(stream)
    assert line["level"] == "CRITICAL"
    assert line["thread_name"] == "worker-1"
    assert "RuntimeError: thread crashed with [REDACTED:github_token]" in line["exc"]
    assert_clean(stream, KEY_SHAPES[1])


def test_warnings_are_logged_redacted(stream: io.StringIO) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.warn(f"deprecated option with {KEY_SHAPES[2]}", UserWarning, stacklevel=1)

    line = only_line(stream)
    assert line["logger"] == "py.warnings"
    assert_clean(stream, KEY_SHAPES[2])


def test_configuring_twice_installs_the_hooks_once() -> None:
    configure_logging(stream=io.StringIO())
    hooks = (sys.excepthook, threading.excepthook)
    configure_logging(stream=io.StringIO())

    assert (sys.excepthook, threading.excepthook) == hooks
    assert sys.excepthook is not sys.__excepthook__
