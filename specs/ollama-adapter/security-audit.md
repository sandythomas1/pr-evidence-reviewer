# Security audit: ollama-adapter (#20)

> security-reviewer · audit · 2026-12-01 (overnight run). Scope: `git diff HEAD` plus untracked files (web/e2e excluded).
> Static review, plus offline probes that imported `llm/ollama.py` (neutralise/restore over 76 token shapes, `ollama_endpoint` over 26 URLs).
> No live Ollama. **VERIFIED** = shown in code or by a probe. **SUSPECTED** = depends on Ollama internals this run couldn't check.
> Critical and High block the ship.
> (The reviewer's audit mode writes nothing, so the Lead saved this file verbatim from its report.)

## Verdicts for the threat model
| ID | Verdict | Note |
|---|---|---|
| T1 | **FIXED (turn forgery); LOW residuals** | Every turn/role token of the named families is broken (probe). Non-turn special tokens are missed (L1). Restore is not reversible for text that already holds the broken form (L2). Restore cannot produce a false citation match (VERIFIED). |
| T2 | **PARTIAL: BLOCKING** | (b) `num_keep` is done. (c) the post-check compares against the requested window and treats missing counts as 0 (H1). (a) bytes/2 is not a bound (M1). |
| T3 | **PARTIAL** | Async: bounded by `asyncio.timeout` (OK). Sync `status()`: no deadline while headers arrive (M2). |
| T4 | **FIXED** | Raw ASCII check, `@?#\` refused, rebuilt with `httpx.URL(scheme, host, port)`, `url.host == host` asserted. Edge forms refused or normalised. Every differential parse is classed remote, the safe way. |
| T5 | **FIXED** | `_load_json` catches `(ValueError, RecursionError)` for the tags, envelope and content. Recursion in `_restore_strings` is caught in `_validated`. |
| T6 | **FIXED** | ADR 0004 has the https-origin rule, CLI-only opt-in, key bound to origin, Origin check on writes, transport rules, and template tokens. Small overclaim, see L2. |

## Findings (most severe first)

**H1 [HIGH][SUSPECTED] `llm/ollama.py:368-372`, `:410`; `tests/llm/test_ollama.py:620-637`; `README.md:81`: the T2 post-check fails open.**
- (a) The check compares against the `num_ctx` we requested. Ollama lowers `num_ctx` to the model's trained context
  length and silently truncates (keeping `num_keep` and the tail), so `prompt_eval_count` reports against the lowered
  window and the check passes. This affects any model trained on less context than requested (llama3:8b and gemma2 at 8192, phi3:mini-4k and llama2 at 4096, codellama at 16384). It needs no attacker tricks, just a large PR.
- (b) Missing, bool, negative or huge counts become 0, so a reply without `prompt_eval_count` (the field is `omitempty`) always passes.
- *Exploit:* a large diff makes Ollama drop the middle of the evidence, including hunks that contradict a claim. The model returns "supported" with citations to real lines, with no TOO_LONG and no note. This contradicts README:81.
- *Fix:*
  1. Get the model's context length via `POST /api/show` (`model_info["<arch>.context_length"]`). Use window = min(MAX, model_ctx). Raise TOO_LONG before sending if needed > window.
  2. Run the post-check against the effective window.
  3. Missing or invalid counts fail closed when the worst case (1 token per byte) exceeds window − 256.
  4. Send `truncate: false, shift: false`, which helps where Ollama supports them.
- *Tests:* an 8192-context model with a prompt that needs 16384 gives TOO_LONG and sends no chat. Missing counts with a large prompt give TOO_LONG. The `missing` case passes only when the prompt fits at 1 token per byte.

**M1 [MEDIUM][VERIFIED] `llm/ollama.py:86-87`, `:205-214`: bytes/2 sizing is not an upper bound, and the comment contradicts itself.**
Text such as `a1b2c3…` costs 1 token per byte under Llama-3/cl100k. Keep bytes/2 for sizing only if H1's post-check is sound. Fix the comment, and state that the post-check is the real control.

**M2 [MEDIUM][VERIFIED] `llm/ollama.py:308-314`, `:440`: the sync `status()`/models probe has no total deadline while headers arrive.**
`httpx.Timeout(1.0)` applies per read, so headers dripped one byte every 0.9 s pin a worker for hours. Cross-origin no-cors GETs to the probing routes can exhaust the threadpool. Fix: bound the whole exchange (e.g. run the probe with the async client under `asyncio.run(asyncio.wait_for(...))`, since status() always runs off the loop) or use a watchdog. Test with a transport that stalls before returning headers.

**L1 [LOW]: non-turn special tokens are not broken:** `<tool_call>`, `<tool_response>`, `<think>`, `<bos>`/`<eos>`, `<BOS_TOKEN>`, `[THINK]`, `[TOOL_CONTENT]`, `[gMASK]`, `<sop>`, `<seed:bos>`. None forges a turn. Fix: add an explicit list.

**L2 [LOW]: restore is not reversible** for source that already holds `<​|x|>`. It fails safe, but an author can make contradicting citations drop. Fix: proper escaping (insert one U+200B before any existing run; restore removes exactly one), add U+200B to the hypothesis alphabet, and correct the docstring and ADR's "mapped back exactly".

**L3 [LOW]: `status()` catches only `ReviewerError`.** Any other transport exception becomes a 500. Map any `Exception` to UNEXPECTED, raised outside the except block.

**L4 [LOW]: refused URLs keep the parser error in `__context__`.** Raise after the except block, as elsewhere.

## Verified as sound
- **Leakage:** errors are raised outside except blocks, logs carry the status code only, and httpx/httpcore are held at WARNING.
- **Event loop:** `resolve_provider` (to_thread) is used in claims and verdicts. The probing routes are sync.
- **Clients:** `trust_env=False`, no redirects, `Accept-Encoding: identity`, other encodings refused, raw byte caps, and a per-chunk deadline.
- **Remote handling:** the CLI validates before start, and there's no SSRF.
- **Models endpoint:** no parameters, capped, no ACAO header.
- **System prompts:** constants. No dependency changes.

## Required before ship
H1 (fix, tests, and correct README:81), plus the M1 comment fix. M2 is strongly recommended in this feature. L1–L4 are recommended.

## Re-verification after fix loop 2 (02:20, security-reviewer, read-only): CLEAR, nothing blocking
| ID | Verdict | Evidence |
|---|---|---|
| H1 | **FIXED** | `_window` reads `/api/show` and fails closed (CONTEXT_UNKNOWN / MODEL_MISSING / HTTP) before any PR text is sent. Only successes are cached. `num_ctx` ≤ min(65536, trained length). The post-check runs against the same window, with worst-case substitution for missing counts. `truncate`/`shift` false are sent and tested. |
| M1 | **FIXED** | The comment and docstring say bytes/2 is an estimate, and the post-check is the control. |
| M2 | **FIXED** | The probe is async under one `asyncio.timeout` covering connect, headers and body. Test: headers never arrive. |
| L1 | **FIXED** | Extra special tokens are broken. `<start_of_image>`, `[IMG]`, `[ARGS]` and `[CALL_ID]` remain; none opens a turn. |
| L2 | **FIXED** | Exact escaping; a 200k-string fuzz round-trips exactly. |
| L3 | **PARTIAL (LOW)** | `status()` catches any exception, but `GET /api/providers/ollama/models` still catches only `ReviewerError`: an unexpected transport error there is a 500 (no data leaks). |
| L4 | **FIXED** | Raised outside the except block. |

Accepted LOW residuals (follow-ups, not blocking): the L3 route catch; the window cache never expires (a re-pulled
tag with a shorter context is still covered by `truncate:false` on current Ollama); old Ollama versions may
undercount cached prompt tokens (SUSPECTED); `asyncio.run` shutdown can wait on a hung `getaddrinfo` for a
host *name* (loopback IPs are unaffected); no test for the running-loop fallback in `_run_blocking`.
