"""GitHubClient.fetch_head_sha: one GET of the pull request, the same errors as a snapshot (#27)."""

import httpx
import pytest

from pr_evidence_reviewer.errors import (
    GitHubAuthError,
    GitHubNotFoundError,
    GitHubRateLimitedError,
    GitHubUnavailableError,
)
from tests.fakes import HEAD_SHA, TOKEN, FakeGitHub
from tests.github.test_client import REF, client_for

pytestmark = pytest.mark.anyio

PULL_PATH = "/repos/acme/shop/pulls/7"


async def test_it_reads_the_head_commit_with_a_single_get() -> None:
    fake = FakeGitHub()

    sha = await client_for(fake).fetch_head_sha(REF)

    assert sha == HEAD_SHA
    assert [(r.method, r.url.host, r.url.path) for r in fake.requests] == [
        ("GET", "api.github.com", PULL_PATH)
    ]
    assert fake.requests[0].headers["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("status", "headers", "error"),
    [
        (401, {}, GitHubAuthError),
        (404, {}, GitHubNotFoundError),
        (429, {}, GitHubRateLimitedError),
        (403, {"x-ratelimit-remaining": "0"}, GitHubRateLimitedError),
        (500, {}, GitHubUnavailableError),
    ],
)
async def test_github_errors_map_like_a_snapshot(
    status: int, headers: dict[str, str], error: type[Exception]
) -> None:
    fake = FakeGitHub()
    fake.routes[PULL_PATH] = lambda _: httpx.Response(status, headers=headers, json={})

    with pytest.raises(error):
        await client_for(fake).fetch_head_sha(REF)


@pytest.mark.parametrize("head", [{"sha": "not-a-sha"}, {}, None])
async def test_an_odd_head_commit_is_an_unexpected_format(head: object) -> None:
    fake = FakeGitHub()
    fake.pull["head"] = head

    with pytest.raises(GitHubUnavailableError, match="unexpected format"):
        await client_for(fake).fetch_head_sha(REF)


async def test_a_body_that_is_not_json_is_an_unexpected_format() -> None:
    fake = FakeGitHub()
    fake.routes[PULL_PATH] = lambda _: httpx.Response(200, text="<html>")

    with pytest.raises(GitHubUnavailableError, match="unexpected format"):
        await client_for(fake).fetch_head_sha(REF)


async def test_a_network_failure_is_github_unavailable() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    fake = FakeGitHub()
    fake.routes[PULL_PATH] = fail

    with pytest.raises(GitHubUnavailableError):
        await client_for(fake).fetch_head_sha(REF)
