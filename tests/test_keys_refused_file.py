"""A key file others could open is never used, rewritten or removed, and doesn't stop the runner."""

import logging
from pathlib import Path

import pytest

from pr_evidence_reviewer.keys.store import KEY_FILE_NAME
from tests.client import local_client
from tests.keys.builders import make_key
from tests.test_keys_api import LOCAL_PEER, WRITE, api, keys_app, widen


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_a_write_to_a_widened_file_is_409_and_leaves_it_byte_identical(
    tmp_path: Path, method: str
) -> None:
    client = api(tmp_path)
    stored = make_key()
    assert client.put("/api/keys/openai", json={"key": stored}, headers=WRITE).status_code == 200
    path = tmp_path / KEY_FILE_NAME
    widen(path)
    before = path.read_bytes()

    if method == "PUT":
        response = client.put("/api/keys/openai", json={"key": make_key()}, headers=WRITE)
    else:
        response = client.delete("/api/keys/openai", headers=WRITE)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "key_store_unsafe"
    assert stored not in response.text
    assert path.read_bytes() == before


def test_a_widened_file_at_startup_is_logged_by_code_and_the_runner_still_starts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    api(tmp_path).put("/api/keys/gemini", json={"key": make_key()}, headers=WRITE)
    widen(tmp_path / KEY_FILE_NAME)
    caplog.clear()

    with (
        caplog.at_level(logging.WARNING),
        local_client(keys_app(tmp_path), client=LOCAL_PEER) as client,
    ):
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/keys").status_code == 409

    loaded = [r for r in caplog.records if r.getMessage() == "API keys not loaded"]
    assert [getattr(r, "error", None) for r in loaded] == ["key_store_unsafe"]
    refused = [r for r in caplog.records if r.getMessage() == "Key file refused"]
    assert {getattr(r, "reason", None) for r in refused} == {"wider"}
    assert str(tmp_path) not in caplog.text
