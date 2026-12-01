# Spec: Structured logging with secret redaction (#9)

> **Phase:** Specify · **Status:** clarified · **Owner:** Lead (overnight run) · **Date:** 2026-11-30
> Issue: #9 (part of epic #1). The *what* and *why*.

## Problem
The runner logs through the standard library with no configuration: plain text, no way to tie the lines
of one review together, and nothing stopping a GitHub token or an API key from reaching a log line
(for example inside an exception message from `httpx` or a CLI adapter). CLAUDE.md's non-negotiable is
"No secrets in logs. Keys are redacted everywhere." Today that holds only by convention.

## Goals
- One logging setup, configured once at startup, that writes JSON lines a person or a tool can filter.
- Every line written while handling a review carries that review's id.
- No token or key shape can leave the process through logging, even inside exception text.

## Non-Goals
- Shipping logs anywhere (files, cloud). Output stays on stderr.
- Metrics or traces.
- The API key store itself (#21). This feature only offers the hook it will call.

## Functional Requirements
1. `prev serve` MUST configure logging once at startup (calling it twice MUST NOT add duplicate handlers).
2. Each record MUST be written as one JSON object per line with at least: `ts` (ISO 8601 UTC), `level`,
   `logger`, `message`, `review_id` (null when outside a review), plus any `extra=` fields the call passed.
3. The API MUST attach a review id to each request: it takes a valid incoming `X-Review-Id` header
   (8–64 chars of `[A-Za-z0-9-]`) or generates a new one, exposes it in the `X-Review-Id` response header,
   and makes it available to every log line written while that request is handled (contextvar).
   Invalid header values MUST be ignored (a fresh id is generated), never logged raw.
4. The web UI SHOULD send one review id for all requests that make up one review (snapshot, claims,
   verdicts), generated when the user submits a PR link.
5. A redaction layer MUST mask, in the message, the formatted args, every extra field, and the exception
   and stack text:
   - GitHub tokens: `ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_` prefixes and `github_pat_` fine-grained tokens;
   - Anthropic (`sk-ant-…`), OpenAI (`sk-…`, `sk-proj-…`) and Gemini/Google (`AIza…`) key shapes;
   - `Authorization` header values (`Bearer …`, `token …`, `Basic …`), in header-dict or `key: value` form.
6. Code MUST be able to register a known secret value at runtime (e.g. a loaded API key, the token read
   from `gh`); any later occurrence of that exact value in a log line MUST be masked. Values shorter than
   a safe minimum MUST be refused (masking "a" would destroy every line).
7. The gh token provider MUST register the token it reads.
8. uvicorn's own loggers MUST go through the same JSON + redaction path.
9. Normal text MUST be left untouched (no false positives on ordinary words, SHAs, paths, PR URLs).

## Non-Functional Requirements
- **Security:** redaction is applied at the handler, so it covers every logger including third-party ones;
  a failure inside redaction MUST NOT crash the app or emit the raw record (fail closed: emit a fixed
  placeholder line).
- **Performance:** regex-based with linear patterns; no measurable effect on review latency.
- **Dependencies:** standard library only.

## Acceptance Criteria
- [ ] AC1 Logging is configured once at startup; lines are JSON with level, logger, message and review id.
- [ ] AC2 The redaction filter masks GitHub tokens (`gh[pousr]_…`, `github_pat_…`), Anthropic/OpenAI/Gemini
      key shapes and `Authorization` headers, including inside exception text.
- [ ] AC3 Known secrets registered at runtime are masked by value.
- [ ] AC4 Tests prove each pattern is masked and normal text is untouched.
- [ ] AC5 Every log line written while handling an API request carries that request's review id, and the
      response returns it in `X-Review-Id`.

## References
- Issue #9; CLAUDE.md "No secrets in logs"; `api/app.py` `quiet_http_loggers` (threat T3 from evidence-packet).
