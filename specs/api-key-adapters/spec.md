# Spec: API-key adapters for Anthropic, OpenAI and Gemini (#22)

> **Phase:** Specify · **Status:** clarified · **Owner:** Lead · **Date:** 2026-12-10
> Issue: #22 (part of epic #3, Milestone 3 "Week 3: LLM verdicts"). Depends on #10 and #21 (both merged).

## Problem
Today a review can only use a signed-in vendor CLI (Claude Code, Codex, Gemini CLI) or a local Ollama model.
Someone with an API key and no CLI sign-in can't review at all. The key store (#21, ADR 0005) is built, but
no provider reads it, so a saved key does nothing.

## Goals
- Three bring-your-own-key providers behind the existing `LLMProvider` interface, each using its vendor's
  native structured-output support, validated again on our side.
- A saved key makes its provider ready. A missing or rejected key, or a used-up quota, is reported plainly.

## Non-Goals
- Vendor SDKs. **Sandy, 2026-12-10:** "Plain httpx, no SDKs". The calls use `httpx` (already a dependency)
  under ADR 0004's transport rules. This amends the issue's "using official SDKs" criterion.
- Deep review for these providers (ADR 0006: only Claude Code explores).
- A settings screen (#31). Keys are set through the existing `/api/keys` API.
- Base-URL overrides, proxies or self-hosted gateways (ADR 0004: hard-coded https origins).
- Streaming, tool use, or batch APIs.

## Functional Requirements
1. Three providers, ids `anthropic_api`, `openai_api`, `gemini_api` (names "Anthropic API", "OpenAI API",
   "Gemini API"), MUST implement `LLMProvider` and appear in `default_providers` after the CLIs and before
   Ollama. They MUST NOT be offered for deep review.
2. Each MUST send the request's JSON Schema through the vendor's native structured-output feature and MUST
   validate the reply with `validate_output`. An off-schema, refused or truncated reply MUST fail the request;
   nothing partial is returned.
3. Each MUST read its key through `ApiKeySource.get()` on every request, never cache it, and send it only in a
   header (Gemini: `x-goog-api-key`, never `?key=`). The key MUST never appear in a URL, log line, error or
   exception.
4. Each MUST call a hard-coded `https` vendor origin with certificate checks on, `trust_env=False`, no
   redirects, identity encoding only, a raw-byte cap, and one total deadline (ADR 0004).
5. Transient failures (HTTP 429 without a quota signal, 5xx/overloaded, connect errors) MUST be retried with
   capped exponential backoff and jitter, bounded by the same total deadline. 400/401/403/404 and used-up quota
   MUST NOT be retried.
6. Errors MUST map to the existing provider errors with fixed, plain messages: no key / rejected key / no access
   to the model / quota used up / rate limited / timed out / vendor error (HTTP status only). No response body,
   prompt or PR text is ever put in an error or a log.
7. The model per vendor MUST be set at startup (a `prev serve`/`prev eval` flag), with a documented default.
   Nothing in a request can change the model or the URL.
8. `status()` MUST say whether a key is stored, and MUST stay cheap and bounded (it runs on every provider
   listing).
9. Usage (input/output tokens) MUST be reported when the vendor returns plausible counts.

## Non-Functional Requirements
- **Security:** PR text is untrusted input to the model; keys are secrets (ADR 0005); every request sends the PR's
  code to the vendor the key belongs to, so the origin is fixed in code.
- **Dependencies:** none added.
- **Tests:** all HTTP stubbed (`httpx.MockTransport`); no test needs a network or a real key.

## Acceptance Criteria (from #22, amended)
- [ ] AC1 One adapter per vendor behind the provider interface, calling the vendor's HTTP API directly (no SDK,
      Sandy 2026-12-10).
- [ ] AC2 Structured output enforced per vendor, then validated by us.
- [ ] AC3 Timeouts, retries with backoff for transient errors, clear auth and quota errors.
- [ ] AC4 HTTP stubbed in tests.
- [ ] AC5 A stored key makes its provider selectable and a review runs end to end through it (stubbed vendor).

## References
- ADR 0001 (decisions 3, 4), ADR 0004 (HTTP providers), ADR 0005 (key store, #22 handoff), ADR 0006 (deep review)
- `specs/key-store/` (threat-model T11), `specs/ollama-adapter/` (the transport this reuses)
