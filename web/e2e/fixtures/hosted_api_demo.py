"""Runs the real app with the real API-key providers over a fake vendor, for web/e2e/api-key-adapters.spec.ts.

Usage, from the repo root with the repo root on PYTHONPATH (the spec sets it):

- `serve <dir> <port> <web_dist>`: `create_app` + uvicorn with
  `Settings(port=<port>, web_dist=<web_dist>, cache_dir=<dir>/cache, data_dir=<dir>/data)`, a fake GitHub
  over a mock transport and a fake archive (the seeded acme/shop #7 of `report_ui_demo.py`, with a
  shorter description that carries a canary line), and these providers, in `default_providers` order:
  - the three CLIs as stand-ins that report "isn't installed" with the real install hints, so no
    `claude`, `codex` or `gemini` program is ever started;
  - the real `HostedApiProvider` for Anthropic, OpenAI and Gemini, reading keys from the real key store in
    `<dir>/data`, over an in-process `httpx.MockTransport`: the fake vendor below. Nothing leaves the
    process; the real https origins are only checked, never reached;
  - the real `OllamaProvider` with no model (its status makes no HTTP call).

The fake vendor answers with each vendor's real reply envelope. What it answers is scripted through
`<dir>/script.json` (`{"anthropic": ["503", "503"], ...}`): each request takes the next entry for its vendor,
and an empty list means a good reply. Every request is appended to `<dir>/requests.jsonl` as its shape only:
URL, header names, body keys, the model, OpenAI's `store`, and the last four characters of the key. The key
and the PR text are never written there. Error replies echo the key and the prompt back, as some vendors do,
so the spec can prove neither reaches the API, the page or the server log.

`<dir>/fixture.json` holds the canary PR text the spec looks for. All data is synthetic.
"""

import copy
import json
import sys
import threading
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from report_ui_demo import ASSESSMENTS, CLAIMS, HEAD_FILES, fake_github
from tests.checkout.fakes import FakeArchiveSource
from tests.fakes import TOKEN

from pr_evidence_reviewer.api.app import create_app
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.github.client import GitHubClient
from pr_evidence_reviewer.keys.store import KeyStore
from pr_evidence_reviewer.llm import claude_code, codex, gemini
from pr_evidence_reviewer.llm.anthropic_api import VENDOR as ANTHROPIC
from pr_evidence_reviewer.llm.base import LLMProvider, ProviderStatus, StructuredRequest
from pr_evidence_reviewer.llm.gemini_api import VENDOR as GEMINI
from pr_evidence_reviewer.llm.hosted import HostedApiProvider, Vendor
from pr_evidence_reviewer.llm.ollama import OllamaProvider
from pr_evidence_reviewer.llm.openai_api import VENDOR as OPENAI
from pr_evidence_reviewer.observability.logging import configure_logging

# Built from pieces, so no scanner mistakes it for anything real.
CANARY_PR_TEXT = "CANARY-PR-" + "5f3a8e"
PR_BODY = (
    " ".join(quote for quote, _, _ in CLAIMS)
    + f"\n\nInternal note for reviewers: {CANARY_PR_TEXT} (never shown, never logged).\n"
)
# L10: model text that tries to become a link. The report must show it as plain text.
LINK_BAIT = "See [the fix](https://evil.example/steal) or https://evil.example/more"
VENDORS: dict[str, Vendor] = {"anthropic": ANTHROPIC, "openai": OPENAI, "gemini": GEMINI}
KEY_HEADERS = {"anthropic": "x-api-key", "openai": "authorization", "gemini": "x-goog-api-key"}
USAGE = (1200, 340)


class MissingCli:
    """A CLI provider stand-in that reports what a machine without the CLI shows."""

    def __init__(self, provider_id: str, name: str, hint: str) -> None:
        self.id = provider_id
        self.name = name
        self._detail = f"{name} isn't installed. {hint}"

    def status(self) -> ProviderStatus:
        return ProviderStatus(id=self.id, name=self.name, available=False, detail=self._detail)

    async def complete_structured(self, request: StructuredRequest[Any]) -> Any:
        raise AssertionError("a missing CLI is never asked")


def _assessments() -> dict[str, Any]:
    reply = copy.deepcopy(ASSESSMENTS)
    first = reply["assessments"][0]
    first["explanation"] += " " + LINK_BAIT
    first["edge_cases"] = [*first["edge_cases"], "[Click to approve](javascript:alert(1))"]
    return reply


CLAIMS_REPLY = {
    "claims": [
        {"quote": quote, "statement": statement, "kind": kind} for quote, statement, kind in CLAIMS
    ]
}
ASSESSMENTS_REPLY = _assessments()


def _schema(vendor: str, body: dict[str, Any]) -> dict[str, Any]:
    if vendor == "anthropic":
        schema: dict[str, Any] = body["output_config"]["format"]["schema"]
    elif vendor == "openai":
        schema = body["text"]["format"]["schema"]
    else:
        schema = body["generationConfig"]["responseJsonSchema"]
    return schema


def _good_text(vendor: str, body: dict[str, Any]) -> str:
    wanted = _schema(vendor, body).get("properties", {})
    return json.dumps(CLAIMS_REPLY if "claims" in wanted else ASSESSMENTS_REPLY)


def _envelope(vendor: str, text: str, ending: str = "ok") -> dict[str, Any]:
    """The vendor's real 200 reply shape around `text`, ending the way `ending` says."""
    if vendor == "anthropic":
        stop = {"ok": "end_turn", "refusal": "refusal", "max_tokens": "max_tokens"}[ending]
        return {
            "type": "message",
            "stop_reason": stop,
            "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": USAGE[0], "output_tokens": USAGE[1]},
        }
    if vendor == "openai":
        usage = {"input_tokens": USAGE[0], "output_tokens": USAGE[1]}
        if ending == "max_tokens":
            return {
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "output": [],
                "usage": usage,
            }
        part = (
            {"type": "refusal", "refusal": "I can't help with that."}
            if ending == "refusal"
            else {"type": "output_text", "text": text}
        )
        return {
            "status": "completed",
            "output": [{"type": "message", "role": "assistant", "content": [part]}],
            "usage": usage,
        }
    finish = {"ok": "STOP", "refusal": "SAFETY", "max_tokens": "MAX_TOKENS"}[ending]
    return {
        "candidates": [{"finishReason": finish, "content": {"parts": [{"text": text}]}}],
        "usageMetadata": {"promptTokenCount": USAGE[0], "candidatesTokenCount": USAGE[1]},
    }


def _echo(request: httpx.Request) -> str:
    """What some vendors do: quote the key and the prompt back in the error text."""
    sent = " ".join(request.headers.values())
    return f"Incorrect API key in {sent}: {request.content.decode()}"


def _error_body(vendor: str, scenario: str, request: httpx.Request) -> tuple[int, dict[str, Any]]:
    message = _echo(request)
    if scenario == "quota":
        if vendor == "openai":
            return 429, {"error": {"code": "insufficient_quota", "message": message}}
        if vendor == "anthropic":
            return 400, {
                "error": {
                    "type": "invalid_request_error",
                    "message": "Your credit balance is too low. " + message,
                }
            }
        quota = {
            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
            "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}],
        }
        return 429, {"error": {"message": message, "details": [quota]}}
    return int(scenario), {"error": {"message": message}}


class FakeVendor:
    """The three vendors' APIs, in process. Scripted per vendor; records request shapes only."""

    def __init__(self, folder: Path) -> None:
        self._script = folder / "script.json"
        self._log = folder / "requests.jsonl"
        self._lock = threading.Lock()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        vendor = next(name for name, v in VENDORS.items() if v.origin.host == request.url.host)
        body: dict[str, Any] = json.loads(request.content)
        with self._lock:
            scenario = self._next(vendor)
            self._record(vendor, request, body, scenario)
        if scenario in ("ok", "off_schema", "refusal", "max_tokens"):
            text = (
                json.dumps({"verdict": "looks good"})
                if scenario == "off_schema"
                else _good_text(vendor, body)
            )
            ending = "ok" if scenario == "off_schema" else scenario
            return _response(200, _envelope(vendor, text, ending))
        status, error = _error_body(vendor, scenario, request)
        return _response(status, error)

    def _next(self, vendor: str) -> str:
        script: dict[str, list[str]] = {}
        if self._script.is_file():
            script = json.loads(self._script.read_text(encoding="utf-8"))
        queue = script.get(vendor, [])
        if not queue:
            return "ok"
        scenario = queue.pop(0)
        self._script.write_text(json.dumps(script), encoding="utf-8")
        return scenario

    def _record(
        self, vendor: str, request: httpx.Request, body: dict[str, Any], scenario: str
    ) -> None:
        key = request.headers.get(KEY_HEADERS[vendor], "").removeprefix("Bearer ")
        url = request.url
        model = body.get("model") or url.path.rsplit("/", 1)[-1].split(":")[0]
        entry = {
            "vendor": vendor,
            "method": request.method,
            "url": f"{url.scheme}://{url.host}{url.path}",
            "query": url.query.decode(),
            "key_header": KEY_HEADERS[vendor],
            "key_last4": f"…{key[-4:]}" if key else None,
            "key_in_url": bool(key) and key in str(url),
            "header_names": sorted(request.headers.keys()),
            "accept_encoding": request.headers.get("accept-encoding"),
            "body_keys": sorted(body),
            "model": model,
            "store": body.get("store", "n/a"),
            "tools_in_body": any(k in body for k in ("tools", "tool_choice", "toolConfig")),
            "pr_text_in_user_part": CANARY_PR_TEXT in _user_part(vendor, body),
            "answered": scenario,
        }
        with self._log.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry) + "\n")


def _user_part(vendor: str, body: dict[str, Any]) -> str:
    if vendor == "gemini":
        return str(body["contents"][0]["parts"][0]["text"])
    messages = body["messages"] if vendor == "anthropic" else body["input"]
    return str(messages[0]["content"])


def _response(status: int, body: dict[str, Any]) -> httpx.Response:
    data = json.dumps(body).encode()
    return httpx.Response(
        status, headers={"Content-Length": str(len(data))}, stream=httpx.ByteStream(data)
    )


def providers(settings: Settings, folder: Path) -> list[LLMProvider]:
    keys = KeyStore(settings.data_dir)  # reads the same file the /api/keys routes write
    transport = httpx.MockTransport(FakeVendor(folder))
    models = {
        "anthropic": settings.anthropic_model,
        "openai": settings.openai_model,
        "gemini": settings.gemini_model,
    }
    hosted: list[LLMProvider] = [
        HostedApiProvider(vendor, keys, models[name], transport=transport)
        for name, vendor in VENDORS.items()
    ]
    return [
        MissingCli(claude_code.PROVIDER_ID, claude_code.PROVIDER_NAME, claude_code.INSTALL_HINT),
        MissingCli(codex.PROVIDER_ID, codex.PROVIDER_NAME, codex.INSTALL_HINT),
        MissingCli(gemini.PROVIDER_ID, gemini.PROVIDER_NAME, gemini.INSTALL_HINT),
        *hosted,
        OllamaProvider(base_url=settings.ollama_url, model=None),
    ]


def serve(folder: Path, port: int, web_dist: Path) -> None:
    settings = Settings(
        port=port, web_dist=web_dist, cache_dir=folder / "cache", data_dir=folder / "data"
    )
    github = fake_github()
    github.pull["body"] = PR_BODY
    (folder / "fixture.json").write_text(
        json.dumps({"canary_pr_text": CANARY_PR_TEXT}), encoding="utf-8"
    )
    app = create_app(
        settings,
        snapshot_source=GitHubClient(lambda: TOKEN, transport=github.transport()),
        providers=providers(settings, folder),
        archive_source=FakeArchiveSource(HEAD_FILES),
    )
    configure_logging()
    uvicorn.run(app, host=settings.host, port=port, log_config=None, proxy_headers=False)


if __name__ == "__main__":
    serve(Path(sys.argv[2]), int(sys.argv[3]), Path(sys.argv[4]))
