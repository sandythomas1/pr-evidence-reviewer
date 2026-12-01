"""Cross-cutting checks: a real uvicorn server logging through our JSON path, and an exception that
carries more than one kind of secret at once."""

import io
import json
import logging
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from pr_evidence_reviewer.api.app import create_app
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.observability.logging import UVICORN_LOGGERS, configure_logging
from tests.observability.test_redaction import BODY, GITHUB_FINE_GRAINED

BEARER = "opaque.jwt-" + BODY[:24]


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
    yield
    for name, (handlers, level, propagate) in saved.items():
        logger = logging.getLogger(name)
        logger.handlers = handlers
        logger.setLevel(level)
        logger.propagate = propagate


def json_lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_an_exception_carrying_a_fine_grained_token_and_an_auth_header_is_masked() -> None:
    out = io.StringIO()
    configure_logging(stream=out)

    try:
        raise RuntimeError(
            f"401 for {GITHUB_FINE_GRAINED}; headers={{'Authorization': 'Bearer {BEARER}'}}"
        )
    except RuntimeError:
        logging.getLogger("prev.test").exception("GitHub call failed")

    [line] = json_lines(out)
    text = out.getvalue()
    assert GITHUB_FINE_GRAINED not in text
    assert BEARER not in text
    assert BODY[:12] not in text
    assert "[REDACTED:github_token]" in line["exc"]
    assert "'Authorization': 'Bearer [REDACTED:authorization]'" in line["exc"]
    assert "Traceback" in line["exc"]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def test_a_real_uvicorn_access_log_is_json_and_carries_the_review_id(tmp_path: Path) -> None:
    out = io.StringIO()
    configure_logging(stream=out)
    port = _free_port()
    app = create_app(Settings(web_dist=tmp_path, port=port), providers=[])
    # log_config=None, exactly as `prev serve` runs it, so uvicorn's loggers reach our handler.
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "uvicorn did not start"
            time.sleep(0.05)
        response = httpx.get(
            f"http://127.0.0.1:{port}/api/health",
            headers={"X-Review-Id": "review-qa-0001", "Authorization": f"Bearer {BEARER}"},
        )
    finally:
        server.should_exit = True
        thread.join(timeout=10)

    assert response.status_code == 200
    assert response.headers["X-Review-Id"] == "review-qa-0001"
    lines = json_lines(out)  # every line parses: nothing bypassed the JSON formatter
    access = [line for line in lines if line["logger"] == "uvicorn.access"]
    assert [line["review_id"] for line in access] == ["review-qa-0001"]
    assert "GET /api/health" in access[0]["message"]
    assert any(line["logger"] == "uvicorn.error" for line in lines)
    assert BEARER not in out.getvalue()
