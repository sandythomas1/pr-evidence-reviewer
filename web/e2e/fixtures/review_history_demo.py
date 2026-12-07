"""Runs the real app, serving the built UI, for web/e2e/review-history.spec.ts, with fakes only.

Usage, from the repo root with the repo root on PYTHONPATH (the spec sets it):

- `serve <dir> <port> <web_dist>`: the same app as `report_ui_demo.py serve` (fake GitHub over a
  mock transport, fake archive, paced fake provider; `Settings(data_dir=<dir>/data, ...)`, so saved
  reviews go to `<dir>/data/history/history.sqlite3`), plus a head override for the seeded pull
  request: when `<dir>/head.json` exists, it is read on every GitHub request.
  - `{"sha": "<40 hex>"}`: GitHub reports that commit as the pull request's head ("new commits").
    Check runs and statuses for any commit are answered with the seeded ones, so a review of the
    moved head completes.
  - `{"fail": true}`: the pull request read fails with a GitHub 500 ("Couldn't check for new
    commits").
- `set-version <dir> <n | latest>`: sets `PRAGMA user_version` on that history database (run it with
  the server stopped). `99` makes it newer than this runner knows; `latest` puts it back.

No real GitHub, `gh`, `claude`, `codex` or `gemini` is ever called.
"""

import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from report_ui_demo import HEAD_FILES, PacedFakeProvider, fake_github
from tests.checkout.fakes import FakeArchiveSource
from tests.fakes import HEAD_SHA, TOKEN

from pr_evidence_reviewer.api.app import create_app
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.github.client import GitHubClient
from pr_evidence_reviewer.history.migrations import MIGRATIONS
from pr_evidence_reviewer.observability.logging import configure_logging

HEAD_FILE = "head.json"
REPO = "/repos/acme/shop"
PULL = f"{REPO}/pulls/7"
_COMMIT_PATH = re.compile(rf"{REPO}/commits/([0-9a-f]{{40}})/(check-runs|status)")


def _settings(folder: Path, port: int = 8765) -> Settings:
    return Settings(port=port, cache_dir=folder / "cache", data_dir=folder / "data")


def _head_override(folder: Path) -> dict[str, Any]:
    file = folder / HEAD_FILE
    if not file.is_file():
        return {}
    loaded = json.loads(file.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def github_transport(folder: Path) -> httpx.MockTransport:
    """The seeded fake GitHub, with the pull request's head taken from `<folder>/head.json`."""
    fake = fake_github()

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        override = _head_override(folder)
        if path == PULL and override.get("fail"):
            return httpx.Response(500, json={"message": "Server Error"})
        if path == PULL and isinstance(override.get("sha"), str):
            pull = {**fake.pull, "head": {**fake.pull["head"], "sha": override["sha"]}}
            return httpx.Response(200, json=pull)
        commit = _COMMIT_PATH.fullmatch(path)
        if commit is not None and commit.group(1) != HEAD_SHA:
            seeded = request.url.copy_with(path=f"{REPO}/commits/{HEAD_SHA}/{commit.group(2)}")
            request = httpx.Request(request.method, seeded)
        return fake.transport().handle_request(request)

    return httpx.MockTransport(handle)


def serve(folder: Path, port: int, web_dist: Path) -> None:
    settings = Settings(
        port=port, web_dist=web_dist, cache_dir=folder / "cache", data_dir=folder / "data"
    )
    app = create_app(
        settings,
        snapshot_source=GitHubClient(lambda: TOKEN, transport=github_transport(folder)),
        providers=[PacedFakeProvider(folder)],
        archive_source=FakeArchiveSource(HEAD_FILES),
    )
    configure_logging()
    uvicorn.run(app, host=settings.host, port=port, log_config=None, proxy_headers=False)


def set_version(folder: Path, version: str) -> None:
    wanted = len(MIGRATIONS) if version == "latest" else int(version)
    with closing(sqlite3.connect(_settings(folder).history_path)) as conn:
        conn.execute(f"PRAGMA user_version = {wanted}")
        conn.commit()


if __name__ == "__main__":
    command, where = sys.argv[1], Path(sys.argv[2])
    if command == "serve":
        serve(where, int(sys.argv[3]), Path(sys.argv[4]))
    elif command == "set-version":
        set_version(where, sys.argv[3])
    else:
        raise SystemExit(f"unknown command: {command}")
