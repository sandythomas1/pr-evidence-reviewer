# Review: Ollama adapter with a structured-output capability check (#20)

> **Phase:** Review · **Date:** 2026-12-01 · Lead consolidation (overnight run)

## Reviewers
- **qa-tester:** PASS, 4/4 ACs (see verification.md), run against the code after fix loop 2. Results: pytest 1569 passed / 4 skipped; ruff, black and mypy clean; web lint, format, typecheck, 88 tests and build all pass; Playwright 12/12. D1 (LOW, open, wording only): on Windows a stopped Ollama can show "didn't answer in time" instead of "isn't running", because Windows takes ~2 s to refuse a closed loopback port. D2 was fixed by the implementer.
- **security-reviewer:**
  - **Threat model (before code):** 2 HIGH (T1: chat-template tokens in PR text could forge turns; T2: an undersized context could truncate the system prompt), 4 MEDIUM (T3–T6), and LOWs. All were fixed in fix loop 1.
  - **Audit:** BLOCKING on H1. The context post-check failed open: Ollama silently lowers `num_ctx` to the model's trained context and truncates, and missing token counts passed.
  - **Fix loop 2:** H1 plus M1, M2 and L1–L4. Re-verified **CLEAR** (see security-audit.md).
- **Lead diff review:**
  - The PR text goes only to the URL fixed at startup. Nothing in a request can change it. Non-loopback URLs are refused unless the person passes `--ollama-allow-remote`.
  - Errors and logs carry fixed messages and status codes only, never the reply body, prompt or PR text.
  - Every reply goes through `validate_output` after the template tokens are restored, so an off-schema reply is never turned into a verdict (AC2).

## Findings
| Sev | Finding | Resolution |
|---|---|---|
| HIGH | H1: the context check failed open, so a large diff could be silently cut and still get "supported" | Fixed. The runner reads the model's trained context length from `/api/show` and refuses TOO_LONG before sending anything. An unknown length is refused as CONTEXT_UNKNOWN. Missing counts are replaced by the worst case, and `truncate`/`shift` are false. Re-verified. |
| MEDIUM | M1: the bytes/2 estimate was described as a bound | Fixed: it's documented as an estimate, and the post-check is the control. |
| MEDIUM | M2: the status probe had no deadline while headers arrive | Fixed: one 1.5 s `asyncio.timeout` covers the whole exchange, with a stalled-headers test. |
| LOW | L1, L2, L4 | Fixed (more special tokens are broken, escaping is exact, and errors are raised outside except blocks). |
| LOW | L3: `GET /api/providers/ollama/models` still catches only `ReviewerError`, so an unexpected transport error there gives a 500 | Accepted as a follow-up. No data leaks. `status()` itself is fixed. |
| LOW | The per-model window cache never expires | Accepted. A re-pulled tag with a shorter context is still covered by `truncate:false` on current Ollama. |
| LOW | `asyncio.run` shutdown can wait on a hung `getaddrinfo` for a host *name* | Accepted. The default is a loopback IP, which is unaffected. |
| LOW | No test for the running-loop fallback in `_run_blocking` | Accepted. No caller uses that path today. |
| INFO | Models with 4096 or less context are always refused, because the 4096-token reply allowance alone fills them | Intended: such models can't hold a review safely. The message names the model and suggests another. |
| SUSPECTED | Old Ollama versions may undercount cached prompt tokens | Accepted residual. Current Ollama refuses instead of truncating, because `truncate:false` is sent. |

No real Ollama was available tonight. Every test stubs HTTP (AC4). The `/api/show` and `truncate`/`shift` fields follow Ollama's documented API, but they haven't been checked against an installed version.

No open blocking finding.
