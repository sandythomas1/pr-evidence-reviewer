"""Every API request carries a review id: in the X-Review-Id response header and on every log line."""

import asyncio
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from pr_evidence_reviewer.api.app import create_app
from pr_evidence_reviewer.api.review_context import REVIEW_ID_HEADER, ReviewIdMiddleware
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.errors import InvalidPullRequestUrlError
from pr_evidence_reviewer.observability.context import current_review_id, is_valid_review_id
from pr_evidence_reviewer.observability.logging import JsonFormatter
from tests.client import local_client

ROUTE_LOGGER = "prev.test.routes"


class JsonCapture(logging.Handler):
    """Formats at emit time, as the real handler does, so the review id is read in the request."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[dict[str, Any]] = []
        self.setFormatter(JsonFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(json.loads(self.format(record)))


@pytest.fixture
def captured() -> Iterator[JsonCapture]:
    handler = JsonCapture()
    loggers = [logging.getLogger(ROUTE_LOGGER), logging.getLogger("pr_evidence_reviewer.api")]
    for logger in loggers:
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    yield handler
    for logger in loggers:
        logger.removeHandler(handler)
        logger.setLevel(logging.NOTSET)


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    app = create_app(Settings(web_dist=tmp_path), providers=[])
    log = logging.getLogger(ROUTE_LOGGER)

    @app.get("/api/test/async")
    async def async_route() -> dict[str, str | None]:
        log.info("inside async route")
        return {"seen": current_review_id()}

    @app.get("/api/test/sync")
    def sync_route() -> dict[str, str | None]:
        log.info("inside sync route")
        return {"seen": current_review_id()}

    @app.get("/api/test/reviewer-error")
    async def reviewer_error() -> None:
        raise InvalidPullRequestUrlError("That isn't a pull request link.")

    @app.get("/api/test/crash")
    async def crash() -> None:
        raise RuntimeError("boom")

    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return local_client(app, raise_server_exceptions=False)


@pytest.mark.parametrize("path", ["/api/test/async", "/api/test/sync"])
def test_a_request_without_an_id_gets_a_new_one(client: TestClient, path: str) -> None:
    response = client.get(path)

    review_id = response.headers[REVIEW_ID_HEADER]
    assert is_valid_review_id(review_id)
    assert response.json() == {"seen": review_id}


@pytest.mark.parametrize("path", ["/api/test/async", "/api/test/sync"])
def test_a_valid_incoming_id_is_kept(client: TestClient, path: str) -> None:
    review_id = "3f1c2a9e-5b7d-4e1f-9a2b-8c7d6e5f4a3b"

    response = client.get(path, headers={REVIEW_ID_HEADER: review_id})

    assert response.headers[REVIEW_ID_HEADER] == review_id
    assert response.json() == {"seen": review_id}


@pytest.mark.parametrize(
    "bad", ["short", "x" * 65, "abc def 1234", "abcd_1234", "abcd1234;drop", "%0aabcd1234"]
)
def test_an_invalid_incoming_id_is_replaced_and_never_logged(
    client: TestClient, captured: JsonCapture, bad: str
) -> None:
    response = client.get("/api/test/async", headers={REVIEW_ID_HEADER: bad})

    review_id = response.headers[REVIEW_ID_HEADER]
    assert review_id != bad
    assert is_valid_review_id(review_id)
    assert [line["review_id"] for line in captured.lines] == [review_id]
    assert bad not in json.dumps(captured.lines)


@pytest.mark.parametrize("path", ["/api/test/async", "/api/test/sync"])
def test_log_lines_written_in_a_route_carry_the_id(
    client: TestClient, captured: JsonCapture, path: str
) -> None:
    response = client.get(path, headers={REVIEW_ID_HEADER: "review-0001"})

    assert response.status_code == 200
    [line] = captured.lines
    assert line["review_id"] == "review-0001"


def test_each_request_gets_its_own_id(client: TestClient) -> None:
    first = client.get("/api/test/async").headers[REVIEW_ID_HEADER]
    second = client.get("/api/test/async").headers[REVIEW_ID_HEADER]

    assert first != second


def test_error_responses_carry_the_id(client: TestClient) -> None:
    response = client.get("/api/test/reviewer-error", headers={REVIEW_ID_HEADER: "review-0002"})

    assert response.status_code == 422
    assert response.headers[REVIEW_ID_HEADER] == "review-0002"


def test_validation_errors_and_unknown_routes_carry_the_id(client: TestClient) -> None:
    invalid = client.post("/api/snapshots", json={}, headers={REVIEW_ID_HEADER: "review-0003"})
    missing = client.get("/api/nowhere", headers={REVIEW_ID_HEADER: "review-0004"})

    assert invalid.headers[REVIEW_ID_HEADER] == "review-0003"
    assert missing.headers[REVIEW_ID_HEADER] == "review-0004"


def test_an_unhandled_error_is_logged_with_the_id_and_the_500_carries_it(
    client: TestClient, captured: JsonCapture
) -> None:
    response = client.get("/api/test/crash", headers={REVIEW_ID_HEADER: "review-0005"})

    assert response.status_code == 500
    assert response.headers[REVIEW_ID_HEADER] == "review-0005"
    [line] = [line for line in captured.lines if line["message"] == "Unhandled error"]
    assert line["review_id"] == "review-0005"
    assert "RuntimeError: boom" in line["exc"]


def test_security_headers_are_still_set(client: TestClient) -> None:
    response = client.get("/api/test/async")

    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_the_id_is_reset_after_the_request() -> None:
    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    async def receive() -> Message:
        return {"type": "http.request", "body": b""}

    async def run() -> str | None:
        scope: Scope = {"type": "http", "headers": [(b"x-review-id", b"review-0006")]}
        await ReviewIdMiddleware(inner)(scope, receive, send)
        return current_review_id()

    assert asyncio.run(run()) is None
    assert (b"x-review-id", b"review-0006") in sent[0]["headers"]


def test_non_http_scopes_pass_through_untouched() -> None:
    seen: list[str | None] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(current_review_id())

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(_: Message) -> None:
        return None

    asyncio.run(ReviewIdMiddleware(inner)({"type": "lifespan"}, receive, send))

    assert seen == [None]
