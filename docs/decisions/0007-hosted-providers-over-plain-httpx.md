# 0007 — Hosted model APIs over plain httpx, chosen only by name

- **Status:** Accepted
- **Date:** 2026-12-10
- **Deciders:** Sandy Thomas (owner). Amends the consequences of ADR 0004.

## Context

Issue #22 asked for Anthropic, OpenAI and Gemini adapters built on the official SDKs. ADR 0004 requires
`trust_env=False`, no redirects, raw-byte caps, identity encoding and no `tools` field, and ADR 0005
requires that keys are never logged. The SDKs bring their own transports, retries, base URLs from the
environment, logging, and error types that carry the request (and so the key). ADR 0005 R1 also lets any
local account save a key, so a provider picked automatically could send PR code to someone else's account.

## Decision

- **Plain `httpx`, no SDKs (Sandy, 2026-12-10).** Every call goes through one hardened transport
  (`llm/http_transport.py`), shared with Ollama.
- **The vendor's own structured output:** Anthropic `output_config.format`, OpenAI Responses strict
  `json_schema` with `store: false`, Gemini `responseJsonSchema`. Bodies come from a key allowlist with
  no tools. The reply's terminal state is checked against an allowlist first, and our pydantic check
  still decides.
- **One retry policy:** at most 3 attempts, full jitter from 0.5 s up to an 8 s cap, a whole-second
  `Retry-After` of up to 60 s. Retry only when the vendor provably did no work: rate limits, overload and
  connect failures. Everything runs inside one total deadline.
- **Local status:** whether a key is saved, and its last four characters. No call to the vendor.
- **Pick-only (Sandy, 2026-12-10).** The runner, `prev eval` and the web page never choose an API-key
  provider automatically. One is used only when chosen by id (`anthropic_api`, `openai_api`, `gemini_api`).

*Rejected:* vendor SDKs; a `GET /models` probe in status (it sends the key out on every listing);
forcing a tool call for structured output (ADR 0004); a `-latest` model alias (the model would change
under an evaluation); automatic selection with the last four shown as the only guard.

## Consequences

- We own API drift. Each request shape lives in one pure, golden-tested module, and a change fails as
  "turned down the request" or "doesn't offer a model" copy that names the model flag. The opt-in live
  smoke (`PREV_LIVE_HOSTED=1`) is the only proof of the real shapes and the default model ids.
- ADR 0004's "a key is bound to its origin" holds trivially: origins are constants.
- Someone with only an API key has to choose the provider once in the picker, or pass `--provider`.
