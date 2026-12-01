# Spec: Ollama adapter with a structured-output capability check (#20)

> **Phase:** Specify · **Status:** clarified · **Owner:** Lead (overnight run) · **Date:** 2026-12-01
> Issue: #20 (part of #3). Depends on #10 (merged). The *what* and *why*.

## Problem
Every model provider today is a signed-in vendor CLI (Claude Code, Codex, Gemini), so every review sends
the PR's code to a vendor's cloud. Some people can't do that, or don't want to. Ollama runs models on the
person's own machine for free, and its HTTP API accepts a JSON Schema as `format` for structured output.

## Goals
- A private, free, local model provider behind the existing `LLMProvider` interface.
- A model that can't produce valid structured verdicts fails clearly and never yields an unvalidated verdict.
- The installed models can be listed, for a settings page.

## Non-Goals
- A settings page. This feature exposes the listing endpoint the page will use. (No settings page exists
  yet. #21 adds the first stored settings.)
- Pulling or managing Ollama models, or starting Ollama.
- Remote or shared Ollama servers as a supported setup (see FR2).

## Functional Requirements
1. An `OllamaProvider` (id `ollama`, name "Ollama") MUST implement `LLMProvider`. `complete_structured`
   calls Ollama's chat endpoint with the system prompt and user content as messages, the request's JSON Schema
   as `format`, `stream: false`, and a low temperature. The reply MUST be parsed as JSON and validated
   with `validate_output`. Off-schema or unparseable replies raise `ProviderInvalidOutputError` with a
   clear message that says this model may not support structured output and suggests another model.
2. The base URL MUST be configurable at startup (runner settings / `prev serve` flag or environment
   variable), never per request. The default is `http://127.0.0.1:11434`. A non-loopback host MUST be refused
   at startup with a clear message unless the person explicitly opts in, because the PR's code would
   leave the machine. Only `http`/`https` schemes are accepted. URL credentials, query strings and
   fragments are rejected.
3. The model MUST be configurable at startup. When it isn't set, the provider MUST NOT silently pick an
   arbitrary installed model. It reports itself unavailable with a message saying how to choose one.
4. `status()` MUST stay cheap and MUST NOT block the event loop for long: it reports whether Ollama is reachable
   and whether the configured model is installed, using a short timeout and/or a cached probe.
5. A way to list the installed models MUST exist for the settings page (e.g. `GET /api/providers/ollama/models`).
   It returns model names (and size and modified time if available). When Ollama isn't reachable it returns a clear error
   or empty state, not a 500.
6. Errors map to the existing provider errors: connection refused / unreachable → `ProviderUnavailableError`;
   timeout → `ProviderTimeoutError`; HTTP error or model not found → `ProviderFailedError` or
   `ProviderUnavailableError` with a user-safe message. Raw response bodies, prompts and PR text MUST
   NOT appear in errors or logs.
7. Responses are size-capped. A response that's too large is rejected as invalid output.
8. No redirects are followed.
9. All HTTP is stubbed in tests (`httpx.MockTransport` or equivalent). No test needs a running Ollama.

## Non-Functional Requirements
- **Security:** the PR content is untrusted. It is sent only to the configured local endpoint, and the reply is
  untrusted until validated. Nothing from a request can change the URL (no SSRF).
- **Dependencies:** `httpx` (already a dependency). No Ollama SDK.

## Acceptance Criteria (from #20)
- [ ] AC1 Talks to the local Ollama HTTP API (configurable base URL, loopback by default) with JSON-schema `format`.
- [ ] AC2 A model that can't return valid structured verdicts fails with a clear message, never an unvalidated verdict.
- [ ] AC3 Lists installed models for the settings page.
- [ ] AC4 HTTP stubbed in tests.
