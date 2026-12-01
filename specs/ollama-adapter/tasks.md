# Tasks: Ollama adapter with a structured-output capability check (#20)

> **Phase:** Tasks · **Status:** draft · **Date:** 2026-12-01 · Architect (overnight run)
> Test-first: each task writes its failing tests, then the code. Gate per task: `uv run pytest <touched tests> -q`,
> `uv run ruff check . && uv run black --check . && uv run mypy`. Agents read the cited `plan.md` sections plus Summary.

- [x] 1. URL and model validation. In new `src/pr_evidence_reviewer/llm/ollama.py`, add `OllamaSettingsError`,
  `OllamaEndpoint`, `ollama_endpoint(raw_url, model, *, allow_remote)`, `DEFAULT_OLLAMA_URL` and the `BAD_URL`,
  `NON_LOOPBACK` and `BAD_MODEL` messages. Tests in `tests/llm/test_ollama.py` cover every accepted and refused
  case listed under URL rules, and check that no message echoes the URL. @implementer · FR2, FR3 · AC1 ·
  plan: Config shape and URL validation, Testing Strategy
- [x] 2. Startup config. Add `ollama_url`, `ollama_model` and `ollama_allow_remote` to `Settings` in
  `config.py`, and add `--ollama-url`, `--ollama-model` and `--ollama-allow-remote` to `prev serve` in
  `cli.py`. `_serve` validates first: bad config means `Can't start: …` on stderr, exit 2, and the server
  never starts. A remote endpoint prints the warning. Tests go in `tests/test_cli.py` and `tests/test_config.py`
  (the defaults). (dep: 1) @implementer · FR2, FR3 · AC1 · plan: Architecture, Config shape and URL validation
- [x] 3. Status off the event loop. Add `resolve_provider` (`asyncio.to_thread(select_provider, …)`) to
  `llm/selection.py`, use it in `api/claims.py` and `api/verdicts.py`, and add the one-line `status`
  docstring in `llm/base.py`. Test in `tests/llm/test_selection.py` that `status()` runs with no running
  loop in its thread. The existing claims and verdicts API tests must stay green. [P] with 4–6 ·
  @implementer · FR4 · plan: status() design
- [x] 4. `OllamaProvider` construction, `installed_models()` and `status()`, in `llm/ollama.py`. Use a sync
  `httpx.Client` (1 s timeout, `follow_redirects=False`, `trust_env=False`, `Accept-Encoding: identity`),
  refuse compressed bodies, cap reads at 1 MiB counted with `iter_raw`, parse entries defensively into
  `InstalledModel`, match `:latest`, and use the fixed detail messages. The constructor calls
  `ollama_endpoint` and takes `transport` and `async_transport`. Write the status() tests from Testing
  Strategy first, including nanosecond `modified_at`. (dep: 1) @implementer · FR4, FR5, FR8, FR9 ·
  plan: status() design, Data Model, Stack & Dependencies
  - [x] Threat T4: the connect URL is rebuilt from the checked parts; whitespace, control characters, backslashes, non-ASCII and port 0 are refused; `localhost.` becomes `localhost`; the built host must equal the checked host; `httpx.InvalidURL` → `BAD_URL`.
  - [x] Threat T3 (status): a 1.5 s total deadline on the raw-read loop, clock injected, slow-drip test.
  - [x] Threat T5 (tags): `_load_json` catches `(ValueError, RecursionError)`; deep-nesting test.
  - [x] L4: the tags list is capped at 1000 entries. L5: any `Content-Encoding` but identity is refused.
  - [x] L10: a test that the real sync and async clients have `trust_env=False` and `follow_redirects=False`.
  - [x] L2: the CLI warning for a remote http Ollama says "unencrypted".
  - [x] Audit M2: the status probe runs the async client under one `asyncio.timeout` (1.5 s, `status_deadline` injectable) in its own loop, or on a separate thread if a loop is already running, so headers that never arrive are bounded too; stalled-headers and running-loop tests. The sync client and `transport` parameter are gone.
  - [x] Audit L3: `status()` maps any exception to `UNEXPECTED` outside the except block and logs only the exception's type name.
  - [x] Audit L4: URL refusals are raised outside any except block (`__context__` is None, tested).
- [x] 5. `complete_structured`, the happy path and validation. Use an async client per call with a 300 s
  timeout and 5 s connect, no redirects and `trust_env=False`. The body must be exactly as in the plan,
  including the `num_ctx` sizing and the over-ceiling refusal. Read 2 MiB of raw bytes with `aiter_raw`,
  refuse `Content-Encoding`, parse the envelope, then `message.content`, then `validate_output` →
  `MODEL_FORMAT`, and map usage. Tests cover the body shape, a valid reply with usage, non-JSON content,
  off-schema content, an unreadable envelope, oversize with and without Content-Length, gzip, and
  `num_ctx`. (dep: 4) @implementer · FR1, FR7, FR8 · AC1, AC2 · plan: complete_structured
  - [x] Threat T1: chat-template tokens in `user_content` only get U+200B after the opening bracket; the system prompt is unchanged. Citation and claim checks compare quotes with the source, so every string in the reply is mapped back exactly before validation (round-trip property test). MockTransport test: the recorded body holds none of the shapes.
  - [x] Threat T2: `num_ctx` from UTF-8 bytes (`ceil(bytes/2) + 4096`, power of two, 8192–65536, TOO_LONG above); `num_keep` covers the system prompt; a reply with `prompt_eval_count + eval_count >= num_ctx - 256` → TOO_LONG.
  - [x] Threat T3 (chat): a total monotonic deadline in the raw-read loop plus `asyncio.timeout`, clock injected; slow-drip and stalled-body tests.
  - [x] Threat T5 (chat): `_load_json` for the envelope and `message.content`; deep-nesting tests.
  - [x] L11: usage counts above 10^9 become unknown.
  - [x] Audit H1: `POST /api/show` reads `model_info["<general.architecture>.context_length"]` once per model (cached on the provider; failures not cached). Window = min(65536, model length); `num_ctx` stays within it and TOO_LONG is raised before the chat when the estimate doesn't fit. The after-reply check counts a missing or implausible count at its worst (prompt UTF-8 bytes; reply bytes). The chat body sends `truncate: false, shift: false`. No usable length → `CONTEXT_UNKNOWN` (fail closed, documented in the docstring); 404 → `MODEL_MISSING`, other HTTP → `HTTP_ERROR`, 4 MiB cap. Tests in `tests/llm/test_ollama_context.py`; README and ADR 0004 corrected.
  - [x] Audit M1: the bytes/2 comment says it's an estimate, not a bound, and that the after-reply check is the control.
  - [x] Audit L1: explicit non-turn special tokens are broken too (`<think>`, `<tool_call>`, `<tool_response>`, `<bos>`/`<eos>`, `<BOS_TOKEN>`, `<sop>`, `<seed:bos>`, `[THINK]`, `[TOOL_CONTENT]`, `[gMASK]` and their closing forms).
  - [x] Audit L2 / QA D2: escaping is a bijection (every site gains one U+200B, restore removes one), so text that already holds the broken form round-trips; U+200B is in the hypothesis alphabet and the D2 xfail is now a passing test.
- [x] 6. Error mapping and leak hygiene. Map every row of the plan's table, all raised `from None`, with only
  the `status_code` warning logged. Tests cover each row (ConnectError, ReadTimeout, RemoteProtocolError,
  404, 400, 500, 302 with exactly one request) plus the canary leak test across `str(error)`, `__cause__`
  and `caplog`. (dep: 5) @implementer · FR6, FR8 · AC2 · plan: Error mapping
  - [x] L6: the leak test asserts no `__cause__` and no `__context__` (errors are raised outside the except block), plus caplog for the reviewer's loggers.
- [x] 7. Registration. In `api/app.py`, append `OllamaProvider` built from `settings` last in the default
  list. In `tests/test_providers_api.py`, update the default order and test that `create_app` wires a
  configured model. In `tests/llm/test_assessment_schema.py`, add an `ollama` adapter param (MockTransport
  helper exported from `test_ollama.py`) that passes both the off-schema and on-schema cases, so the
  registered-provider guard passes. (dep: 2, 3, 6) @implementer · FR1 · AC2, AC4 · plan: Architecture,
  Testing Strategy
- [x] 8. Models endpoint. Add `GET /api/providers/ollama/models` to `api/providers.py`: a sync `def` with
  `OllamaModelsResponse`, returning 200 with `reachable=false` when Ollama is down or answers unexpectedly,
  and 503 when Ollama isn't registered. Tests in `tests/test_providers_api.py` cover reachable (sorted,
  size, time), zero models, unreachable, timeout and not registered. (dep: 7) @implementer · FR5 · AC3 ·
  plan: API Contract
  - [x] L3: a test that the route sends no `Access-Control-Allow-Origin`.
- [x] 9. Docs. Write the `llm/ollama.py` module docstring (URL rules, `num_ctx`, caps, what is never
  logged), a README section "Use a local model with Ollama", and `docs/decisions/0004-http-providers-stay-on-this-machine.md`
  (≤ 40 lines, ADR format of 0002). (dep: 8) @implementer · plan: Docs
  - [x] Threat T6: ADR 0004 states the vendor https-origin rule, CLI-only remote opt-in, key bound to origin, Origin check on settings writes, transport rules for all HTTP providers, and template-token neutralisation. L1 (port squatting) is in the README, docstring and ADR; L7 (`localhost` trusted to the OS resolver) is in the ADR.
- [x] 10. e2e and PR demo. Write `web/e2e/fixtures/fake_ollama.py`, a stdlib `http.server` on a free
  loopback port. It answers `/api/tags` and `/api/chat`: model `demo-good` returns a valid JSON reply, and
  `demo-small` returns off-schema text. A driver (`web/e2e/fixtures/ollama_demo.py`) calls the real
  `OllamaProvider` against it for AC1/AC2. `web/e2e/ollama-adapter.spec.ts` has one test per AC:
  - AC1: the driver's reply over HTTP with `format`, and `prev serve --ollama-url http://192.168.1.20:11434`
    refused with exit 2.
  - AC2: `demo-small` gives the "may not support structured output" error, with no verdict.
  - AC3: `prev serve --ollama-url <fake> --ollama-model demo-good`, then `GET /api/providers` and
    `GET /api/providers/ollama/models`, and the same endpoint with the fake stopped, which returns the
    200 empty state.
  - AC4: `uv run pytest tests/llm/test_ollama.py -q` passes with no Ollama installed.

  Transcripts go through `showTranscript`. Optional, only if cheap: a shot of the existing provider
  selector listing Ollama. Record and encode per `~/.claude/skills/pr-demo/SKILL.md`, with execFile
  argument arrays and no shell strings. (dep: 9) @qa · AC1–AC4
- [x] 11. Full gate and `specs/ollama-adapter/verification.md`, in the format of `specs/assess-claims/verification.md`:
  - The gate table: pytest, ruff, black, mypy, web lint/typecheck/test/build, and Playwright including
    the new spec.
  - An AC table mapping AC1–AC4 to the exact tests and commands, with the results.
  - A note that no test needs a running Ollama.

  (dep: 10) @qa · AC1–AC4
