"""Runs the real app for web/e2e/background-jobs.spec.ts, with fakes only.

Usage, from the repo root with the repo root on PYTHONPATH (the spec sets it):

- `serve <dir> <port>`: `create_app` + uvicorn with `Settings(cache_dir=<dir>/cache, data_dir=<dir>/data)`
  and the test-only constructor seams: a fake GitHub over a mock transport, a fake archive source and a
  slow fake provider. The provider waits a little before each answer so a poller can see the steps
  advance. No real GitHub, `gh`, `claude`, `codex` or `gemini` is ever called.
"""

import asyncio
import sys
from pathlib import Path

import uvicorn
from pydantic import BaseModel
from tests.checkout.fakes import FakeArchiveSource
from tests.fakes import TOKEN, FakeGitHub
from tests.test_verdicts_api import HEAD_FILES, REPLY

from pr_evidence_reviewer.api.app import create_app
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.github.client import GitHubClient
from pr_evidence_reviewer.llm.base import (
    ProviderStatus,
    StructuredRequest,
    StructuredResult,
    Usage,
    validate_output,
)
from pr_evidence_reviewer.observability.logging import configure_logging

CLAIMS_REPLY = {
    "claims": [
        {"quote": "Refunds are idempotent now.", "statement": "Refunds once.", "kind": "behavior"},
        {"quote": "Covered by tests.", "statement": "Tests cover it.", "kind": "test"},
    ]
}
CLAIMS_DELAY_SECONDS = 1.5
ASSESS_DELAY_SECONDS = 3.0


class SlowFakeProvider:
    """Answers every claims call and every assessment call with canned output, after a short wait."""

    id = "fake"
    name = "Fake model"

    def status(self) -> ProviderStatus:
        return ProviderStatus(id=self.id, name=self.name, available=True, detail="Ready.")

    async def complete_structured[T: BaseModel](
        self, request: StructuredRequest[T]
    ) -> StructuredResult[T]:
        if "claims" in request.output_type.model_fields:
            await asyncio.sleep(CLAIMS_DELAY_SECONDS)
            reply: object = CLAIMS_REPLY
        else:
            await asyncio.sleep(ASSESS_DELAY_SECONDS)
            reply = REPLY
        output = validate_output(reply, request.output_type, self.name)
        return StructuredResult(output=output, provider=self.id, model="fake-1", usage=Usage())


def serve(folder: Path, port: int) -> None:
    settings = Settings(port=port, cache_dir=folder / "cache", data_dir=folder / "data")
    app = create_app(
        settings,
        snapshot_source=GitHubClient(lambda: TOKEN, transport=FakeGitHub().transport()),
        providers=[SlowFakeProvider()],
        archive_source=FakeArchiveSource(HEAD_FILES),
    )
    configure_logging()
    uvicorn.run(app, host=settings.host, port=port, log_config=None, proxy_headers=False)


if __name__ == "__main__":
    serve(Path(sys.argv[2]), int(sys.argv[3]))
