"""/api/keys: list, set, replace and remove keys; nothing but the last four characters ever leaves."""

import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from pr_evidence_reviewer.api.app import create_app
from pr_evidence_reviewer.api.guards import CROSS_SITE
from pr_evidence_reviewer.api.web import SECURITY_HEADERS
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.fs.owner_only import read_owner_only, write_owner_only
from pr_evidence_reviewer.keys.store import (
    CORRUPT,
    INVALID_KEY,
    KEY_FILE_NAME,
    MAX_FILE_BYTES,
    UNSAFE_POSIX,
    UNSAFE_WINDOWS,
    KeyProvider,
    KeyStore,
)
from pr_evidence_reviewer.observability.redaction import redact
from tests.client import local_client
from tests.keys.builders import make_canary, make_key

LOCAL_PEER = ("127.0.0.1", 50000)
LAN_PEER = ("192.168.1.5", 50000)
WRITE = {"X-Requested-With": "prev"}


def keys_app(data_dir: Path) -> FastAPI:
    return create_app(Settings(data_dir=data_dir, web_dist=data_dir / "no-ui"), providers=[])


def api(data_dir: Path, peer: tuple[str, int] = LOCAL_PEER) -> TestClient:
    return local_client(keys_app(data_dir), client=peer)


def statuses(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/api/keys")
    assert response.status_code == 200
    keys: list[dict[str, Any]] = response.json()["keys"]
    return keys


def key_file(data_dir: Path) -> bytes | None:
    return read_owner_only(data_dir / KEY_FILE_NAME, MAX_FILE_BYTES)


def leaked(response: httpx.Response, secret: str) -> bool:
    headers = " ".join(f"{name}: {value}" for name, value in response.headers.items())
    return secret in response.text or secret in headers


def logged(caplog: pytest.LogCaptureFixture, secret: str) -> bool:
    return any(
        secret in record.getMessage() or secret in repr(record.__dict__)
        for record in caplog.records
    )


# --- list ----------------------------------------------------------------------------------------


def test_list_shows_every_provider_in_order_and_is_not_cached(tmp_path: Path) -> None:
    response = api(tmp_path).get("/api/keys")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "keys": [
            {"provider": "anthropic", "is_set": False, "last_four": None},
            {"provider": "openai", "is_set": False, "last_four": None},
            {"provider": "gemini", "is_set": False, "last_four": None},
        ]
    }


def test_list_from_another_machine_is_refused(tmp_path: Path) -> None:
    response = api(tmp_path, LAN_PEER).get("/api/keys")

    assert response.status_code == 403
    assert response.json()["error"] == {"code": "cross_site_refused", "message": CROSS_SITE}


# --- set, replace, remove ------------------------------------------------------------------------


def test_a_set_key_shows_only_its_last_four(tmp_path: Path) -> None:
    client = api(tmp_path)
    key = make_key()

    response = client.put("/api/keys/openai", json={"key": key}, headers=WRITE)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"provider": "openai", "is_set": True, "last_four": key[-4:]}
    assert statuses(client)[1] == response.json()
    assert not leaked(response, key[:-4])


def test_a_replaced_key_changes_its_last_four(tmp_path: Path) -> None:
    client = api(tmp_path)
    client.put("/api/keys/gemini", json={"key": make_key("a")}, headers=WRITE)
    second = make_key("b")

    client.put("/api/keys/gemini", json={"key": second}, headers=WRITE)

    assert statuses(client)[2]["last_four"] == second[-4:]


def test_delete_is_idempotent_and_unsets_the_key(tmp_path: Path) -> None:
    client = api(tmp_path)
    client.put("/api/keys/anthropic", json={"key": make_key()}, headers=WRITE)

    first = client.delete("/api/keys/anthropic", headers=WRITE)
    second = client.delete("/api/keys/anthropic", headers=WRITE)

    assert (first.status_code, second.status_code) == (204, 204)
    assert first.content == b""
    assert statuses(client)[0] == {"provider": "anthropic", "is_set": False, "last_four": None}


@pytest.mark.parametrize("method", ["put", "delete"])
def test_an_unknown_provider_is_422(tmp_path: Path, method: str) -> None:
    response = api(tmp_path).request(
        method, "/api/keys/mistral", json={"key": make_key()}, headers=WRITE
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


# --- bodies that are refused, and never echoed or logged (threat T5) -----------------------------


def refused_bodies(canary: str) -> dict[str, dict[str, Any]]:
    return {
        "malformed JSON": {"content": f'{{"key": "{canary}', "code": "invalid_request"},
        "extra field": {"json": {"key": canary, "x": 1}, "code": "invalid_request"},
        "non-string key": {"json": {"key": 123}, "code": "invalid_request"},
        "key in the wrong field": {"json": {"value": canary}, "code": "invalid_request"},
        "missing body": {"code": "invalid_request"},
        "key with a space": {"json": {"key": f"{canary} {canary}"}, "code": "invalid_api_key"},
        "key too short": {"json": {"key": canary[:11]}, "code": "invalid_api_key"},
        "key as a field name": {"json": {canary: 1}, "code": "invalid_request"},
        "identifier-shaped key as a field name": {
            "json": {"key": "x" * 20, canary.replace("-", "_"): 1},
            "code": "invalid_request",
        },
    }


@pytest.mark.parametrize("variant", sorted(refused_bodies("x")))
def test_a_refused_body_is_422_and_never_echoed_or_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, variant: str
) -> None:
    canary = make_canary()
    case = refused_bodies(canary)[variant]
    code = case.pop("code")
    headers = WRITE | ({"Content-Type": "application/json"} if "content" in case else {})

    with caplog.at_level(logging.DEBUG):
        response = api(tmp_path).put("/api/keys/openai", headers=headers, **case)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    if code == "invalid_api_key":
        assert response.json()["error"]["message"] == INVALID_KEY
    assert not leaked(response, canary)
    assert not leaked(response, canary[:11])
    assert not leaked(response, canary.replace("-", "_"))
    assert not logged(caplog, canary)
    assert key_file(tmp_path) is None


def test_the_openapi_schema_has_no_example_key(tmp_path: Path) -> None:
    response = api(tmp_path).get("/openapi.json")

    schema = response.json()["components"]["schemas"]["SetKeyRequest"]
    assert schema["properties"]["key"]["format"] == "password"
    assert schema["properties"]["key"]["writeOnly"] is True
    assert schema["additionalProperties"] is False
    assert "example" not in response.text
    assert "examples" not in json.dumps(schema)


# --- cross-site writes ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [{}, WRITE | {"Origin": "https://evil.example"}],
    ids=["no header", "other site"],
)
def test_a_cross_site_write_leaves_the_file_byte_identical(
    tmp_path: Path, headers: dict[str, str]
) -> None:
    client = api(tmp_path)
    client.put("/api/keys/openai", json={"key": make_key()}, headers=WRITE)
    before = key_file(tmp_path)

    put = client.put("/api/keys/openai", json={"key": make_key("z")}, headers=headers)
    delete = client.delete("/api/keys/openai", headers=headers)

    assert (put.status_code, delete.status_code) == (403, 403)
    assert key_file(tmp_path) == before


def test_a_write_from_another_machine_is_refused(tmp_path: Path) -> None:
    response = api(tmp_path, LAN_PEER).put(
        "/api/keys/openai",
        json={"key": make_key()},
        headers=WRITE | {"X-Forwarded-For": "127.0.0.1"},
    )

    assert response.status_code == 403
    assert key_file(tmp_path) is None


# --- a refused or damaged file -------------------------------------------------------------------


def widen(path: Path) -> None:
    if sys.platform == "win32":
        executable = shutil.which("icacls")
        if executable is None:
            pytest.skip("icacls isn't on PATH")
        subprocess.run(  # noqa: S603 - fixed executable, test-owned arguments
            [executable, str(path), "/grant", "*S-1-1-0:(R)"], capture_output=True, check=True
        )
    else:
        path.chmod(0o644)


def test_a_widened_file_is_409_with_the_fix_it_message(tmp_path: Path) -> None:
    client = api(tmp_path)
    client.put("/api/keys/openai", json={"key": make_key()}, headers=WRITE)
    widen(tmp_path / KEY_FILE_NAME)

    response = client.get("/api/keys")

    unsafe = UNSAFE_WINDOWS if sys.platform == "win32" else UNSAFE_POSIX
    assert response.status_code == 409
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["error"] == {
        "code": "key_store_unsafe",
        "message": unsafe.format(path=tmp_path / KEY_FILE_NAME),
    }


def test_a_damaged_file_is_409_and_isnt_overwritten(tmp_path: Path) -> None:
    write_owner_only(tmp_path / KEY_FILE_NAME, b"{not json")
    client = api(tmp_path)

    listed = client.get("/api/keys")
    put = client.put("/api/keys/openai", json={"key": make_key()}, headers=WRITE)

    for response in (listed, put):
        assert response.status_code == 409
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["error"] == {
            "code": "key_store_corrupt",
            "message": CORRUPT.format(path=tmp_path / KEY_FILE_NAME),
        }
    assert key_file(tmp_path) == b"{not json"


# --- startup -------------------------------------------------------------------------------------


def test_startup_registers_stored_keys_with_the_log_redactor(tmp_path: Path) -> None:
    key = make_key()
    KeyStore(tmp_path, register=lambda value: None).set(KeyProvider.GEMINI, SecretStr(key))
    assert key in redact(f"using {key}")

    with local_client(keys_app(tmp_path), client=LOCAL_PEER) as client:
        assert client.get("/api/health").status_code == 200

    assert key not in redact(f"using {key}")


def test_a_damaged_file_at_startup_is_logged_by_code_and_the_runner_still_starts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_owner_only(tmp_path / KEY_FILE_NAME, b"[]")

    with caplog.at_level(logging.WARNING), local_client(keys_app(tmp_path)) as client:
        assert client.get("/api/health").status_code == 200

    loaded = [r for r in caplog.records if r.getMessage() == "API keys not loaded"]
    assert [getattr(r, "error", None) for r in loaded] == ["key_store_corrupt"]
    assert str(tmp_path) not in caplog.text


def test_create_app_builds_the_key_store_on_the_data_dir(tmp_path: Path) -> None:
    store = keys_app(tmp_path).state.keys

    assert isinstance(store, KeyStore)
    assert store.get(KeyProvider.OPENAI) is None
    assert not os.path.lexists(tmp_path / KEY_FILE_NAME)


# --- leak sweep ----------------------------------------------------------------------------------


def test_no_response_or_log_line_holds_more_than_a_keys_last_four(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    keys = {provider: make_key(provider.value[0]) for provider in KeyProvider}
    responses: list[httpx.Response] = []

    with caplog.at_level(logging.DEBUG), local_client(keys_app(tmp_path), client=LOCAL_PEER) as c:
        for provider, key in keys.items():
            responses.append(c.put(f"/api/keys/{provider}", json={"key": key}, headers=WRITE))
        responses.append(c.get("/api/keys"))
        responses.append(c.delete("/api/keys/openai", headers=WRITE))
        responses.append(c.get("/api/keys"))

    for key in keys.values():
        assert not any(leaked(response, key[:-4]) for response in responses)
        assert not logged(caplog, key[:-4])


# --- security audit fixes ------------------------------------------------------------------------


def test_an_unexpected_field_is_named_as_such(tmp_path: Path) -> None:
    """Audit F1: with extra="forbid", the 422 never echoes a field name the body made up."""
    canary = make_canary()

    response = api(tmp_path).put("/api/keys/openai", json={canary: 1}, headers=WRITE)

    assert response.json()["error"] == {
        "code": "invalid_request",
        "message": "Check these fields: key, unexpected field.",
    }


def test_an_unexpected_error_is_not_cached_and_keeps_the_security_headers(
    tmp_path: Path,
) -> None:
    """Audit F4: the 500 from an unhandled error skips the app's middleware."""

    class BrokenStore:
        def statuses(self) -> list[Any]:
            raise RuntimeError("unexpected")

    app = keys_app(tmp_path)
    app.state.keys = BrokenStore()

    response = local_client(app, client=LOCAL_PEER, raise_server_exceptions=False).get("/api/keys")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert response.headers["cache-control"] == "no-store"
    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name] == value
