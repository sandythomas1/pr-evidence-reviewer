"""Security audit follow-ups for /api/reviews (F1, F2, F4): refusals that must leave every review as it was.

Reuses the app, fakes and helpers of tests/test_reviews_api.py.
"""

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.fakes import FakeGitHub
from tests.llm.fakes import FakeProvider
from tests.test_reviews_api import (  # noqa: F401  (_app_dirs is an autouse fixture)
    CLAIMS_REPLY,
    LAN_PEER,
    PR_URL,
    WRITE,
    BlockingAgent,
    _app_dirs,
    make_client,
    peer_client,
    start,
    started_and_blocked,
)
from tests.test_verdicts_api import REPLY

SECRET_FIELD = "sk_canary_field_7f3a"


def test_an_unknown_field_is_a_422_that_doesnt_echo_it_and_starts_nothing() -> None:
    fake = FakeGitHub()
    provider = FakeProvider(CLAIMS_REPLY, REPLY)
    client = make_client(fake, provider)

    response = client.post(
        "/api/reviews", json={"pr_url": PR_URL, SECRET_FIELD: "x"}, headers=WRITE
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert SECRET_FIELD not in response.text
    assert fake.requests == []
    assert provider.requests == []
    assert start(client).status_code == 202  # nothing was left holding the pull request


Refusal = Callable[[TestClient, str], httpx.Response]

REFUSALS: dict[str, tuple[Refusal, int]] = {
    "cancel-null-origin": (
        lambda client, job: client.delete(
            f"/api/reviews/{job}", headers={**WRITE, "Origin": "null"}
        ),
        403,
    ),
    "remote-get-forwarded-for-loopback": (
        lambda client, job: peer_client(client, LAN_PEER).get(
            f"/api/reviews/{job}", headers={"X-Forwarded-For": "127.0.0.1"}
        ),
        403,
    ),
    "head": (lambda client, job: client.head(f"/api/reviews/{job}"), 405),
    "options": (lambda client, job: client.options(f"/api/reviews/{job}", headers=WRITE), 405),
    "post-method-override-delete": (
        lambda client, job: client.post(
            f"/api/reviews/{job}", headers={**WRITE, "X-HTTP-Method-Override": "DELETE"}
        ),
        405,
    ),
}


@pytest.mark.parametrize("name", list(REFUSALS))
def test_a_refused_request_leaves_the_running_review_unchanged(name: str) -> None:
    send, expected = REFUSALS[name]
    agent = BlockingAgent("fake")
    client = make_client(FakeGitHub(), agent)
    job_id = started_and_blocked(client, agent)
    before = client.get(f"/api/reviews/{job_id}").json()

    response = send(client, job_id)

    assert response.status_code == expected
    after: dict[str, Any] = client.get(f"/api/reviews/{job_id}").json()
    assert after == before
    assert after["status"] == "running"
    assert after["cancel_requested"] is False
    assert agent.cancelled == 0
    client.delete(f"/api/reviews/{job_id}", headers=WRITE)
