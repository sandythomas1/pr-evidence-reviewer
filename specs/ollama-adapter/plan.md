# Plan: Ollama adapter with a structured-output capability check (#20)

> **Phase:** Plan · **Status:** draft · **Date:** 2026-12-01 · Architect (overnight run)
> The *how* for `spec.md` (FR1–FR9, AC1–AC4). No DECISION NEEDED: every choice below is reversible and inside the spec.

## Summary
A new `llm/ollama.py` adds `OllamaProvider` (id `ollama`, name "Ollama"). It talks to Ollama's HTTP API with
`httpx` only. Base URL, model and a non-loopback opt-in are `Settings` fields set by three `prev serve` flags.
They are validated once, at startup. A non-loopback host is refused unless the person opts in. The URL is
fixed when the provider is built, and nothing in a request can change it. `complete_structured` POSTs
`/api/chat` with `format` = the request's JSON Schema, `stream: false` and temperature 0. It reads at most
2 MiB of raw bytes and validates `message.content` with `validate_output`. Any failure becomes a fixed,
user-safe error. `status()` stays synchronous and makes one bounded `GET /api/tags`, with a 1 s timeout and
no cache. The two async handlers that call `select_provider` now run it in a worker thread, so no status
probe blocks the event loop. `GET /api/providers/ollama/models` lists the installed models and returns a
200 empty state when Ollama is down. All HTTP in tests goes through `httpx.MockTransport`.

## Architecture
```
prev serve --ollama-url/--ollama-model/--ollama-allow-remote
   └─ cli._serve: ollama_endpoint(...) ── invalid ──> stderr message, exit 2 (server never starts)
        └─ create_app(settings) ─> providers = [ClaudeCode, Codex, GeminiCli, OllamaProvider(settings…)]
POST /api/claims|/api/verdicts (async) ─> await resolve_provider(...)  # to_thread(select_provider)
        └─ OllamaProvider.status()  ── httpx.Client  GET {base}/api/tags   (1 s, 1 MiB cap)
        └─ OllamaProvider.complete_structured() ── httpx.AsyncClient POST {base}/api/chat (300 s, 2 MiB cap)
GET /api/providers (sync def, threadpool) ─> status() of each provider
GET /api/providers/ollama/models (sync def) ─> OllamaProvider.installed_models()
```
- **`llm/ollama.py`** (new) holds the URL/model validation (`ollama_endpoint`, `OllamaSettingsError`),
  `InstalledModel`, `OllamaProvider` with `status`, `installed_models` and `complete_structured`, and the
  private parsing helpers. The adapter owns everything about Ollama, the same way `gemini.py` does.
- **`config.py`** adds `ollama_url: str = DEFAULT_OLLAMA_URL` (`"http://127.0.0.1:11434"`),
  `ollama_model: str | None = None` and `ollama_allow_remote: bool = False`. `Settings` stays a plain frozen
  dataclass. Validation lives in `llm/ollama.py`, and both the CLI and the provider constructor call it.
- **`cli.py`** adds `--ollama-url` (default `DEFAULT_OLLAMA_URL`), `--ollama-model` (default None) and
  `--ollama-allow-remote` (`store_true`), wired through `dataclasses.replace` like `--host` and `--port`.
- **`api/app.py`** appends `OllamaProvider(base_url=settings.ollama_url, model=settings.ollama_model,
  allow_remote=settings.ollama_allow_remote)` to the default provider list, after the CLIs.
- **`llm/selection.py`** adds `async def resolve_provider(providers, provider_id)`, which returns
  `await asyncio.to_thread(select_provider, providers, provider_id)`. `api/claims.py` and `api/verdicts.py`
  call it instead of `select_provider`. `asyncio.to_thread` copies contextvars, so the review id still
  reaches the logs. The `LLMProvider.status` docstring in `base.py` gains one line: "May do bounded blocking
  I/O. Async code calls it through `resolve_provider` or a thread."
- **`api/providers.py`** gets the models route (see API Contract), next to `GET /api/providers`.

### Config shape and URL validation (FR2, FR3)
**Flags only, no environment variables.** This follows the project's convention: `--host` and `--port` are
flags, and the codebase reads no `PREV_*` variables. Stored settings arrive with #21. An env var would add
a second config channel that's easy to set and forget. *Rejected:* reading Ollama's own `OLLAMA_HOST`,
which is a server bind address (often `0.0.0.0`), not a client URL.

`ollama_endpoint(raw_url, model, *, allow_remote) -> OllamaEndpoint(url: httpx.URL, model: str | None, remote: bool)`
raises `OllamaSettingsError(ValueError)` with a fixed message. The message never echoes the URL, which
could carry credentials. The rules, in order:
1. Parse with `urllib.parse.urlsplit` on the raw string. The raw string must contain no `@`, `?` or `#`,
   so an empty query or fragment is caught too. Scheme ∈ {`http`, `https`}. Host non-empty. Port valid if
   present (urlsplit's `.port` raises → refuse). Path is `""` or `"/"`, so the base URL is
   scheme://host[:port] with an optional trailing slash. A path would only matter for a reverse proxy,
   which is a remote setup and a non-goal.
2. **Loopback test, syntactic only, no DNS.** Lower-case the host and strip one trailing dot.
   - `localhost` → loopback.
   - Otherwise try `ipaddress.ip_address(host)` (brackets already removed by urlsplit). It's loopback if
     `is_loopback`, or if it's IPv6 with `ipv4_mapped` set and that address `is_loopback`. Python 3.12
     doesn't map `::ffff:127.0.0.1` for us. So 127.0.0.0/8 and ::1 pass.
   - Any other name (`ollama.local`, `localhost.example.com`, `127.0.0.1.nip.io`), `0.0.0.0` and numeric
     forms ipaddress rejects (`2130706433`) count as **non-loopback**.
   - Why no DNS: a name can resolve elsewhere later (rebinding, VPN split DNS), so a resolve-time check
     proves nothing at send time. Only literals and `localhost` (whose mapping belongs to the machine's
     owner) are trusted.
3. Non-loopback and `allow_remote` false → refuse with `NON_LOOPBACK`. Non-loopback and `allow_remote`
   true → accept with `remote=True`.
4. Model, if given: must match `^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$`. That covers `llama3.1:8b`,
   `user/model:tag`, `hf.co/org/repo:Q4_K_M` and `name@sha256:…`. Anything else → `BAD_MODEL`. The check
   lets the name be echoed safely in messages and the `ollama pull` hint.

Messages (constants in `llm/ollama.py`):
- `BAD_URL`: "The Ollama URL must look like http://127.0.0.1:11434: http or https, a host and an optional
  port, with no user name, password, path, query or fragment."
- `NON_LOOPBACK`: "The Ollama URL points at another machine, and every review sends the pull request's code
  to Ollama. Use 127.0.0.1, localhost or ::1, or add --ollama-allow-remote if you mean to send it there."
- `BAD_MODEL`: "The Ollama model name isn't valid. Use a name from `ollama list`, such as llama3.1:8b."

**Startup error.** `cli._serve` calls `ollama_endpoint(...)` first. On `OllamaSettingsError` it prints
`Can't start: <message>` to stderr and returns 2, so the server never starts. With a remote endpoint it
prints a warning next to `NON_LOOPBACK_WARNING`: "Warning: Ollama at {host} is on another machine, so
reviews will send the pull request's code there. Prefer https." The host contains no userinfo at this
point. `OllamaProvider.__init__` calls the same function, so `create_app` with a bad `Settings` also fails
loudly (this matters for tests and for embedders).

### status() design (FR4)
**Callers:** `GET /api/providers` is a sync `def`, so FastAPI already runs it in the threadpool.
`select_provider` runs inside **async** handlers (`api/claims.py:33`, `api/verdicts.py:81`), so today any
blocking `status()` runs on the event loop. The Gemini/Codex `which` and file reads already do a little of
this.

**Decision: a blocking `httpx.Client` probe bounded by a 1 s timeout, no cache, and `select_provider`
moved off the loop with `resolve_provider` (`asyncio.to_thread`).**
- With no model configured (the default), `status()` makes **no** HTTP call. It returns unavailable with
  `NO_MODEL`. Most runners pay nothing.
- With a model, it makes one `GET /api/tags` (`httpx.Timeout(1.0)`, `follow_redirects=False`,
  `trust_env=False`, 1 MiB raw cap). That one response answers both "reachable" and "is the model
  installed". On loopback a refused connection fails in under 1 ms, and a hung server costs at most about
  1 s of a worker thread.
- *Rejected: TTL cache.* It gives stale "ready" after Ollama stops, needs cache-invalidation tests, and a
  cache miss still blocks the loop. The thread fixes the root cause for every provider.
- *Rejected: async status().* That changes the `LLMProvider` protocol and every adapter for one provider.
- Trade-off: the first-ready path probes Ollama on every model call when a model is configured. That's one
  loopback GET, negligible next to a model call.

Model match: the configured name is in `{m.name}`, or it has no `:` and `f"{name}:latest"` is in the set.
Ollama treats a bare name as `:latest`.

Status details (fixed, with `{model}` and `{host}` coming only from validated startup config):
- `NO_MODEL`: "Ollama needs a model. Start the reviewer with --ollama-model <name>; `ollama list` shows the installed ones."
- `UNREACHABLE`: "Ollama isn't running at the configured address. Start Ollama, then try again."
- `STATUS_TIMEOUT`: "Ollama didn't answer in time. Check that it's running, then try again."
- `UNEXPECTED`: "Ollama answered in an unexpected way. Check --ollama-url and that Ollama is up to date."
- `MODEL_MISSING`: "The model {model} isn't installed in Ollama. Run `ollama pull {model}`, or choose another with --ollama-model."
- Ready, loopback: "Runs on this computer with {model}. The pull request's code doesn't leave this computer."
- Ready, remote: "Uses Ollama on {host} with {model}. Reviews send the pull request's code there."

`installed_models() -> list[InstalledModel]` does the GET and the parsing, and raises
`ProviderUnavailableError` (refused/unreachable, unexpected answer) or `ProviderTimeoutError`. `status()`
catches `ReviewerError` and returns `available=False, detail=error.message`. The models endpoint reuses it.

### complete_structured (FR1, FR6–FR8)
- No model → raise `ProviderUnavailableError(NO_MODEL)` before any HTTP call. `select_provider` already
  checks this, but direct calls must be safe too.
- Client: `httpx.AsyncClient(base_url=endpoint.url, transport=self._async_transport,
  timeout=httpx.Timeout(DEFAULT_TIMEOUT_SECONDS, connect=5.0), follow_redirects=False, trust_env=False,
  headers={"Accept-Encoding": "identity"})`, opened per call in `async with`. `DEFAULT_TIMEOUT_SECONDS =
  300.0` matches the CLI adapters' constant (local models are slow). `trust_env=False` means no proxy
  env var can route PR code off the machine, and no `.netrc` credentials are sent.
- Body: `{"model", "messages": [{"role":"system","content":system_prompt},{"role":"user","content":user_content}],
  "format": request.json_schema(), "stream": false, "options": {"temperature": 0, "num_ctx": <n>}}`.
- **`num_ctx`:** Ollama's default context (a few thousand tokens) silently cuts long prompts, and a cut
  evidence packet could still yield schema-valid but wrong verdicts. So `n` = the next power of two ≥
  `(len(system_prompt) + len(user_content) + len(schema_text)) // 3 + 4096` (3 chars per token,
  conservative, plus room for the reply), clamped to `[8192, 65536]`. An estimate over 65536 raises
  `ProviderFailedError(TOO_LONG)` without calling Ollama. Packet budgets (`evidence/builder.py`) keep
  normal reviews well under that.
- Read: `client.stream("POST", "/api/chat", json=body)`. Check the status first (below). Then:
  - A `Content-Encoding` other than absent or `identity` → invalid output.
  - A `Content-Length` over `MAX_REPLY_BYTES` (2 MiB, the same value as the CLI adapters' cap) → invalid
    output.
  - Otherwise count raw bytes with `aiter_raw()` and abort past the cap.
  - Lesson 2026-11-09: a cap counted after decompression can't stop a compression bomb.
- Parse: `json.loads` the envelope. It must be an object with `message.content: str`, else invalid output
  (`OUTPUT_UNREADABLE`). `json.loads(content)`: on `ValueError`, raise `ProviderInvalidOutputError(MODEL_FORMAT)`.
  Then `validate_output(parsed, request.output_type, self.name)`. On `ProviderInvalidOutputError`,
  re-raise as `MODEL_FORMAT`.
- `MODEL_FORMAT` (must keep the shared phrase the cross-provider test matches): "Ollama ({model}) returned a
  reply that didn't match the expected format. This model may not support structured output. Try a larger
  model or another one with --ollama-model."
- Result: `StructuredResult(output, provider="ollama", model=self.model, usage=Usage(input_tokens=
  prompt_eval_count, output_tokens=eval_count))`. Each value is kept only if it's a non-bool `int ≥ 0`,
  else None. `cost_usd` is None (unknown, like Gemini).

### Error mapping (FR6). All raised with fixed messages and `from None`
| Condition | Error | Message constant |
|---|---|---|
| `httpx.ConnectError` | `ProviderUnavailableError` | `UNREACHABLE` |
| `httpx.TimeoutException` (any phase) | `ProviderTimeoutError` | "Ollama didn't finish within {n} seconds. A smaller model is faster. Try again." |
| Other `httpx.TransportError` / `StreamError` | `ProviderFailedError` | "The connection to Ollama broke before it answered. Try again." |
| HTTP 404 on `/api/chat` | `ProviderUnavailableError` | `MODEL_MISSING` |
| Any other non-200 (incl. 3xx, not followed) | `ProviderFailedError` | "Ollama returned an error (HTTP {status}). Try again, or try a smaller model." |
| Over cap / compressed / unreadable envelope | `ProviderInvalidOutputError` | `OUTPUT_UNREADABLE`: "Ollama returned a reply that couldn't be read. Try again." |
| Content not JSON / off-schema | `ProviderInvalidOutputError` | `MODEL_FORMAT` |
| Prompt estimate > 65536 tokens | `ProviderFailedError` | `TOO_LONG`: "This review is too large for a local model's context. Try another provider." |

The response body is never read for an error message (Ollama's `{"error": ...}` text is not echoed).
`from None` keeps the httpx exception, which holds the URL and request, and the `ValidationError`, which
holds the model's reply, out of tracebacks. Logging: `review/standard.py` already logs `error.code` and
the provider id. The adapter adds only `logger.warning("Ollama request failed", extra={"status_code": n})`
for non-200 responses. No URL, body, prompt or model reply is ever logged. `quiet_http_loggers()` already
keeps httpx at WARNING.

## Stack & Dependencies
Python 3.12, FastAPI, pydantic, httpx (already a dependency, `>=0.28,<1`). **No new dependencies**, no
Ollama SDK. The test seam is the constructor arguments `transport: httpx.BaseTransport | None` (sync, for
tags) and `async_transport: httpx.AsyncBaseTransport | None` (for chat). Tests pass one
`httpx.MockTransport`, which implements both.

## Deployment Target
None: the local-first runner (`prev serve`, ADR 0001). The existing GitHub Actions gate. Skill n/a.

## Data Model
No persistence. `InstalledModel(BaseModel, frozen)`: `name: str`, `size_bytes: int | None`,
`modified_at: datetime | None`.
- The `/api/tags` parse is defensive. It skips entries whose `name` isn't a 1–256-char str, keeps `size`
  only if it's a non-bool int ≥ 0, and keeps `modified_at` only if `TypeAdapter(datetime)` parses it, else
  None. Ollama sends nanosecond RFC 3339, so test that.
- The list is sorted by name.

## API Contract
`GET /api/providers/ollama/models` → 200 `OllamaModelsResponse`. The route is in `api/providers.py`. It's
a sync `def`, takes no parameters, and its response models are declared in that module.
```
OllamaModelsResponse { reachable: bool, detail: str, model: str | None, models: InstalledModel[] }
```
- Reachable: `reachable=true`, `models` sorted, `detail` = "{n} models installed." (or "No models are
  installed. Run `ollama pull <name>`." when n = 0), `model` = the configured model, for the settings page
  to preselect.
- Ollama down, timed out or answering unexpectedly: **200** with `reachable=false`, `models=[]` and
  `detail` = the error's fixed message. This is the empty state the settings page renders, never a 500.
- No `OllamaProvider` in `app.state.providers` (only possible with injected providers):
  `ProviderUnavailableError("Ollama isn't offered by this runner.")` → 503 in the standard envelope.
  Declared in `responses`.
- Nothing in the request influences the URL (no SSRF). `TrustedHostMiddleware` already blocks
  DNS-rebinding callers.

`GET /api/providers` is unchanged in shape and gains the `ollama` entry, last. The web `ProviderSelect`
shows it with no UI change.

## Security & Privacy
No `threat-model.md` exists. The security-reviewer audits after implementation. Mitigations built in:
- **PR code leaving the machine:**
  - Loopback-only by default, checked syntactically with no DNS.
  - The remote setup needs an explicit flag and prints a warning.
  - `trust_env=False`, so no proxy can redirect traffic.
  - `follow_redirects=False`.
- **SSRF:** the URL is fixed at startup, and no request field reaches the client.
- **Untrusted reply:**
  - 2 MiB raw-byte cap, with any `Content-Encoding` refused.
  - JSON parse and `validate_output`. Never a partial or unvalidated verdict (AC2).
  - Model names from `/api/tags` are rendered as text by React.
- **Leakage:**
  - Every error message is fixed.
  - All errors are raised `from None`, and only the status code and error code are logged.
  - The URL is never echoed in startup errors.

## Observability
`review/standard.py` logging (error code, provider `ollama`) plus the one `status_code` warning. No metrics (local runner).

## Testing Strategy (FR9 / AC4: no test needs a running Ollama)
- `tests/llm/test_ollama.py`, all through `httpx.MockTransport`. A handler records each `httpx.Request`.
  - **URL rules:**
    - Accepted: the default URL, `127.5.6.7`, `localhost`, `LOCALHOST.`, `[::1]`, `[::ffff:127.0.0.1]`, https.
    - Refused: ftp, file, no scheme, userinfo, `?`, `?x`, `#`, a path, an empty host, a bad port.
    - Non-loopback (`192.168.1.20`, `example.com`, `localhost.example.com`, `0.0.0.0`, `2130706433`)
      is refused, and accepted with the opt-in.
    - Model regex cases.
  - **status():**
    - No model → unavailable, with zero requests.
    - Installed, including the bare-name → `:latest` match.
    - Model missing.
    - Unreachable (the handler raises `httpx.ConnectError`), and timeout (`httpx.ReadTimeout`).
    - 500, a 302 (not followed, one request), non-JSON, an oversized body, and `Content-Encoding: gzip`.
    - The request's `extensions["timeout"]` equals 1 s.
  - **complete_structured:**
    - The exact body (roles, `format` == schema, `stream` false, temperature 0, `num_ctx`) and the
      path `/api/chat` on the configured host.
    - Valid reply → output plus usage mapping. Missing or bool counts → None.
    - Content not JSON, and off-schema content → `MODEL_FORMAT`.
    - Envelope without `message` → unreadable.
    - Over the cap with Content-Length, and streamed with no Content-Length → invalid.
    - Gzip → invalid. 404 → `MODEL_MISSING`. 400/500 → failed with the status. 302 → failed, one request.
    - Connect → unavailable. Timeout → timeout. `RemoteProtocolError` → failed.
    - `num_ctx` floor, power-of-two growth, and an over-ceiling prompt raising with zero requests.
    - **Leak test:** a canary string in the prompt and in the error/reply body never shows up in
      `str(error)`, in `error.__cause__` (None) or in `caplog`.
- `tests/llm/test_assessment_schema.py`: add an `ollama` adapter param, built with the MockTransport helper
  from `test_ollama.py`. It must pass both the off-schema and the on-schema cases. The registered-provider
  guard then covers it.
- `tests/llm/test_selection.py`: `resolve_provider` calls `status()` with no running event loop in that thread.
- `tests/test_cli.py`:
  - The flags reach `Settings`.
  - A non-loopback URL → exit 2, the message, the server not started and the URL not printed.
  - Opt-in → warning plus start.
  - A bad URL or model → exit 2.
- `tests/test_providers_api.py`:
  - The default order is `[claude_code, codex, gemini, ollama]`.
  - The models endpoint covers reachable, empty, unreachable → 200 empty state, and not-registered → 503.
  - `create_app(Settings(ollama_model=...))` wires the configured provider.
- e2e/demo (`@qa`): a stdlib fake Ollama server on a free loopback port drives the real runner
  (see tasks). It stays out of the pytest suite.

## Docs
- README gets a short "Use a local model with Ollama" section: `ollama pull`, `prev serve --ollama-model
  …`, structured-output and model-size advice, and the remote opt-in warning.
- The `llm/ollama.py` module docstring records the URL rules, `num_ctx` and the caps.
- **ADR `docs/decisions/0004-http-providers-stay-on-this-machine.md` (short).** It's cross-cutting, because
  it sets the rules the planned API-key and OpenAI-compatible-URL adapters will inherit:
  - HTTP model endpoints are loopback-only unless the person opts in, checked syntactically.
  - They're configured at startup, never per request.
  - They use `trust_env=False`, no redirects and capped raw reads.
  - `status()` may do bounded blocking I/O, so async callers go through `resolve_provider`.

## Risks & Trade-offs
- **Risk:** small models ignore or half-follow `format`, and some Ollama versions can't turn every JSON
  Schema construct (`$defs`/`$ref`) into a grammar. → **Mitigation:** `validate_output` is the backstop. It
  fails with `MODEL_FORMAT` (AC2), or a 400 maps to `ProviderFailedError`. Never a partial verdict.
- **Risk:** a large `num_ctx` needs more memory, and Ollama may fall back to the CPU or answer 500 on
  small machines. → **Mitigation:** the context is sized to the prompt, not fixed. A 500 says "try a
  smaller model". The trade-off is accepted because silent prompt cutting is worse.
- **Risk:** a threadpool hop per model call. → It's negligible. Status calls are bounded (1 s) and the
  pool is shared, so there's no new concurrency surface (lesson 2026-11-30 applies to heavy parses, not this).
- **Trade-off:** Ollama comes last in first-ready order, so a person with a ready CLI gets the CLI unless
  they pick Ollama in the selector. That keeps the default behaviour unchanged. #21's stored settings can
  add a preferred provider.
- **Trade-off:** flags only, so the model must be passed on each `prev serve` until #21 stores it. We gave
  up convenience to avoid a second config channel.
- **Trade-off:** hostnames other than `localhost` need the opt-in even when they point at this machine.
  It's strict and simple, and the opt-in covers the rare case.

## Skills Consulted
system_design, software_architecture, security, testing. Lessons 2026-11-09, 11-14, 11-24 and 11-30.
