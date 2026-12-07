"""/api/history: list, open, head check and delete saved reviews over HTTP (#27, AC2-AC4, FR8).

The app runs with fakes only (GitHub over a mock transport, a fake archive, fake providers) and a
real SQLite history in the test's temp folder.
"""

import time
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pr_evidence_reviewer.api.app import create_app
from pr_evidence_reviewer.api.guards import HISTORY_CROSS_SITE
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.domain.pull_request import PullRequestRef, PullRequestSnapshot
from pr_evidence_reviewer.errors import HISTORY_TOO_NEW
from pr_evidence_reviewer.github.client import GitHubClient
from pr_evidence_reviewer.review.jobs import ReviewJobView
from tests.checkout.fakes import FakeArchiveSource
from tests.client import local_client
from tests.fakes import HEAD_SHA, TOKEN, FakeGitHub
from tests.history.builders import execute, job_id, set_user_version, view
from tests.llm.fakes import FakeProvider
from tests.review.builders import snapshot
from tests.test_verdicts_api import HEAD_FILES, PR_URL, REPLY

WRITE = {"X-Requested-With": "prev"}
LOCAL_PEER = ("127.0.0.1", 50000)
LAN_PEER = ("192.168.1.5", 50000)
OWN_ORIGIN = "http://127.0.0.1:8765"
NOT_FOUND = {
    "error": {
        "code": "saved_review_not_found",
        "message": "That saved review wasn't found. It may have been deleted.",
    }
}
CROSS_SITE = {"error": {"code": "cross_site_refused", "message": HISTORY_CROSS_SITE}}
CLAIMS_REPLY = {
    "claims": [
        {"quote": "Refunds are idempotent now.", "statement": "Refunds once.", "kind": "behavior"},
        {"quote": "Covered by tests.", "statement": "Tests cover it.", "kind": "test"},
    ]
}
MOVED_SHA = "c" * 40
PULL_PATH = "/repos/acme/shop/pulls/7"


class _Apps:
    root = Path()
    clients = ExitStack()


@pytest.fixture(autouse=True)
def _app_dirs(tmp_path: Path) -> Iterator[None]:
    _Apps.root = tmp_path
    with ExitStack() as clients:
        _Apps.clients = clients
        yield


def history_file() -> Path:
    return _Apps.root / "data" / "history" / "history.sqlite3"


def build_app(fake: FakeGitHub, *providers: Any, **create: Any) -> FastAPI:
    settings = Settings(
        cache_dir=_Apps.root / "cache", data_dir=_Apps.root / "data", web_dist=_Apps.root / "no-ui"
    )
    create.setdefault("snapshot_source", GitHubClient(lambda: TOKEN, transport=fake.transport()))
    return create_app(
        settings,
        providers=list(providers),
        archive_source=FakeArchiveSource(HEAD_FILES),
        **create,
    )


def make_client(fake: FakeGitHub | None = None, *providers: Any, **create: Any) -> TestClient:
    app = build_app(fake or FakeGitHub(), *providers, **create)
    return _Apps.clients.enter_context(
        local_client(app, client=LOCAL_PEER, raise_server_exceptions=False)
    )


def peer_client(client: TestClient, peer: tuple[str, int]) -> TestClient:
    """A second client on the same running app, as seen from another address."""
    other = local_client(client.app, client=peer, raise_server_exceptions=False)
    other.portal = client.portal
    return other


def seed(client: TestClient, *saved: ReviewJobView) -> None:
    """Save reviews straight into the running app's history, as the job runner's hook does."""
    history = client.app.state.history  # type: ignore[attr-defined]
    assert client.portal is not None
    for one in saved:
        client.portal.call(history.save, one)


def wait_for(check: Any, timeout: float = 10.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.02)
    raise AssertionError("condition never held")


# --- List and open (AC2) -------------------------------------------------------------------------


def test_the_list_returns_saved_reviews_newest_first_with_their_metadata() -> None:
    client = make_client()
    seed(client, view(1), view(2))

    response = client.get("/api/history")

    assert response.status_code == 200
    body = response.json()
    assert body["next_before"] is None
    assert [item["id"] for item in body["items"]] == [job_id(2), job_id(1)]
    item = body["items"][0]
    assert set(item) == {
        "id",
        "pr",
        "title",
        "head_sha",
        "mode",
        "provider",
        "model",
        "started_at",
        "finished_at",
        "tally",
    }
    assert item["pr"] == {"owner": "acme", "repo": "shop", "number": 7}
    assert item["head_sha"] == HEAD_SHA
    assert (item["mode"], item["provider"], item["model"]) == (
        "standard",
        "claude_code",
        "claims-model",
    )
    assert item["tally"] == {
        "claims": 2,
        "supported": 1,
        "contradicted": 1,
        "insufficient_evidence": 0,
        "analysis_failed": 0,
    }


def test_the_list_pages_with_the_before_cursor() -> None:
    client = make_client()
    seed(client, view(1), view(2), view(3))

    first = client.get("/api/history", params={"limit": 2}).json()
    second = client.get("/api/history", params={"limit": 2, "before": first["next_before"]}).json()

    assert [item["id"] for item in first["items"]] == [job_id(3), job_id(2)]
    assert isinstance(first["next_before"], int)
    assert [item["id"] for item in second["items"]] == [job_id(1)]
    assert second["next_before"] is None


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 51}, {"before": 0}, {"before": 2**63}, {"before": "x"}],
)
def test_out_of_range_paging_is_a_422(params: dict[str, Any]) -> None:
    response = make_client().get("/api/history", params=params)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_an_empty_history_lists_nothing() -> None:
    response = make_client().get("/api/history")

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_before": None}


def test_opening_a_saved_review_returns_its_item_and_report() -> None:
    client = make_client()
    saved = view(1)
    seed(client, saved)

    response = client.get(f"/api/history/{job_id(1)}")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"item", "report"}
    assert body["item"]["id"] == job_id(1)
    assert saved.report is not None
    assert body["report"] == saved.report.model_dump(mode="json")


@pytest.mark.parametrize("review_id", [job_id(99), "not-an-id", "A" * 32, "0" * 31, "0" * 33])
def test_malformed_and_unknown_ids_get_the_same_404(review_id: str) -> None:
    client = make_client()
    seed(client, view(1))

    for response in (
        client.get(f"/api/history/{review_id}"),
        client.get(f"/api/history/{review_id}/head"),
        client.delete(f"/api/history/{review_id}", headers=WRITE),
    ):
        assert response.status_code == 404
        assert response.json() == NOT_FOUND


def test_a_stored_review_that_does_not_validate_gets_the_same_404() -> None:
    client = make_client()
    seed(client, view(1))
    execute(history_file(), "UPDATE reviews SET report_json = ?", '{"not": "a report"}')

    response = client.get(f"/api/history/{job_id(1)}")

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


# --- Head check (AC3) ----------------------------------------------------------------------------


def test_the_head_check_says_not_moved_when_the_head_is_unchanged() -> None:
    fake = FakeGitHub()
    client = make_client(fake)
    seed(client, view(1))
    fake.requests.clear()

    response = client.get(f"/api/history/{job_id(1)}/head")

    assert response.status_code == 200
    assert response.json() == {"stored_head": HEAD_SHA, "current_head": HEAD_SHA, "moved": False}
    assert [request.url.path for request in fake.requests] == [PULL_PATH]


def test_the_head_check_says_moved_when_the_pull_request_has_new_commits() -> None:
    fake = FakeGitHub()
    fake.pull["head"] = {"ref": "feature/refunds", "sha": MOVED_SHA}
    client = make_client(fake)
    seed(client, view(1))

    response = client.get(f"/api/history/{job_id(1)}/head")

    assert response.status_code == 200
    assert response.json() == {"stored_head": HEAD_SHA, "current_head": MOVED_SHA, "moved": True}


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "github_auth"),
        (404, "github_not_found"),
        (429, "github_rate_limited"),
        (500, "github_unavailable"),
    ],
)
def test_a_github_failure_in_the_head_check_is_mapped(status: int, code: str) -> None:
    fake = FakeGitHub()
    fake.routes[PULL_PATH] = lambda _: httpx.Response(status, json={})
    client = make_client(fake)
    seed(client, view(1))

    response = client.get(f"/api/history/{job_id(1)}/head")

    assert response.status_code == {500: 502}.get(status, status)
    assert response.json()["error"]["code"] == code
    assert client.get(f"/api/history/{job_id(1)}").status_code == 200


class SnapshotOnlySource:
    """A snapshot source without `fetch_head_sha`, like the older test fakes."""

    def __init__(self, head_sha: str) -> None:
        self.head_sha = head_sha

    async def fetch_snapshot(self, ref: PullRequestRef) -> PullRequestSnapshot:
        moved = snapshot()
        return moved.model_copy(
            update={"head": moved.head.model_copy(update={"sha": self.head_sha})}
        )


def test_a_snapshot_source_without_a_head_read_still_answers_the_head_check() -> None:
    client = make_client(snapshot_source=SnapshotOnlySource(MOVED_SHA))
    seed(client, view(1))

    response = client.get(f"/api/history/{job_id(1)}/head")

    assert response.json() == {"stored_head": HEAD_SHA, "current_head": MOVED_SHA, "moved": True}


class FixedHeadSource:
    def __init__(self) -> None:
        self.refs: list[PullRequestRef] = []

    async def fetch_head_sha(self, ref: PullRequestRef) -> str:
        self.refs.append(ref)
        return MOVED_SHA


def test_an_injected_head_source_is_used() -> None:
    heads = FixedHeadSource()
    client = make_client(head_source=heads)
    seed(client, view(1, number=12))

    response = client.get(f"/api/history/{job_id(1)}/head")

    assert response.json()["moved"] is True
    assert heads.refs == [PullRequestRef(owner="acme", repo="shop", number=12)]


# --- Delete (AC4) --------------------------------------------------------------------------------


def test_delete_removes_a_saved_review_for_good() -> None:
    client = make_client()
    seed(client, view(1), view(2))

    response = client.delete(f"/api/history/{job_id(1)}", headers=WRITE)

    assert response.status_code == 204
    assert response.content == b""
    assert client.get(f"/api/history/{job_id(1)}").status_code == 404
    assert [item["id"] for item in client.get("/api/history").json()["items"]] == [job_id(2)]
    again = client.delete(f"/api/history/{job_id(1)}", headers=WRITE)
    assert again.status_code == 404


def test_the_own_origin_may_delete() -> None:
    client = make_client()
    seed(client, view(1))

    response = client.delete(f"/api/history/{job_id(1)}", headers={**WRITE, "Origin": OWN_ORIGIN})

    assert response.status_code == 204


# --- Guards (FR8) --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Requested-With": "other"},
        {**WRITE, "Origin": "https://evil.example"},
        {**WRITE, "Origin": "null"},
    ],
)
def test_a_cross_site_delete_is_refused_and_deletes_nothing(headers: dict[str, str]) -> None:
    client = make_client()
    seed(client, view(1))

    response = client.delete(f"/api/history/{job_id(1)}", headers=headers)

    assert response.status_code == 403
    assert response.json() == CROSS_SITE
    assert client.get(f"/api/history/{job_id(1)}").status_code == 200


def test_another_computer_can_neither_list_open_check_nor_delete() -> None:
    client = make_client()
    seed(client, view(1))
    lan = peer_client(client, LAN_PEER)

    for response in (
        lan.get("/api/history"),
        lan.get(f"/api/history/{job_id(1)}"),
        lan.get(f"/api/history/{job_id(1)}/head"),
        lan.delete(f"/api/history/{job_id(1)}", headers=WRITE),
    ):
        assert response.status_code == 403
        assert response.json() == CROSS_SITE
    assert client.get(f"/api/history/{job_id(1)}").status_code == 200


def test_every_history_response_is_no_store() -> None:
    client = make_client()
    seed(client, view(1), view(2))
    lan = peer_client(client, LAN_PEER)

    responses = [
        client.get("/api/history"),
        client.get(f"/api/history/{job_id(1)}"),
        client.get(f"/api/history/{job_id(1)}/head"),
        client.get(f"/api/history/{job_id(99)}"),
        client.get("/api/history", params={"limit": 0}),
        client.delete(f"/api/history/{job_id(2)}", headers=WRITE),
        client.delete(f"/api/history/{job_id(1)}"),
        lan.get("/api/history"),
    ]

    assert [response.headers.get("cache-control") for response in responses] == ["no-store"] * len(
        responses
    )


def test_the_openapi_schema_lists_the_four_history_routes() -> None:
    paths = make_client().get("/openapi.json").json()["paths"]

    assert set(paths["/api/history"]) == {"get"}
    assert set(paths["/api/history/{review_id}"]) == {"get", "delete"}
    assert set(paths["/api/history/{review_id}/head"]) == {"get"}


# --- Unavailable history (FR2) -------------------------------------------------------------------


def test_a_newer_database_makes_history_a_503_while_reviews_still_work() -> None:
    with local_client(build_app(FakeGitHub()), client=LOCAL_PEER) as first:
        seed(first, view(1))
    set_user_version(history_file(), 99)
    before = history_file().read_bytes()
    client = make_client(FakeGitHub(), FakeProvider(CLAIMS_REPLY, REPLY))

    for response in (
        client.get("/api/history"),
        client.get(f"/api/history/{job_id(1)}"),
        client.get(f"/api/history/{job_id(1)}/head"),
        client.delete(f"/api/history/{job_id(1)}", headers=WRITE),
    ):
        assert response.status_code == 503
        assert response.json() == {
            "error": {"code": "history_unavailable", "message": HISTORY_TOO_NEW}
        }
        assert response.headers["cache-control"] == "no-store"

    assert client.get("/api/health").status_code == 200
    started = client.post("/api/reviews", json={"pr_url": PR_URL}, headers=WRITE)
    assert started.status_code == 202
    done = wait_for(
        lambda: (
            body
            if (body := client.get(f"/api/reviews/{started.json()['id']}").json())["status"]
            in {"succeeded", "failed", "cancelled"}
            else None
        )
    )
    assert done["status"] == "succeeded"
    assert history_file().read_bytes() == before


# --- Integration: a real review is saved (AC2) ---------------------------------------------------


def test_a_review_that_succeeds_is_saved_and_survives_a_restart() -> None:
    client = make_client(FakeGitHub(), FakeProvider(CLAIMS_REPLY, REPLY))

    started = client.post("/api/reviews", json={"pr_url": PR_URL}, headers=WRITE)
    assert started.status_code == 202
    review_id = started.json()["id"]

    items = wait_for(lambda: client.get("/api/history").json()["items"])
    job = client.get(f"/api/reviews/{review_id}").json()
    assert job["status"] == "succeeded"
    [item] = items
    assert item["id"] == review_id
    assert item["pr"] == {"owner": "acme", "repo": "shop", "number": 7}
    assert item["title"] == "Make refunds idempotent"
    assert item["head_sha"] == HEAD_SHA
    assert item["provider"] == "fake"
    assert item["tally"] == {
        "claims": 2,
        "supported": 1,
        "contradicted": 0,
        "insufficient_evidence": 1,
        "analysis_failed": 0,
    }
    saved = client.get(f"/api/history/{review_id}").json()
    assert saved["report"] == job["report"]

    _Apps.clients.close()
    restarted = make_client()
    assert [i["id"] for i in restarted.get("/api/history").json()["items"]] == [review_id]
