"""`require_local_peer` and `require_local_write`: only this computer, and only the runner's own page."""

from typing import Any

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from pr_evidence_reviewer.api.errors import install_error_handlers
from pr_evidence_reviewer.api.guards import (
    CROSS_SITE,
    expected_origins,
    require_local_peer,
    require_local_write,
)
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.errors import CrossSiteRequestError
from tests.client import local_client
from tests.keys.builders import make_canary

LOOPBACK_PEER = ("127.0.0.1", 50000)
LAN_PEER = ("192.168.1.5", 50000)
WRITE_HEADERS = {"X-Requested-With": "prev"}


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: int


def guarded_app(allowed_hosts: list[str] | None = None) -> FastAPI:
    settings = Settings()
    app = FastAPI()
    app.state.settings = settings
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts or settings.allowed_hosts)
    install_error_handlers(app)

    @app.get("/read", dependencies=[Depends(require_local_peer)])
    def read() -> dict[str, str]:
        return {"read": "ok"}

    @app.put("/write", dependencies=[Depends(require_local_write)])
    def write(body: Body) -> dict[str, int]:
        return {"value": body.value}

    @app.delete("/write", status_code=204, dependencies=[Depends(require_local_write)])
    def delete() -> None:
        return None

    return app


def client(peer: tuple[str, int] = LOOPBACK_PEER, **kwargs: Any) -> TestClient:
    return local_client(guarded_app(), client=peer, **kwargs)


def assert_refused(response: Any) -> None:
    assert response.status_code == 403
    assert response.json() == {"error": {"code": "cross_site_refused", "message": CROSS_SITE}}


# --- writes that pass ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "origin",
    [
        None,
        "http://127.0.0.1:8765",
        "http://localhost:8765",
        "http://[::1]:8765",
        "HTTP://LOCALHOST:8765",
    ],
)
def test_a_write_from_the_runners_own_page_or_a_tool_passes(origin: str | None) -> None:
    headers = WRITE_HEADERS | ({"Origin": origin} if origin else {})

    put = client().put("/write", json={"value": 1}, headers=headers)
    delete = client().delete("/write", headers=headers)

    assert put.status_code == 200
    assert put.json() == {"value": 1}
    assert delete.status_code == 204


@pytest.mark.parametrize("peer", ["127.0.0.1", "127.5.5.5", "::1", "::ffff:127.0.0.1"])
def test_every_loopback_peer_passes(peer: str) -> None:
    response = client((peer, 50000)).put("/write", json={"value": 1}, headers=WRITE_HEADERS)

    assert response.status_code == 200


# --- writes that are refused ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no header"),
        pytest.param({"X-Requested-With": "XMLHttpRequest"}, id="wrong value"),
        pytest.param({"X-Requested-With": "PREV"}, id="wrong case"),
        pytest.param(WRITE_HEADERS | {"Origin": "https://evil.example"}, id="other site"),
        pytest.param(WRITE_HEADERS | {"Origin": "http://localhost:5173"}, id="dev server"),
        pytest.param(WRITE_HEADERS | {"Origin": "https://127.0.0.1:8765"}, id="https scheme"),
        pytest.param(WRITE_HEADERS | {"Origin": "null"}, id="null origin"),
        pytest.param(WRITE_HEADERS | {"Origin": ""}, id="empty origin"),
    ],
)
def test_a_write_without_the_header_or_from_another_origin_is_refused(
    headers: dict[str, str],
) -> None:
    assert_refused(client().put("/write", json={"value": 1}, headers=headers))
    assert_refused(client().delete("/write", headers=headers))


@pytest.mark.parametrize(
    "peer",
    [
        pytest.param("192.168.1.5", id="LAN"),
        pytest.param("::ffff:192.168.1.5", id="IPv4-mapped LAN"),
        pytest.param("10.0.0.1", id="private"),
        pytest.param("testclient", id="not an IP"),
        pytest.param("0.0.0.0", id="unspecified"),  # noqa: S104 - a peer value, not a bind
    ],
)
def test_a_write_from_a_peer_that_isnt_loopback_is_refused(peer: str) -> None:
    assert_refused(client((peer, 50000)).put("/write", json={"value": 1}, headers=WRITE_HEADERS))


def test_a_forwarded_for_header_cant_make_a_lan_peer_local() -> None:
    headers = WRITE_HEADERS | {"X-Forwarded-For": "127.0.0.1", "Forwarded": "for=127.0.0.1"}

    assert_refused(client(LAN_PEER).put("/write", json={"value": 1}, headers=headers))


@pytest.mark.parametrize(
    "client_value",
    [None, ("testclient", 50000), ("", 0), ("not-an-ip", 1)],
    ids=["no client", "testclient", "empty", "hostname"],
)
def test_a_missing_or_non_ip_peer_is_refused_not_an_error(client_value: Any) -> None:
    scope = {"type": "http", "headers": [], "client": client_value, "app": guarded_app()}

    with pytest.raises(CrossSiteRequestError) as caught:
        require_local_peer(Request(scope))

    assert caught.value.message == CROSS_SITE


@pytest.mark.parametrize(
    ("host", "origin"),
    [
        pytest.param("evil.example:8765", "http://evil.example:8765", id="rebound host"),
        pytest.param("127.0.0.1:8765", "http://127.0.0.1:8765.evil.example", id="suffix"),
        pytest.param("127.0.0.1:8765", "http://127.0.0.1:9999", id="other port"),
        pytest.param("127.0.0.1:8765", "http://127.0.0.1", id="no port"),
    ],
)
def test_origin_is_matched_to_settings_never_to_the_host_header(host: str, origin: str) -> None:
    open_app = local_client(guarded_app(allowed_hosts=["*"]), client=LOOPBACK_PEER)

    response = open_app.put(
        "/write", json={"value": 1}, headers=WRITE_HEADERS | {"Host": host, "Origin": origin}
    )

    assert_refused(response)


def test_expected_origins_come_from_the_allowed_hosts_and_port() -> None:
    settings = Settings(host="0.0.0.0", port=9000)  # noqa: S104 - checks a LAN bind's origins

    assert expected_origins(settings) == frozenset(
        {
            "http://0.0.0.0:9000",
            "http://127.0.0.1:9000",
            "http://[::1]:9000",
            "http://localhost:9000",
        }
    )


# --- reads ---------------------------------------------------------------------------------------


def test_a_read_from_this_computer_needs_no_header() -> None:
    assert client().get("/read").json() == {"read": "ok"}


def test_a_read_from_the_lan_is_refused() -> None:
    assert_refused(client(LAN_PEER).get("/read"))


# --- the guard runs before the body is checked ---------------------------------------------------


def test_a_cross_site_write_with_an_invalid_body_gets_403_not_422() -> None:
    response = client().put(
        "/write",
        json={"value": "not a number", "extra": True},
        headers={"Origin": "https://evil.example"},
    )

    assert_refused(response)


def test_malformed_json_gets_422_without_echoing_it() -> None:
    canary = make_canary()

    response = client().put(
        "/write",
        content=f'{{"value": "{canary}',
        headers=WRITE_HEADERS | {"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert canary not in response.text


def test_a_preflight_gets_no_cors_allow_origin() -> None:
    response = client().options(
        "/write",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "x-requested-with",
        },
    )

    assert "access-control-allow-origin" not in response.headers
