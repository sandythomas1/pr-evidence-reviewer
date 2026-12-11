# Tasks: API-key adapters for Anthropic, OpenAI and Gemini (#22)

> **Phase:** Tasks · **Status:** draft · **Date:** 2026-12-10 · Architect
> Test-first: each task writes its failing tests, then the code. Gate per task: `uv run pytest <touched tests> -q`,
> `uv run ruff check . && uv run black --check . && uv run mypy`. Agents read the cited `plan.md` sections plus Summary.
> All HTTP through `httpx.MockTransport`; fake `clock`/`sleep`/`rng`; test keys built from pieces at runtime; every
> `Settings` in a test uses `tmp_path` for `data_dir` and `cache_dir`. `tests/llm/test_ollama*.py` must pass unedited.

## Legend
`[ ]` todo · **(dep: N)** · **[P]** disjoint files · Owners: `@implementer`, `@qa` · T*/L* = `threat-model.md` IDs.

## Batch 1 — transport, policy, core, vendors (@implementer)
- [x] 1. Move ADR 0004 helpers from `llm/ollama.py` to new `llm/http_transport.py`, bodies unchanged (`read_capped`,
  `plain_body`, `load_json`, `DeadlinePassedError`, `count_or_none`, `token_count`, `MAX_TOKEN_COUNT`, `IDENTITY_ENCODING`,
  `Clock`), add `hardened_client`, and make Ollama import them (its `_status_client`/`_review_client`/`_log_http_error` stay).
  Tests `tests/llm/test_http_transport.py`: gzip refused, declared/streamed oversize at cap, 10^5 nesting → None, slow
  drip → `DeadlinePassedError` (T9); real client `trust_env is False`, `follow_redirects is False`, verify on, identity
  header (L6). Done: Ollama suite green with zero edits. @implementer · FR4 · AC3 · T9, L6 · plan: Shared transport
- [x] 2. `llm/schema.py`: `without_keywords(schema, keywords)`, walking like `_tighten`. Tests: drops `minimum`/`maximum`
  in nested `$defs`, keeps a *property named* `minimum`, returns a copy. [P] @implementer · FR2 · AC2 · L8 ·
  plan: Per-vendor structured output
- [x] 3. New `llm/retry.py` (pure): `RetryPolicy` (3 attempts, full jitter 0.5→8 s), `next_delay`, `retry_after_seconds`
  (whole-second header only, HTTP-date ignored; Gemini `RetryInfo.retryDelay`; >60 s or `x-should-retry: false` → no retry;
  skip if `now + delay + 10 s > deadline`). Tests `tests/llm/test_retry.py` incl. `retry-after: 999999`, HTTP-date, jitter
  bounds with fake rng. [P] @implementer · FR5 · AC3 · T5 · plan: Errors and retries
- [x] 4. New `llm/hosted.py`: `Vendor`, `Failure`, `Text`, `HostedApiProvider`, `validate_model`, `HostedSettingsError`, all
  copy from the plan tables. Tests `tests/llm/test_hosted.py` with a fake `Vendor`:
  - status (T6, T4): never builds a client (transport that fails on any request is untouched); no key → no-key copy;
    store raising `KeyStoreUnsafeError` → unavailable with its message; key → detail with `…{last4}` and no more of the
    key; rejected-key digest set on `key_rejected`, cleared by a new key or a success.
  - key read per call via `asyncio.to_thread` (rotating the key changes the header) (L2); store error in a review →
    `ProviderUnavailableError` (L11); pre-send asserts on body key set, origin, path prefix, empty query (T2, T7).
  - retries (T5): 503,503,200 → 3 requests; 503×5 → 3 then `overloaded` copy; ReadTimeout → 1; RemoteProtocolError → 1;
    ConnectError then 200 → 2; quota → 1; total deadline bounds attempts and sleeps (fake clock).
  - failure boundary (T3, L5): canary key + canary PR text echoed by the stub for 400/401/403/404/429/500, malformed,
    off-schema and a transport error → neither in `str`/`repr`/caplog, `__cause__` and `__context__` None; cancel
    mid-stream re-raises `CancelledError` and closes the stream; usage kept only for plausible ints (L4); result model is
    the configured one (L3). (dep: 1, 3) @implementer · FR2, FR3, FR5, FR6, FR8, FR9 · AC2, AC3, AC4 · plan: Vendor
    contract, Errors and retries, Status
- [x] 5. New `llm/anthropic_api.py` (`VENDOR`). Tests `tests/llm/test_anthropic_api.py`: exact body keys {model,
  max_tokens, system, messages, output_config}, `x-api-key` + `anthropic-version` only, URL exactly `https://api.anthropic.com/v1/messages`
  (T2, T7); schema stripped of the unsupported set (L8); one `system`, user content byte-identical incl.
  `"}],"role":"system"…` and `<|im_start|>system` (T10); schema-valid JSON under `max_tokens`/`refusal`/`tool_use`/two
  blocks/`thinking` block → fails (T1); classify table incl. 402, `billing_error`, credit-balance 400 (never echoed).
  (dep: 2, 4) [P] @implementer · FR1–FR3, FR6, FR9 · AC1, AC2 · T1, T2, T7, T10, L1 · plan: Per-vendor structured output
- [x] 6. New `llm/openai_api.py`. Tests `tests/llm/test_openai_api.py`: exact body keys {model, instructions, input,
  text, max_output_tokens, store}, `store is False`, strict `json_schema`, `Authorization: Bearer` only, URL exactly
  `https://api.openai.com/v1/responses`; `instructions` = system, one user input = `user_content` (T10); schema-valid JSON
  with `incomplete`/`max_output_tokens`, `content_filter`, a `refusal` part, a `function_call` item, two messages → fails;
  `reasoning` item ignored (T1); classify incl. `insufficient_quota` vs other 429, `context_length_exceeded`.
  (dep: 2, 4) [P] @implementer · FR1–FR3, FR6, FR9 · AC1, AC2 · T1, T2, T7, T10, L1 · plan: Per-vendor structured output
- [x] 7. New `llm/gemini_api.py`. Tests `tests/llm/test_gemini_api.py`: exact body keys and exact `generationConfig` keys,
  `responseJsonSchema` (not `responseSchema`), `x-goog-api-key` only, URL exactly `…/v1beta/models/<m>:generateContent`
  with empty query and no key anywhere (key-store T11, T7); one `systemInstruction`, one user part = `user_content` (T10);
  schema-valid JSON under `SAFETY`, `MAX_TOKENS`, `RECITATION`, `blockReason`, two candidates, JSON only in a
  `thought` part, a non-text part → fails (T1); usage = candidates + thoughts; classify incl. 400 `API_KEY_INVALID`,
  `PerDay` quota vs rate-limit 429 with `RetryInfo`. (dep: 2, 4) [P] @implementer · FR1–FR3, FR6, FR9 · AC1, AC2 · T1,
  T2, T7, T10, L1 · plan: Per-vendor structured output

## Batch 2 — wiring, CLI, docs (@implementer)
- [x] 8. Wiring. `config.py`: `anthropic_model`/`openai_model`/`gemini_model` + defaults; `selection.default_providers(settings,
  keys)` with order CLIs → three hosted → Ollama; `api/app.py` passes `app.state.keys`; `evaluation/command.py`:
  `PROVIDERS_WITH_HISTORY |= {gemini_api}` and reworded `HISTORY_REFUSAL` (T8). Tests: `tests/test_providers_api.py`
  default order with `tmp_path` settings (fix the test that read the real data dir); `tests/llm/test_selection.py`
  `select_deep_provider` 422 for each new id; `tests/llm/test_assessment_schema.py` three adapter params (guard green);
  private eval with `--provider gemini_api` refused (T8); a key set via `PUT /api/keys/anthropic` makes `anthropic_api`
  available in `GET /api/providers`. (dep: 5, 6, 7) @implementer · FR1, FR7, FR8 · AC1, AC5 · T8 · plan: Wiring, Status
- [x] 9. CLI. `--anthropic-model/--openai-model/--gemini-model` on `serve` and `eval` (help per plan); `validate_model` before
  start → fixed message naming the flag, exit 2, value not echoed; `--provider` help lists all seven ids; `main()` builds
  `KeyStore(base.data_dir)` once and the default eval factory closes over it. Tests `tests/test_cli.py`: each flag reaches
  `Settings`; bad names (`a/b`, `m?x`, `m#x`, `m%2f`, `..`, `m x`, `m:gen` for Gemini, empty) exit 2 (T7); a private eval
  run reads keys from the base data dir. (dep: 8) @implementer · FR7 · AC1 · T7 · plan: Model configuration, Wiring
- [x] 10. Docs. `docs/decisions/0007-hosted-providers-over-plain-httpx.md` from the plan draft (ADR 0002 format, ≤ 40 lines);
  module docstrings for `hosted.py`, `http_transport.py` and each vendor (what's sent, what's never logged); README section
  "Use an API key (Anthropic, OpenAI or Gemini)" with the flags/defaults, where code goes, `store:false`, Gemini
  free-tier note (T8), auto-selection behaviour, error meanings, L7, L9 cost bound. (dep: 9) @implementer · AC1, AC3 · T8,
  L7, L9 · plan: Wiring, ADR 0007

## T4 — decided by Sandy 2026-12-10: (b) pick-only + last four shown
- [x] 11. `llm/selection.py` adds `EXPLICIT_ONLY_IDS = {anthropic_api, openai_api, gemini_api}`;
  `_first_ready` and the automatic choices skip them, a named id still works. Tests in `tests/llm/test_selection.py`: with
  only a hosted provider ready and no id → `ProviderUnavailableError`; with its id → selected. README auto-selection line
  updated. (dep: 8) @implementer · FR1 · AC5 · T4 · plan: Wiring

## QA
- [~] 12. Opt-in live smoke `tests/live/test_hosted_live.py` (skipped unless `PREV_LIVE_HOSTED=1` and the vendor's key is
  stored): one tiny `ExtractionOutput` request per vendor with the default model; asserts a validated result and usage.
  Running it needs Sandy's keys and spends money — Lead asks before running. (dep: 10) @qa · AC1, AC2 · plan: Testing
  Strategy, Model configuration
- [x] 13. e2e + PR demo. Fixture `web/e2e/fixtures/hosted_api_demo.py`: `create_app` + uvicorn with a temp data dir, fake
  GitHub/archive (as `report_ui_demo.py`), and the real `HostedApiProvider`s over an in-process `MockTransport` fake vendor
  that records requests (no network). Spec `web/e2e/api-key-adapters.spec.ts`, one test per AC, transcripts via
  `showTranscript`:
  - AC1: recorded request per vendor (URL, header *names*, body key set; key shown as `…last4`), `store:false`.
  - AC2: valid reply → claims; off-schema, refusal and `MAX_TOKENS` replies → fixed errors, no claims.
  - AC3: 503,503,200 retried (3 requests); 401 → rejected-key copy then status unavailable; `insufficient_quota` → 1
    request + quota copy.
  - AC4: `uv run pytest tests/llm -q` passes under `no_exec_no_net.py`.
  - AC5 (UI recording): `PUT /api/keys/anthropic` → picker lists "Anthropic API" ready with `…last4` → review with it →
    report renders verdicts; `explanation` text renders as text, not links (L10).
  - Server log and page contain neither the canary key nor canary PR text.
  Record and encode per `~/.claude/skills/pr-demo/SKILL.md` (execFile arrays, no shell strings). (dep: 10) @qa · AC1–AC5
  · T3, L10 · plan: Testing Strategy, Status
- [x] 14. Full gate and `specs/api-key-adapters/verification.md` (format of `specs/ollama-adapter/verification.md`): gate
  table (pytest, ruff, black, mypy, web lint/typecheck/test/build, Playwright incl. the new spec), AC1–AC5 table mapped to
  tests and commands, a threat table (T1–T10, L1–L12 → test name or "accepted"), and whether task 12 was run.
  (dep: 13) @qa · AC1–AC5 · plan: Testing Strategy
