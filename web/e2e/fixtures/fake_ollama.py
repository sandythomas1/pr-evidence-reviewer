"""A stand-in for Ollama's HTTP API, for the ollama-adapter e2e spec (web/e2e/ollama-adapter.spec.ts).

Standard library only, loopback only, never part of the pytest suite. It answers two routes:

- `GET /api/tags`: three installed models, in Ollama's own shape (nanosecond `modified_at`).
- `POST /api/show`: the model's trained context length, in `model_info` as Ollama reports it:
  131072 tokens, except `demo-8k` (8192), a small-context model that isn't listed in the tags.
- `POST /api/chat`: `demo-good` replies with valid claim-extraction JSON, `demo-chunked` sends the
  same reply as a plain chunked body, and `demo-small` replies with prose instead of JSON, like a small
  model that ignores `format`.

The "model" quotes each `- ` bullet of the PR description exactly as it received it, the way a real
model copies the text it was shown. Replies are never compressed and carry a Content-Length (or a plain
chunked body). Nothing is logged: request bodies hold the PR's text.

Run as a script, it prints `{"port": <n>}` on one line and serves until it's killed:
`uv run python web/e2e/fixtures/fake_ollama.py`.
"""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MAX_REQUEST_BYTES = 4 * 1024 * 1024
MODIFIED_AT = "2026-11-30T09:15:42.123456789Z"
CONTEXT_LENGTH = 131072
DEMO_MODELS = {"demo-good", "demo-small", "demo-chunked", "demo-8k"}
SMALL_CONTEXT = {"demo-8k": 8192}
INSTALLED = [
    {"name": "demo-good:latest", "size": 4_920_753_328, "modified_at": MODIFIED_AT},
    {"name": "demo-small:latest", "size": 397_821_319, "modified_at": MODIFIED_AT},
    {"name": "demo-chunked:latest", "size": 4_920_753_328, "modified_at": MODIFIED_AT},
]
PROSE_REPLY = "Sure! This PR adds retry with backoff to uploads, and it looks good to me."
DESCRIPTION_START = " DESCRIPTION>>>"
DESCRIPTION_END = " END DESCRIPTION>>>"


class FakeOllama(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.chat_requests: list[dict[str, Any]] = []
        self.show_requests: list[dict[str, Any]] = []

    @property
    def port(self) -> int:
        return int(self.server_address[1])


class _Handler(BaseHTTPRequestHandler):
    server: FakeOllama
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        """Silent: the default writes request lines to stderr."""

    def do_GET(self) -> None:
        if self.path != "/api/tags":
            self._send_json(404, {"error": "not found"})
            return
        self._send_json(200, {"models": INSTALLED})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        if self.path not in {"/api/chat", "/api/show"} or not 0 < length <= MAX_REQUEST_BYTES:
            self._send_json(404, {"error": "not found"})
            return
        body = json.loads(self.rfile.read(length))
        if self.path == "/api/show":
            self._show(body)
            return
        self.server.chat_requests.append(
            {
                "path": self.path,
                "accept_encoding": self.headers.get("Accept-Encoding"),
                "body": body,
            }
        )
        model = body.get("model", "")
        if model == "demo-small":
            self._send_json(200, _envelope(model, PROSE_REPLY))
        elif model in {"demo-good", "demo-chunked"}:
            reply = json.dumps({"claims": _claims(body["messages"][1]["content"])})
            self._send_json(200, _envelope(model, reply), chunked=model == "demo-chunked")
        else:
            self._send_json(404, {"error": f"model '{model}' not found"})

    def _show(self, body: dict[str, Any]) -> None:
        self.server.show_requests.append(body)
        model = str(body.get("model", "")).removesuffix(":latest")
        if model not in DEMO_MODELS:
            self._send_json(404, {"error": f"model '{model}' not found"})
            return
        info = {
            "general.architecture": "llama",
            "llama.context_length": SMALL_CONTEXT.get(model, CONTEXT_LENGTH),
        }
        self._send_json(200, {"details": {"family": "llama"}, "model_info": info})

    def _send_json(self, status: int, payload: object, *, chunked: bool = False) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for start in range(0, len(data), 64):
                piece = data[start : start + 64]
                self.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
        else:
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)


def _claims(user_content: str) -> list[dict[str, str]]:
    """Each bullet of the description, quoted exactly as the model was shown it."""
    start = user_content.find(DESCRIPTION_START)
    end = user_content.find(DESCRIPTION_END)
    description = user_content[start + len(DESCRIPTION_START) : end] if 0 <= start < end else ""
    bullets = [line[2:].strip() for line in description.splitlines() if line.startswith("- ")]
    return [{"quote": quote, "statement": quote, "kind": "behavior"} for quote in bullets]


def _envelope(model: str, content: str) -> dict[str, Any]:
    return {
        "model": model,
        "created_at": "2026-12-01T00:00:00Z",
        "message": {"role": "assistant", "content": content},
        "done": True,
        "done_reason": "stop",
        "prompt_eval_count": 412,
        "eval_count": 58,
    }


def start() -> FakeOllama:
    """A fake Ollama on a free loopback port, served from a daemon thread."""
    server = FakeOllama()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> None:
    server = FakeOllama()
    sys.stdout.write(json.dumps({"port": server.port}) + "\n")
    sys.stdout.flush()
    server.serve_forever()


if __name__ == "__main__":
    main()
