"""/api/reviews: start, poll and cancel background reviews over HTTP.

The app runs with fakes only (GitHub over a mock transport, a fake archive, fake providers). The
TestClient keeps its event loop alive between requests, so a job runs in the background while the
test polls. Covers AC1-AC3 and threats T1, T2, T5, T9.
"""

import asyncio
import json
import os
import re
import threading
import time
from collections.abc import Iterator
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from pr_evidence_reviewer.api.app import create_app
from pr_evidence_reviewer.api.guards import CROSS_SITE, REVIEWS_CROSS_SITE
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.github.client import GitHubClient
from pr_evidence_reviewer.keys.store import KeyProvider
from pr_evidence_reviewer.llm.anthropic_api import VENDOR as ANTHROPIC
from pr_evidence_reviewer.llm.base import (
    ProviderStatus,
    StructuredRequest,
    StructuredResult,
    Usage,
    validate_output,
)
from pr_evidence_reviewer.llm.hosted import HostedApiProvider
from pr_evidence_reviewer.review.jobs import FAILURE_REASONS
from tests.checkout.fakes import FakeArchiveSource
from tests.client import local_client
from tests.fakes import HEAD_SHA, TOKEN, FakeGitHub, pull_payload
from tests.llm.fakes import FakeProvider
from tests.llm.hosted_fakes import CANARY_KEY, CANARY_TEXT, FakeKeys, Handler, echo, streamed
from tests.test_verdicts_api import HEAD_FILES, PR_URL, REPLY

WRITE = {"X-Requested-With": "prev"}
LOCAL_PEER = ("127.0.0.1", 50000)
LAN_PEER = ("192.168.1.5", 50000)
OWN_ORIGIN = "http://127.0.0.1:8765"
TERMINAL = {"succeeded", "failed", "cancelled"}
STEPS = ["fetch_pr", "extract_claims", "gather_evidence", "assess_claims"]
CLAIMS_REPLY = {
    "claims": [
        {"quote": "Refunds are idempotent now.", "statement": "Refunds once.", "kind": "behavior"},
        {"quote": "Covered by tests.", "statement": "Tests cover it.", "kind": "test"},
    ]
}
NOT_FOUND = "That review wasn't found. It may have expired."


class _Apps:
    root = Path()
    clients = ExitStack()


@pytest.fixture(autouse=True)
def _app_dirs(tmp_path: Path) -> Iterator[None]:
    _Apps.root = tmp_path
    with ExitStack() as clients:
        _Apps.clients = clients
        yield


def build_app(fake: FakeGitHub, *providers: Any, **overrides: Any) -> Any:
    settings = Settings(
        cache_dir=_Apps.root / "cache",
        data_dir=_Apps.root / "data",
        web_dist=_Apps.root / "no-ui",
        **overrides,
    )
    return create_app(
        settings,
        snapshot_source=GitHubClient(lambda: TOKEN, transport=fake.transport()),
        providers=list(providers),
        archive_source=FakeArchiveSource(HEAD_FILES),
    )


def make_client(fake: FakeGitHub, *providers: Any, **overrides: Any) -> TestClient:
    app = build_app(fake, *providers, **overrides)
    return _Apps.clients.enter_context(
        local_client(app, client=LOCAL_PEER, raise_server_exceptions=False)
    )


def peer_client(client: TestClient, peer: tuple[str, int]) -> TestClient:
    """A second client on the same running app, as seen from another address."""
    other = local_client(client.app, client=peer, raise_server_exceptions=False)
    other.portal = client.portal  # the same loop and lifespan, so the same jobs
    return other


def worktrees() -> Path:
    return _Apps.root / "cache" / "worktrees"


def left_over_trees() -> list[str]:
    return sorted(os.listdir(worktrees())) if worktrees().exists() else []


def start(client: TestClient, **body: Any) -> httpx.Response:
    return client.post("/api/reviews", json={"pr_url": PR_URL, **body}, headers=WRITE)


def wait_for(client: TestClient, job_id: str, statuses: set[str] = TERMINAL) -> dict[str, Any]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        body: dict[str, Any] = client.get(f"/api/reviews/{job_id}").json()
        if body.get("status") in statuses:
            return body
        time.sleep(0.02)
    raise AssertionError(f"review {job_id} never reached {statuses}")


def step_statuses(view: dict[str, Any]) -> list[tuple[str, str]]:
    return [(step["name"], step["status"]) for step in view["steps"]]


class BlockingAgent:
    """Answers claim extraction, then blocks in the assessment (plain or deep) until cancelled.

    The TestClient's loop runs in another thread, so `entered` is a thread event.
    """

    name = "Claude Code"

    def __init__(self, provider_id: str = "claude_code") -> None:
        self.id = provider_id
        self.entered = threading.Event()
        self.cancelled = 0
        self.workdir: Path | None = None

    def status(self) -> ProviderStatus:
        return ProviderStatus(id=self.id, name=self.name, available=True, detail="Ready.")

    async def complete_structured[T: BaseModel](
        self, request: StructuredRequest[T]
    ) -> StructuredResult[T]:
        if "claims" in request.output_type.model_fields:
            output = validate_output(CLAIMS_REPLY, request.output_type, self.name)
            return StructuredResult(output=output, provider=self.id, model="f", usage=Usage())
        return await self._block()

    async def explore_structured[T: BaseModel](
        self, request: StructuredRequest[T], workdir: Path, *, timeout: float, max_output_bytes: int
    ) -> StructuredResult[T]:
        self.workdir = workdir
        return await self._block()

    async def _block(self) -> Any:
        self.entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        raise AssertionError("unreachable")


def started_and_blocked(client: TestClient, agent: BlockingAgent, **body: Any) -> str:
    response = start(client, **body)
    assert response.status_code == 202
    assert agent.entered.wait(10)
    job_id: str = response.json()["id"]
    return job_id


# --- AC1: start, poll, report -------------------------------------------------------------------


def test_a_review_starts_runs_in_the_background_and_reports() -> None:
    fake = FakeGitHub()
    client = make_client(fake, FakeProvider(CLAIMS_REPLY, REPLY))

    response = start(client)

    assert response.status_code == 202
    first = response.json()
    assert re.fullmatch(r"[0-9a-f]{32}", first["id"])
    assert response.headers["location"] == f"/api/reviews/{first['id']}"
    assert first["status"] in {"queued", "running", "succeeded"}
    assert [step["name"] for step in first["steps"]] == STEPS
    assert first["pr"] == {"owner": "acme", "repo": "shop", "number": 7}
    assert first["mode"] == "standard"
    assert first["provider"] == "fake"

    done = wait_for(client, first["id"])

    assert done["status"] == "succeeded"
    assert step_statuses(done) == [(name, "done") for name in STEPS]
    assert done["head_sha"] == HEAD_SHA
    assert done["error"] is None
    report = done["report"]
    assert report["snapshot"]["head"]["sha"] == HEAD_SHA
    assert [claim["id"] for claim in report["claims"]["claims"]] == ["c1", "c2"]
    assert [(v["claim_id"], v["status"]) for v in report["verdicts"]["verdicts"]] == [
        ("c1", "supported"),
        ("c2", "insufficient_evidence"),
    ]
    assessed = done["steps"][-1]
    assert (assessed["done"], assessed["total"]) == (2, 2)


def test_a_bad_provider_choice_is_refused_before_a_job_exists() -> None:
    fake = FakeGitHub()
    client = make_client(fake, FakeProvider(available=False))

    response = start(client)

    assert response.status_code == 503
    assert fake.requests == []


def test_a_deep_review_with_a_provider_that_cant_explore_is_a_422() -> None:
    fake = FakeGitHub()
    client = make_client(fake, FakeProvider())

    response = start(client, mode="deep", provider="fake")

    assert response.status_code == 422
    assert fake.requests == []


# --- AC2: cancel, one review per pull request ---------------------------------------------------


def test_cancelling_a_running_review_stops_it_once_and_a_second_cancel_changes_nothing() -> None:
    agent = BlockingAgent("fake")
    client = make_client(FakeGitHub(), agent)
    job_id = started_and_blocked(client, agent)

    cancelled = client.delete(f"/api/reviews/{job_id}", headers=WRITE)

    assert cancelled.status_code == 200
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["cancel_requested"] is True
    assert body["report"] is None
    assert ("assess_claims", "skipped") in step_statuses(body)
    assert ("fetch_pr", "done") in step_statuses(body)
    again = client.delete(f"/api/reviews/{job_id}", headers=WRITE)
    assert again.status_code == 200
    assert again.json() == body
    assert agent.cancelled == 1


def test_cancelling_a_finished_review_reports_its_final_status() -> None:
    client = make_client(FakeGitHub(), FakeProvider(CLAIMS_REPLY, REPLY))
    job_id = start(client).json()["id"]
    done = wait_for(client, job_id)

    response = client.delete(f"/api/reviews/{job_id}", headers=WRITE)

    assert response.status_code == 200
    assert response.json() == done


def test_a_second_review_of_the_same_pull_request_is_a_409_with_the_first_id() -> None:
    agent = BlockingAgent("fake")
    client = make_client(FakeGitHub(), agent)
    job_id = started_and_blocked(client, agent)

    same = start(client)
    other_case = client.post(
        "/api/reviews", json={"pr_url": "https://github.com/ACME/Shop/pull/7"}, headers=WRITE
    )

    assert same.status_code == 409
    assert same.json()["job_id"] == job_id
    assert same.json()["error"]["code"] == "review_in_progress"
    assert other_case.status_code == 409
    assert other_case.json()["job_id"] == job_id
    client.delete(f"/api/reviews/{job_id}", headers=WRITE)
    assert wait_for(client, job_id)["status"] == "cancelled"


def test_a_finished_review_frees_its_pull_request() -> None:
    client = make_client(FakeGitHub(), FakeProvider(CLAIMS_REPLY, REPLY, CLAIMS_REPLY, REPLY))
    first = start(client).json()["id"]
    wait_for(client, first)

    second = start(client)

    assert second.status_code == 202
    assert second.json()["id"] != first


# --- AC3: failures are reported -----------------------------------------------------------------


def test_a_failing_fetch_fails_the_review_with_a_fixed_reason_and_the_server_answers() -> None:
    fake = FakeGitHub()
    fake.routes["/repos/acme/shop/pulls/7"] = lambda _: httpx.Response(404, json={})
    client = make_client(fake, FakeProvider())

    job_id = start(client).json()["id"]
    failed = wait_for(client, job_id)

    assert failed["status"] == "failed"
    error = failed["error"]
    assert error["step"] == "fetch_pr"
    assert error["message"] == FAILURE_REASONS[error["code"]]
    assert step_statuses(failed) == [
        ("fetch_pr", "failed"),
        ("extract_claims", "skipped"),
        ("gather_evidence", "skipped"),
        ("assess_claims", "skipped"),
    ]
    assert failed["report"] is None
    assert client.get("/api/health").status_code == 200


# --- T1: guards ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [{}, {**WRITE, "Origin": "https://evil.example"}, {**WRITE, "Origin": "null"}],
    ids=["no-header", "foreign-origin", "null-origin"],
)
def test_a_cross_site_start_is_refused_and_starts_nothing(headers: dict[str, str]) -> None:
    fake = FakeGitHub()
    provider = FakeProvider(CLAIMS_REPLY, REPLY)
    client = make_client(fake, provider)

    response = client.post("/api/reviews", json={"pr_url": PR_URL}, headers=headers)

    assert response.status_code == 403
    assert response.json()["error"]["message"] == REVIEWS_CROSS_SITE
    assert REVIEWS_CROSS_SITE != CROSS_SITE
    assert fake.requests == []
    assert provider.requests == []
    assert start(client).status_code == 202  # no job was left holding the pull request


def test_the_own_origin_may_start_a_review() -> None:
    client = make_client(FakeGitHub(), FakeProvider(CLAIMS_REPLY, REPLY))

    response = client.post(
        "/api/reviews", json={"pr_url": PR_URL}, headers={**WRITE, "Origin": OWN_ORIGIN}
    )

    assert response.status_code == 202


def test_a_cross_site_cancel_is_refused_and_the_review_keeps_running() -> None:
    agent = BlockingAgent("fake")
    client = make_client(FakeGitHub(), agent)
    job_id = started_and_blocked(client, agent)

    no_header = client.delete(f"/api/reviews/{job_id}")
    foreign = client.delete(
        f"/api/reviews/{job_id}", headers={**WRITE, "Origin": "https://evil.example"}
    )

    assert (no_header.status_code, foreign.status_code) == (403, 403)
    view = client.get(f"/api/reviews/{job_id}").json()
    assert view["status"] == "running"
    assert view["cancel_requested"] is False
    assert agent.cancelled == 0
    client.delete(f"/api/reviews/{job_id}", headers=WRITE)


def test_another_computer_can_neither_start_read_nor_cancel() -> None:
    agent = BlockingAgent("fake")
    client = make_client(FakeGitHub(), agent)
    job_id = started_and_blocked(client, agent)
    remote = peer_client(client, LAN_PEER)

    responses = [
        remote.post("/api/reviews", json={"pr_url": PR_URL}, headers=WRITE),
        remote.get(f"/api/reviews/{job_id}"),
        remote.delete(f"/api/reviews/{job_id}", headers=WRITE),
    ]

    assert [r.status_code for r in responses] == [403, 403, 403]
    assert {r.json()["error"]["message"] for r in responses} == {REVIEWS_CROSS_SITE}
    assert client.get(f"/api/reviews/{job_id}").json()["status"] == "running"
    assert agent.cancelled == 0
    client.delete(f"/api/reviews/{job_id}", headers=WRITE)


# --- T2: a cancelled deep review leaves no working copy -----------------------------------------


def test_cancelling_a_deep_review_mid_explore_removes_its_working_copy() -> None:
    agent = BlockingAgent()
    client = make_client(FakeGitHub(), agent)
    job_id = started_and_blocked(client, agent, mode="deep")
    assert agent.workdir is not None
    assert left_over_trees() == [agent.workdir.name]

    cancelled = client.delete(f"/api/reviews/{job_id}", headers=WRITE)

    assert cancelled.json()["status"] == "cancelled"
    assert agent.cancelled == 1
    assert left_over_trees() == []


def test_a_deep_review_waits_for_the_deep_slot_while_verdicts_refuse() -> None:
    agent = BlockingAgent()
    client = make_client(FakeGitHub(), agent)
    job_id = started_and_blocked(client, agent, mode="deep")

    busy = client.post(
        "/api/verdicts",
        json={
            "pr_url": PR_URL,
            "mode": "deep",
            "claims": [
                {
                    "id": "c1",
                    "quote": "Refunds are idempotent now.",
                    "statement": "x",
                    "kind": "test",
                }
            ],
        },
    )

    assert busy.status_code == 429
    client.delete(f"/api/reviews/{job_id}", headers=WRITE)


# --- T5: shutdown -------------------------------------------------------------------------------


def test_stopping_the_runner_cancels_a_running_review_and_removes_its_working_copy() -> None:
    agent = BlockingAgent()
    app = build_app(FakeGitHub(), agent)
    with local_client(app, client=LOCAL_PEER, raise_server_exceptions=False) as client:
        started_and_blocked(client, agent, mode="deep")
        assert left_over_trees() != []

    assert agent.cancelled == 1
    assert app.state.review_jobs.pending_tasks() == 0
    assert left_over_trees() == []


# --- T9: ids, 404s, no-store --------------------------------------------------------------------


def test_malformed_unknown_and_expired_ids_get_the_same_404() -> None:
    client = make_client(
        FakeGitHub(), FakeProvider(CLAIMS_REPLY, REPLY), review_jobs_ttl=timedelta(milliseconds=1)
    )
    job_id = start(client).json()["id"]
    deadline = time.monotonic() + 10
    while client.get(f"/api/reviews/{job_id}").status_code == 200:
        assert time.monotonic() < deadline
        time.sleep(0.02)

    responses = [
        client.get(f"/api/reviews/{job_id}"),
        client.get("/api/reviews/" + "0" * 32),
        client.get("/api/reviews/not-an-id"),
        client.get("/api/reviews/" + "x" * 500),
        client.delete("/api/reviews/" + "0" * 32, headers=WRITE),
    ]

    assert {r.status_code for r in responses} == {404}
    assert {r.content for r in responses} == {responses[0].content}
    assert responses[0].json() == {"error": {"code": "review_not_found", "message": NOT_FOUND}}


def test_every_reviews_response_is_no_store() -> None:
    agent = BlockingAgent("fake")
    client = make_client(FakeGitHub(), agent)
    started = start(client)
    assert agent.entered.wait(10)
    job_id = started.json()["id"]

    responses = [
        started,
        client.get(f"/api/reviews/{job_id}"),
        start(client),
        client.get("/api/reviews/unknown"),
        client.post("/api/reviews", json={"pr_url": PR_URL}),
        client.post("/api/reviews", json={}, headers=WRITE),
        client.delete(f"/api/reviews/{job_id}", headers=WRITE),
    ]

    assert [r.status_code for r in responses] == [202, 200, 409, 404, 403, 422, 200]
    assert {r.headers["cache-control"] for r in responses} == {"no-store"}
    assert "cache-control" not in client.get("/api/health").headers


# --- api-key-adapters fix round 1, B1: an API-key provider's own message, never its reply -------


async def no_wait(_: float) -> None:
    return None


def anthropic_over(handler: Handler) -> HostedApiProvider:
    """The real Anthropic adapter, holding a canary key, over a stub that echoes what it's sent."""
    return HostedApiProvider(
        ANTHROPIC,
        FakeKeys({KeyProvider.ANTHROPIC: CANARY_KEY}),
        ANTHROPIC.default_model,
        transport=httpx.MockTransport(handler),
        sleep=no_wait,
    )


def echo_text(request: httpx.Request) -> httpx.Response:
    """A finished reply whose text is the request body: not the expected format."""
    text = json.dumps({"claims": request.content.decode()})
    message = {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}
    return streamed(200, json.dumps(message).encode())


def echo_transport_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(f"{CANARY_KEY} {request.content.decode()}", request=request)


def canary_fake() -> FakeGitHub:
    fake = FakeGitHub()
    fake.pull = pull_payload(body=f"Refunds are idempotent now. {CANARY_TEXT}")
    return fake


@pytest.mark.parametrize(
    ("handler", "code", "message"),
    [
        pytest.param(
            echo(401),
            "llm_unavailable",
            "Anthropic didn't accept the saved API key. Save a new key from the Anthropic "
            "Console, or restart the reviewer if you've fixed this one.",
            id="401",
        ),
        pytest.param(
            echo(402),
            "llm_unavailable",
            "Your Anthropic account is out of credit or quota. Check billing in the Anthropic "
            "Console, then try again.",
            id="402-quota",
        ),
        pytest.param(echo(400), "llm_failed", None, id="400"),
        pytest.param(echo(403), "llm_unavailable", None, id="403"),
        pytest.param(echo(404), "llm_unavailable", None, id="404"),
        pytest.param(
            echo(429),
            "llm_failed",
            "Anthropic is limiting how often this key can send requests. Wait a minute, then try "
            "again.",
            id="429",
        ),
        pytest.param(
            echo(500),
            "llm_failed",
            "Anthropic returned an error (HTTP 500). Try again in a few minutes.",
            id="500",
        ),
        pytest.param(echo(200), "llm_invalid_output", None, id="malformed-envelope"),
        pytest.param(
            echo_text,
            "llm_invalid_output",
            "Anthropic returned a reply that didn't match the expected format. Try again.",
            id="off-schema",
        ),
        pytest.param(
            echo_transport_error,
            "llm_unavailable",
            "Couldn't reach Anthropic. Check your internet connection, then try again.",
            id="transport-error",
        ),
    ],
)
def test_a_failed_review_shows_the_adapters_own_message_and_nothing_it_was_sent(
    handler: Handler, code: str, message: str | None
) -> None:
    client = make_client(canary_fake(), anthropic_over(handler))

    job_id = start(client, provider="anthropic_api").json()["id"]
    failed = wait_for(client, job_id)
    view = client.get(f"/api/reviews/{job_id}").text

    assert failed["status"] == "failed"
    assert failed["error"]["step"] == "extract_claims"
    assert failed["error"]["code"] == code
    if message is not None:
        assert failed["error"]["message"] == message
    assert failed["error"]["message"] != FAILURE_REASONS[code]
    assert CANARY_KEY not in view
    assert CANARY_TEXT not in view
