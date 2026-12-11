# Security audit: api-key-adapters (#22)

> security-reviewer, audit mode, 2026-12-10. The audit is read-only, so the Lead saved its report here.
> Scope: the uncommitted diff on feature/22-api-key-adapters vs dev, against threat-model.md and ADRs 0004, 0005, 0007.

**Status: CLEAR.** No CRITICAL or HIGH findings. Two LOW. Neither blocks.

## Findings
- **[LOW] S1. The CLI never shows which saved key a named API-key provider will use** (`cli.py:233-253`, the eval
  path). T4 (b) holds, but the last four only appear in the web picker. With `prev eval --provider openai_api`, a key
  swapped in by another local account (ADR 0005 R1) goes unnoticed. Fix: when an eval starts with a named API-key
  provider, print that provider's ready status detail (last four and the data-use note) to stderr. Add a test that
  shows the last four and no more of the key.
- **[LOW] S2. A pre-send check failure looks like a flaky vendor** (`hosted.py:349-358`, `:407`). `UnsafeRequestError`
  is logged as kind "unreadable" at WARNING. Nothing leaks and nothing is sent. Fix: catch it on its own and log it at
  ERROR with kind "unsafe_request" (type only). The message the person sees doesn't change.

## Threat items verified closed
T1 (stop states on an allowlist per vendor, a fixed 32768 output ceiling) · T2 (an exact body-key allowlist, no tools, OpenAI
`store:false`, Gemini `responseJsonSchema`) · T3 (errors rebuilt outside `except`, `__cause__`/`__context__` None, a canary
test over every status, the Gemini key only in `x-goog-api-key`) · T4 (pick-only in `_first_ready`, the deep and eval
automatic choices, the web `defaultProvider()`; the last four in status; the only gap is S1) · T5 (3 attempts; retries only
on 429 without a quota signal, 5xx/529, and connect errors; reads and cut-off bodies are never re-sent; retry-after clamped;
one deadline over every attempt and sleep) · T6 (status reads the store only and catches ReviewerError) · T7 (a strict model
pattern; constant origins; an exact path and empty query checked before sending) · T8 (`gemini_api` in PROVIDERS_WITH_HISTORY,
plus the free-tier note) · T9 (shared `read_capped`: identity encoding only, 2 MiB reply cap, 64 KiB error-body cap, deep
nesting refused) · T10 (`json.dumps` only; one system slot and one user part, byte-identical) · L1–L12 verified.
Ollama is unchanged (the helpers moved word for word; its tests pass). The live test can't leak a key into pytest output.

Unit tests run by the auditor: 1109 passed in tests/llm, test_cli, test_providers_api, test_eval_cli and tests/live (3 live
tests skipped). It did not run e2e.

## Re-audit after fix round 1 (2026-12-10)
**Status: CLEAR.** S1 and S2 closed. The B1 job-view passthrough is verified: `fixed_copy` is set only on copy-table errors in
hosted.py, `failure_for` passes a message through only for the four `llm_*` codes, every placeholder comes from a
constant or a validated config value, and the key-store error stays generic (it names a path). B2's provider reload never
picks another provider, so T4 holds. 1263 scoped tests passed.
