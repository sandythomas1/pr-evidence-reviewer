# Verification: Ollama adapter (#20)

> **Phase:** Verify · **Date:** 2026-12-01 · **By:** qa-tester (overnight run) · Worktree
> `internal-pr-tool-overnight-20-ollama`, uncommitted working tree, after security fix loop 2
> (POST /api/show before every review, CONTEXT_UNKNOWN / TOO_LONG fail-closed, `truncate:false`/`shift:false`,
> async `status()` under a 1.5 s deadline, exact escaping).

## Gate

| Check | Command (cwd) | Result |
|---|---|---|
| Python tests | `uv run pytest -q` (root) | PASS: 1569 passed, 4 skipped (POSIX permission bits ×3, Windows symlinks ×1), 1 warning (Starlette httpx deprecation, third-party) |
| Adapter tests | `uv run pytest tests/llm/test_ollama.py tests/llm/test_ollama_context.py -q` | PASS: 237 passed (204 + 33) |
| Lint | `uv run ruff check . -q` | PASS: no findings |
| Format | `uv run black --check -q .` | PASS |
| Types | `uv run mypy` | PASS: no issues in 57 source files |
| Web lint | `npm run -s lint` (web/) | PASS |
| Web format | `npm run -s format:check` | PASS |
| Web types | `npm run -s typecheck` (app + e2e) | PASS |
| Web unit | `npm test` | PASS: 7 files, 88 tests |
| Web build | `npm run -s build` | PASS |
| e2e (all specs) | `npx playwright test` (web/) | PASS: 12/12 (4 ollama-adapter, 3 assess-claims, 5 structured-logging) |
| Demo recording | `PR_DEMO=1 npx playwright test e2e/ollama-adapter.spec.ts --config playwright.demo.config.ts --workers=1` | PASS: 4/4, encoded with `to_gif.py --from-report` |

Coverage: not configured in this project (n/a).

**No test needs a running Ollama.** The unit tests stub all HTTP with `httpx.MockTransport` through the
`async_transport=` seam. The e2e uses `web/e2e/fixtures/fake_ollama.py`, a stdlib `http.server` on a free
`127.0.0.1` port that serves `/api/tags`, `/api/show` (an integer `llama.context_length` of 131072, or 8192
for `demo-8k`) and `/api/chat`. It never compresses, and it sends `Content-Length`, or a plain chunked body
for `demo-chunked`. AC4's e2e asserts `ollama` isn't on PATH and nothing listens on 11434 on the test
machine. Nothing touches the network beyond loopback.

## Acceptance criteria

| AC | Proven by | Command | Result | Evidence |
|---|---|---|---|---|
| AC1 Talks to the local Ollama HTTP API (configurable base URL, loopback by default) with JSON-schema `format` | e2e `AC1 · talks to Ollama's HTTP API with the JSON Schema as format, loopback unless opted in` (real `OllamaProvider` + `ClaimExtractor` → fake Ollama); `tests/llm/test_ollama.py` (request shape, URL policy, template-token defang per family, num_ctx/num_keep sizing); `tests/test_cli.py` (remote URL refused) | `npx playwright test e2e/ollama-adapter.spec.ts`; `uv run pytest tests/llm -q` | PASS | Request as received: `POST /api/chat`, `Accept-Encoding: identity`, roles `[system,user]`, `stream:false`, `truncate:false`, `shift:false`, `options {temperature:0, num_ctx:8192, num_keep:1211}`, `format` equal to the ExtractionOutput JSON Schema; one `/api/show` per review. 8 forged template tokens broken with U+200B and 0 left; the quote containing `<\|im_start\|>` and `[INST]` still matches the PR text (2 claims kept, 0 dropped); the same result from a chunked body. `prev serve --ollama-url http://192.168.1.20:11434` exits 2 with "Can't start: … --ollama-allow-remote", and the URL isn't echoed |
| AC2 A model that can't return valid structured verdicts fails with a clear message, never an unvalidated verdict | e2e `AC2 · a model that can't return valid structured output fails clearly, with no claims` (two paths); `tests/llm/test_ollama.py` (off-schema, after-reply TOO_LONG check, log capture); `tests/llm/test_ollama_context.py` (CONTEXT_UNKNOWN, ≤4096 windows refused, TOO_LONG before send) | same | PASS | **Off-schema:** `demo-small` answers in prose → `ProviderInvalidOutputError` "…may not support structured output. Try a larger model or another one with --ollama-model.", claims `null`, no `__cause__`/`__context__`; captured logs contain no PR text, reply or Ollama URL. **Context too small (TOO_LONG):** `demo-8k` (/api/show reports 8192 tokens) with a 16,208-byte description → `ProviderFailedError` "This review is too large for a local model's context. Try another provider.", with 1 `/api/show` and 0 `/api/chat` requests, so no PR text is sent and nothing is silently truncated. The after-reply check (`prompt_eval_count + eval_count ≥ num_ctx − 256` → TOO_LONG) is covered at the boundary in unit tests |
| AC3 Lists installed models for the settings page | e2e `AC3 · lists the installed models, and Ollama being down is a 200 empty state` (real `prev serve --ollama-url <fake> --ollama-model demo-good`); `tests/test_providers_api.py` | `npx playwright test e2e/ollama-adapter.spec.ts` | PASS | `GET /api/providers` lists claude_code, codex, gemini, ollama (available, "demo-good … doesn't leave this computer"). `GET /api/providers/ollama/models` → reachable, "3 models installed.", sorted names, size and `modified_at` normalized to microseconds. With the fake stopped → 200, `reachable:false`, `models:[]`, a plain-language detail. The server log never contains the fake's URL |
| AC4 HTTP stubbed in tests | e2e `AC4 · the adapter's tests stub all HTTP and pass with no Ollama installed` | `uv run pytest tests/llm/test_ollama.py -q` | PASS | 204 passed with `ollama` not on PATH and nothing listening on 127.0.0.1:11434 |

## Probes (brief items)

- **T1 template-token defang:** turn tokens from Llama 3, ChatML/Qwen, Mistral, Gemma, DeepSeek (fullwidth
  bars), Phi/gpt-oss and Command-R are each broken in the user message, and a faithful quote that contains
  them still validates (`test_each_template_family_is_broken_and_a_faithful_quote_still_matches`). Existing
  U+200B runs in PR text round-trip exactly (D2, fixed).
- **T2 sizing:** num_ctx is sized from the bytes actually sent after breaking tokens (`"<s>"*2000` → 16384).
  num_keep never exceeds num_ctx − 4096. The after-reply check uses the window that was sent (16000+128 →
  TOO_LONG, 16000+127 → ok).
- **Fake server transport:** no compression (the request asks for `identity`); Content-Length or a plain
  chunked body. Both decode to the same claims.
- **No URL, prompt, PR text or reply in logs or errors:**
  `test_no_url_prompt_or_reply_reaches_any_log_line_as_the_runner_logs` captures every record; e2e AC2
  checks the driver's captured log; e2e AC3 checks `prev serve`'s log for the fake's URL.

## Defects

| ID | Severity | Status | Finding |
|---|---|---|---|
| D1 | Low (UX wording) | Open | On Windows, a stopped Ollama reports "Ollama didn't answer in time" rather than "isn't running", because Windows takes about 2 s to refuse a connection to a closed loopback port, which is longer than the 1.5 s status deadline. Re-measured after fix loop 2: `status()` against a closed port returned in 1.25 s (127.0.0.1) and 1.18 s (localhost), so the deadline now holds; only the message is less specific. AC3 still holds (200 empty state). The e2e accepts either message, with a comment. |
| D2 | Low | Fixed in fix loop 2 | PR text that already contained `<​\|im_start\|>` was restored to a real token, so a faithful quote failed validation. The QA strict-xfail test is now a normal passing test. |

## Demo

`specs/ollama-adapter/demo/ollama-adapter.gif` (4.29 MB, 1280 px, 10 fps, about 26.7 s) and
`ollama-adapter.webm` (26.68 s). These are gitignored, and the Lead publishes them to `pr-media`.

1. **AC1:** the request as the fake received it (`format` is the schema, `truncate`/`shift` false, num_ctx
   8192), the claims kept with their quotes checked, and the `prev serve` refusal of a LAN URL (exit 2).
2. **AC2:** demo-small's prose reply → the fixed "may not support structured output" error with no claims;
   then demo-8k → refused as too large before `/api/chat`.
3. **AC3:** `/api/providers`, then the installed models from the fake, then the 200 empty state once the
   fake stops.
4. **AC4:** the adapter's pytest summary on a machine with no Ollama.
