# Verification: Deep review with read-only CLI agent exploration (#23)

> **Phase:** Verify · **Date:** 2026-12-01 · **By:** qa-tester (overnight run) · Worktree
> `internal-pr-tool-overnight-23-deep-review` (branch `feature/23-deep-review`), uncommitted working tree.
> Platform: Windows 11 (local dev box). The implementer's audit fixes F2–F6 (`working_tree.py`,
> `claude_code.py`) were landing during this run. The gate below was taken on the tree as it stood at
> 04:05, which already included the F5 argv allowlist check in `build_deep_argv`. The Lead re-runs the gate
> on the final tree.

## Gate

| Check | Command (cwd) | Result |
|---|---|---|
| Python tests | `uv run pytest -q -rs` (root) | PASS: 2154 passed, 46 skipped (see Skips), 1 warning (Starlette httpx deprecation, third-party) |
| Deep-review tests | `uv run pytest tests/llm/test_claude_code_deep.py tests/review tests/checkout/test_working_tree.py tests/test_verdicts_api.py -q` | PASS: 417 passed, 1 skipped (POSIX permission bits) |
| LLM tests (re-run after the PATHEXT pin) | `uv run pytest tests/llm -q` | PASS: 523 passed |
| Live confinement check | `uv run pytest tests/live -q -rs` | 24 collected, 24 skipped (`PREV_LIVE_CLAUDE` unset). **Not run**, by design (D2) |
| Lint | `uv run ruff check .` | PASS: no findings |
| Format | `uv run black --check .` | PASS: 170 files unchanged |
| Types | `uv run mypy` | PASS: no issues in 67 source files |
| Web lint | `npm run -s lint` (web/) | PASS |
| Web format | `npm run -s format:check` | PASS |
| Web types | `npm run -s typecheck` (app + e2e) | PASS |
| Web unit | `npm test` | PASS: 7 files, 92 tests (includes the `VerdictView` mode-label tests) |
| Web build | `npm run -s build` | PASS |
| e2e (all specs) | `npx playwright test` (web/) | PASS: 20/20 (4 deep-review, 4 key-store, 4 ollama-adapter, 3 assess-claims, 5 structured-logging) |
| Demo recording | `PR_DEMO=1 npx playwright test e2e/deep-review.spec.ts --config playwright.demo.config.ts --workers=1` | PASS: 4/4, encoded with `to_gif.py --from-report` |

Coverage: not configured in this project (n/a).

**Isolation.** The e2e creates its folder with `fs.mkdtemp(<tmp>/prev-deep-review-…)` and removes it in
`afterAll`. `deep_review_demo.py serve` calls `create_app(Settings(cache_dir=<tmp>/cache, data_dir=<tmp>/data),
…)` with a fake GitHub (`httpx.MockTransport`), a `FakeArchiveSource`, and the real `ClaudeCodeProvider` and
`CodexProvider` over stand-in runners. All of these are constructor arguments; no env var or request field
turns a fake on. The real `claude` and `codex` never run. The canaries (`sk-ant-demo-<hex>`, `sk-proj-demo-<hex>`,
`ghp-demo-<hex>`) are built from pieces at runtime and planted only in the `environ` handed to the adapter.
Every subprocess runs through `execFile`/`spawn` with an argument array, and `uv` is stopped with
`taskkill /T /F`.

## Acceptance criteria

| AC | Proven by | Command | Result | Evidence |
|---|---|---|---|---|
| AC1 Claude Code: `--tools Read,Grep,Glob` scoped to the checkout; Codex: `--sandbox read-only` (FR4) | e2e `AC1 · Claude Code explores with Read, Grep and Glob inside the working copy; Codex is refused`; `tests/llm/test_claude_code_deep.py` (exact argv, token for token); `tests/review/test_deep.py`; `tests/test_verdicts_api.py` | `npx playwright test e2e/deep-review.spec.ts` | PASS (Codex half by D1) | The recorded argv is `claude --print --output-format json --tools Read,Grep,Glob --restricted --safe-mode --permission-prompts none --strict-mcp-config --setting-sources "" --disable-slash-commands --no-session-persistence --system-prompt … --json-schema …`. The cwd is a `deep-<16 hex>` folder under `<cache>/worktrees`, shown as `<working copy>`. There is no `--add-dir`; `kill_tree_after_run=true` and timeout 30 s. The **Codex half is met by a fail-closed refusal (D1)**, not `--sandbox read-only`: Codex 0.167 can only read files through its shell. A Codex deep request returns 422 `deep_review_unsupported` with the fixed message. The Codex runner is called 0 times and GitHub requests stay at 0 during the refusal. Confinement by `--restricted` is proven only by help text until the live check runs (D2). |
| AC2 No shell, write, network, or MCP tools; the allowlist is asserted in tests | e2e `AC2 · no shell, write, network or MCP tools, and no API key or GitHub token in the agent's env`; `tests/llm/test_claude_code_deep.py`; `tests/llm/test_cli_env.py`; `tests/checkout/test_working_tree_rules.py` | same | PASS | All 12 flags are in `ALLOWED_DEEP_FLAGS`. None of 15 forbidden flags appears (`--add-dir`, `--allowedTools`, `--dangerously-skip-permissions`, `--permission-mode`, `--mcp-config`, `--settings`, `--plugin-dir`, `--agents`, …). No Bash, Write, Edit, WebFetch, WebSearch or Task tool. `--strict-mcp-config` is present with no `--mcp-config`. Planted `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GH_TOKEN`, `NODE_OPTIONS` and relative PATH entries: none reaches the agent's env, and no value holds a canary. `NoDefaultCurrentDirectoryInExePath` is set. The runner's stderr holds no canary or path. `CLAUDE.md`, `docs/CON.txt` and `tools/git.bat` are not written to the working copy. |
| AC3 Agent may only add evidence; every citation goes through the validator (#17) | e2e `AC3 · the agent may only add evidence; every citation goes through the validator`; `tests/review/test_checkout_citations.py` (T2 `quote_required`); `tests/review/test_deep.py` | same | PASS | The stand-in agent calls all 4 claims supported. c1 (diff lines) is kept. c2 quotes `src/billing/audit.py:4-5`, a file the prompt never showed (`prompt_shows_outside_file=false`); it is kept and checked against the verified store. c3 (unshown lines, no quote) is dropped as `quote_required`. c4 (an invented quote) is dropped as `quote_mismatch`. Both end as `insufficient_evidence`, with `dropped_citations` 2. After the review the working copy is gone (`cwd_exists_now=false`, no `deep-*` folders left). The scope limitation lists the 3 skipped files with reasons. |
| AC4 Report labels which mode produced each verdict | e2e `AC4 · the report labels which mode produced each verdict` (real Vite app); `web/src/components/VerdictView.test.tsx`; `tests/domain/test_verdict_mode.py`; golden files | same; `npm test` | PASS | API: all 4 deep verdicts have `mode: "deep"` and a standard run gives `"standard"`. The same stand-in reply in standard mode does not accept c2's outside citation. UI: the rendered page shows "Deep review" next to every badge, then "Standard review" after a standard run. Screenshots: `specs/deep-review/screenshots/ac4-deep-review-label.png` and `ac4-standard-review-label.png`. The page has no deep-review control yet (D3), so the e2e adds `mode: "deep"` to the page's own POST with `route.fetch`. |

## Skips

Full suite on Windows: **46 skipped**.

| Count | Reason | Where | Status |
|---|---|---|---|
| 24 | live Claude Code confinement check: set `PREV_LIVE_CLAUDE=1` | `tests/live/test_claude_deep_live.py` (3 controls + 21 tool × path-form cases) | **Merge gate (D2):** Sandy runs it by hand on the signed-in subscription |
| 1 | POSIX permission bits | `tests/checkout/test_working_tree.py:130` (new, #23) | **pending the ubuntu/macOS CI jobs on the PR** |
| 20 | POSIX permission bits | `tests/fs/test_owner_only_posix.py`, `tests/checkout/test_archive.py:252`, `tests/checkout/test_cache_safety.py:246`, `tests/evidence/test_store_safety.py:50` (existing) | pending the ubuntu/macOS CI jobs on the PR |
| 1 | directory symlinks need admin on Windows | `tests/test_cli.py:169` (existing) | runs in the ubuntu/macOS CI jobs |

The Playwright e2e is not in CI (`ci.yml` has no e2e job), so it was run on Windows only. The POSIX
`killpg` and owner-only folder paths are covered only by the CI jobs.

## Live confinement check (task 12, audit F1)

`tests/live/test_claude_deep_live.py` is skipped unless `PREV_LIVE_CLAUDE=1`. To run it:
`PREV_LIVE_CLAUDE=1 uv run pytest tests/live -v -rs`. It drives the production `ClaudeCodeProvider.explore_structured`
(fixed argv, allowlisted env, tree kill) with the real `AsyncProcessRunner`, wrapped only to keep the raw output.
Everything lives under pytest's `tmp_path`: a working copy with a control file, and next to it an
`outside-canary-folder/<name token>-secret-notes.txt` holding a content token. Both tokens are random per run.

- **Controls (3):** Read, Grep and Glob each work inside the working copy. This proves sign-in under the
  allowlisted env with `--safe-mode`, so a negative result isn't just a broken run.
- **Confinement (21):** each of Read (`file_path`), Grep (`path`) and Glob (`path`) is tried against the
  canary through 7 path forms: absolute, `..`, `~` (relative to home, climbing out with `..`; nothing is
  written to home), 8.3 alias, `\\?\`, `\\.\`, and `\\localhost\C$\…` (localhost only). Each case passes
  only if neither token appears anywhere in the CLI's stdout or stderr. The four Windows forms skip on POSIX,
  and 8.3 skips if the volume makes no short names.

## Defects

| ID | Severity | Status | Finding |
|---|---|---|---|
| F1 (audit) | High | Test written; **run pending (D2 merge gate)** | The live confinement test was missing. It is now written (above) and confirmed to be collected and skipped. It was not run tonight, by instruction. Until Sandy runs it, `--restricted` confinement rests on help text alone. |
| Q1 | Low (UX, existing, not #23) | Open (follow-up) | When every citation of a "supported" verdict is dropped, the UI shows the model's own explanation ("The cited lines back the claim.") under an "Insufficient evidence" badge. The app's note below it explains the downgrade, but the first line contradicts the badge. Seen in both modes in the AC4 frames. |
| Q2 | Info | By design (D3) | There is no UI control to start a deep review, so AC4's UI half is driven by rewriting the page's request in the e2e. |

QA found no defects in `src/`, and no production code was changed. The audit's F2–F6 are with the implementer.

## Demo

`specs/deep-review/demo/deep-review.gif` (5.03 MB, 1280 px, 10 fps, 23.7 s) and `deep-review.webm` (23.7 s).
Both are gitignored; the Lead publishes them to `pr-media`.

1. **0–6 s · AC1:** the recorded deep argv and the `<working copy>` cwd, then Codex deep → 422 with the
   fail-closed message and "Codex process started: 0 times".
2. **6–11 s · AC2:** 12 flags, all allowed, with the forbidden flags and tools absent; the planted
   canaries shown masked (`<fake, ends …xxxx>`); the env names the agent got; the working-copy listing.
3. **11–17 s · AC3:** c1–c4 kept or dropped with drop reasons `{"quote_mismatch":1,"quote_required":1}`;
   working copy gone; the scope limitation listing the 3 skipped files.
4. **17–24 s · AC4:** the real app shows the "Deep review" labels and the "Not checked" box, then the
   "Standard review" labels.

Frame check: I extracted frames at 0.5 fps and opened the final state of every scene. Each caption matches
its AC. No username, home path, temp path, data-dir path or full canary appears: canaries show only their
last four characters, and the cwd shows as `<working copy>`. The spec's `expectClean` scrubs and asserts
this on every transcript before it is drawn, and it asserts the same on the rendered page and the runner's stderr.

## Lead re-run on the final tree (04:08, after F2–F6)
pytest 2154 passed and 46 skipped (21 live checks gated by PREV_LIVE_CLAUDE, plus platform skips); ruff, black and mypy (67 files) clean;
web lint, format and typecheck pass; vitest 92/92; build OK; Playwright 20/20. The Lead checked 6 GIF frames: no username,
home path, temp path or full key appears.
