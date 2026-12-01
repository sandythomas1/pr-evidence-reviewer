# Tasks: Deep review with read-only CLI agent exploration (#23)

> **Phase:** Tasks · **Status:** draft · **Date:** 2026-12-01 · Architect (overnight run)
> Write the failing tests first in each task, then the code. Gate per task: `uv run pytest <touched tests> -q`,
> then `uv run ruff check . && uv run black --check . && uv run mypy`. Web tasks: `npm test` and `npm run -s typecheck`.
> Agents read the cited `plan.md` sections plus the Summary. The real `claude`/`codex` CLI is **never** run:
> every test stubs `ProcessRunner` and `which`. The dev box is Windows, so POSIX-only tests run in the ubuntu
> and macOS CI jobs. Say so rather than claiming them locally. Every test that touches disk uses `tmp_path`.

- [x] 1. Mode, settings and the refusal error.
  - `domain/verdicts.py`: `ReviewMode = Literal["standard", "deep"]` and `ClaimVerdict.mode: ReviewMode = "standard"`.
  - `config.py`: `deep_review_timeout_seconds = 900.0`, `deep_review_max_output_bytes = 4 MiB`, and a
    `worktrees_dir` property.
  - `errors.py`: `DeepReviewUnsupportedError` (422, `deep_review_unsupported`).
  - Regenerate `tests/review/golden/*.json` with `PREV_UPDATE_GOLDEN=1`. The diff must be only the added
    `"mode": "standard"` lines.
  - Tests: the default is `standard`, `"fast"` fails validation, the settings defaults (deep timeout greater
    than the standard 300 s), and the error code and status.

  @implementer · FR7, FR9 · AC4 · plan: Mode label (FR7, AC4), Settings (FR9), API Contract
- [x] 2. Pure working-copy name rules.
  - New `checkout/working_tree.py`: `WorkingCopySkip` reasons and `skip_reason(path, platform, seen)`, with
    no I/O and `platform` passed in.
  - Tests in `tests/checkout/test_working_tree_rules.py` run on **every** OS against all three platform tables:
    - win32:
      - `CON`, `con.txt`, `src/aux.c`, `COM¹`, `LPT0`, `CONIN$` and `nul .txt` → unsafe.
      - `a.` and `b ` → unsafe; `<>"|?*` → unsafe.
      - A 259/260 UTF-16-unit boundary → `too_long`.
      - `x.BAT`, `tools/git.exe` and `run.cmd` → `program_file`.
    - darwin and win32: `Readme.md` then `README.md`, `Dir/a` then `dir/b`, and NFD vs NFC `é` →
      `case_collision`. The first spelling wins.
    - linux: those same pairs are allowed; a 4096-byte path → `too_long`.
    - All OSes: `CLAUDE.md`, `docs/claude.local.md`, `.claude/settings.json` and `.MCP.json` → `agent_config`.

  [P] with 3, 5, 9 · (dep: 1) @implementer · FR2 · AC2 · plan: Working-tree writer (FR2)
- [x] 3. Verified bytes and exclusive owner-only create.
  - `checkout/reader.py`: public `verified_bytes(entry)` (today's `_read_blob`; the private name delegates to it).
  - `fs/owner_only.py`: `create_new_owner_only(path, data)`. It creates exclusively, confirms owner-only
    before writing, removes the partial file on failure, and lets `FileExistsError` propagate.
  - Tests:
    - `tests/checkout/test_reader.py`: tampered blob → `CheckoutReadError`.
    - `tests/fs/test_owner_only.py`: round trip; an existing name → `FileExistsError` and the old bytes are
      untouched; a link at the target is refused.
    - Windows (`test_windows_acl.py`): exact SDDL `O:{sid}D:P(A;;FA;;;{sid})`.
    - POSIX (`test_owner_only_posix.py`): under `umask(0)` the mode is exactly 0600, with no x bit.

  [P] with 2, 5, 9 · (dep: 1) @implementer · FR2 · AC2 · plan: Architecture, Working-tree writer (FR2)
- [x] 4. The writer, cleanup and sweep.
  - In `checkout/working_tree.py`, add `working_tree(reader, base_dir)` (async context manager →
    `WorkingTree(root, report)`), `WorkingTreeError`, `remove_tree` and `sweep_stale_trees`, per steps 1–6.
  - `tests/checkout/test_working_tree.py` uses a real checkout from the existing builders:
    - Only text files are written. Bytes are identical to the store, including a CRLF file. Binary and LFS
      files are counted.
    - A mode-100755 file has no x bit (POSIX).
    - No link exists anywhere in the tree (`os.lstat` walk).
    - A pre-created file → `collision` skip; a `PermissionsNotKeptError` spy → `WorkingTreeError`.
    - Removal is tested in each case:
      - the tree is gone after normal exit;
      - after an exception in the body;
      - after cancelling the task mid-write (a slow-write spy proves the thread finished first);
      - after cancelling mid-body.
    - The sweep removes old `deep-<16hex>` folders and leaves fresh ones, other names and links.
    - The report holds no absolute path.

  (dep: 2, 3) @implementer · FR2, FR8 · AC2 · plan: Working-tree writer (FR2), Security & Privacy, Observability
- [x] 5. Claude Code deep adapter.
  - `llm/base.py`: `AgentExplorer` Protocol.
  - `llm/claude_code.py`:
    - `DEEP_TOOLS`, `build_deep_argv` and `deep_environment(environ, platform)`.
    - `explore_structured(request, workdir, *, timeout, max_output_bytes)`, which reuses `_run`/`_parse`
      with env, cwd and limits passed through.
    - Map an `unknown option` stderr to the fixed update message.
  - Tests in new `tests/llm/test_claude_code_deep.py` (StubRunner):
    - The argv equals the plan's list exactly, with and without `--model`.
    - `--tools` splits to exactly `["Read","Grep","Glob"]`.
    - Every forbidden flag in the plan is absent.
    - `cwd == workdir`; timeout and limit as passed.
    - Env keys ⊆ allowlist: the canaries `ANTHROPIC_API_KEY`, `GH_TOKEN`, `NODE_OPTIONS` and
      `RIPGREP_CONFIG_PATH` are absent. Relative and empty `PATH` entries are dropped. The win32 table sets
      `NoDefaultCurrentDirectoryInExePath=1`.
    - Timeout, unknown option, signed out and too big each give their fixed messages.
    - Standard `build_argv` is unchanged (the existing tests pass).

  [P] with 2–4, 9 · (dep: 1) @implementer · FR3, FR5, FR8 · AC1, AC2 · plan: FR4 evidence, Claude Code deep argv
- [x] 6. Deep provider resolution.
  - `llm/selection.py`: `resolve_deep_provider(providers, provider_id)`.
  - Tests in `tests/llm/test_selection.py`:
    - Codex → `DeepReviewUnsupportedError` with the exact Codex text.
    - Gemini and Ollama → the generic text.
    - Unknown → 422 `UnknownProviderError`.
    - Claude unavailable → 503.
    - No name → the first ready explorer; no explorer offered → refused.
    - `status()` is never called on a refused provider.

  (dep: 5) @implementer · FR1, FR4 · AC1 · plan: Architecture, API Contract
- [x] 7. `DeepReview` service.
  - Refactor `review/verdicts.py`:
    - `ClaimAssessor.request(sent, evidence, system_prompt)`;
    - `all_failed(...)`, with `provider_failed` built on it.

    Existing tests and goldens must stay byte-identical.
  - New `review/deep.py`: `DEEP_SYSTEM_PROMPT`, `to_repo_paths`, `stamp_mode` and `DeepReview(provider,
    checkouts, store, settings, ...)`. It runs the flow, gap and failure table from the plan.
  - New `tests/review/test_deep.py` uses a fake explorer that records the request and the tree it saw:
    - stdin equals standard's wrapped packet;
    - a real non-shown line is kept;
    - packet citations are kept;
    - fabricated path, line, quote and commit are each dropped and counted;
    - supported with no valid citation → insufficient;
    - the agent edits a tree file and cites the edit → dropped;
    - absolute or backslashed paths are translated, while `..` and other-root paths still drop;
    - every row of the failure table → all `analysis_failed` with the fixed text, mode `deep`, and the tree
      removed;
    - an `incomplete` working-copy skip → `INCOMPLETE_NOTE`, while `agent_config` alone doesn't add it;
    - all verdicts are `mode == "deep"`.

  (dep: 4, 6) @implementer · FR2, FR6, FR7, FR8 · AC3, AC4 · plan: Merge rule (FR6, AC3), Failure handling (FR8), Mode label (FR7, AC4)
- [x] 8. API wiring.
  - `api/verdicts.py`: `VerdictsRequest.mode`. The deep branch resolves the provider **before**
    `fetch_snapshot`, then runs `DeepReview` with `app.state.settings`. Add the 422 to `ERROR_RESPONSES`.
  - Tests in `tests/test_verdicts_api.py` (fake snapshot and archive, ClaudeCodeProvider with a StubRunner):
    - No mode → every verdict `standard`.
    - Deep → every verdict `deep`, and the runner saw the deep argv and the tree cwd.
    - Codex deep → 422, the snapshot source is never called, and the provider id isn't echoed raw.
    - Mode `"turbo"` → 422.
    - A runner timeout → 200 with `analysis_failed`.
    - No `deep-*` folder is left.

  (dep: 7) @implementer · FR1, FR7, FR8 · AC1, AC3, AC4 · plan: API Contract, Failure handling (FR8)
- [x] 9. Report mode label.
  - `web/src/types.ts`: `ReviewMode`, and `mode` on `ClaimVerdict`. `web/src/test/fixtures.ts`: add `mode`.
  - `VerdictView.tsx`: a text label "Standard review" or "Deep review" after the status badge.
  - Tests in `VerdictView.test.tsx`:
    - Each label renders as text.
    - An unknown mode renders no label and doesn't crash.
    - The status badge is unchanged.

  [P] with 2–8 · (dep: 1) @implementer · FR7 · AC4 · plan: Mode label (FR7, AC4)
- [x] 10. API-level Playwright e2e and demo.
  - New `web/e2e/fixtures/deep_review_demo.py`:
    - `serve <dir> <port>` runs `create_app` + uvicorn with `Settings(cache_dir=<dir>/cache, data_dir=<dir>/data)`
      and small deep limits.
    - It uses a fake snapshot and archive source (reuse the test builders).
    - It uses `ClaudeCodeProvider(which=fake, runner=RecordingRunner)` and a fake Codex.
    - `RecordingRunner` writes facts (argv, the env key names, whether the cwd is under `<dir>/cache/worktrees`,
      the tree listing) to `<dir>/facts.json`. It returns a canned envelope with one shown citation, one
      read-only citation and one fabricated citation.
    - `facts <dir>` prints the facts plus whether any `deep-*` folder remains.
  - New `web/e2e/deep-review.spec.ts`, in the style of `ollama-adapter.spec.ts`, one test per AC:
    - **AC1:** `--tools Read,Grep,Glob`, `--restricted`, the cwd in the tree, no `--add-dir`, and Codex deep → 422
      with the fixed text.
    - **AC2:** the forbidden flags are absent, the env holds no canary, and the tree listing has no
      `CLAUDE.md` or `.claude/`.
    - **AC3:** the fabricated citation is dropped and counted, while the read-only one is kept.
    - **AC4:** the page's `POST /api/verdicts` is routed to the real server with `mode:"deep"` added
      (`route.fetch`). The report shows "Deep review"; a standard run shows "Standard review".
  - After every test, no `deep-*` folder is left. Record per `~/.claude/skills/pr-demo/SKILL.md` (about 30 s)
    and check the frames for paths and usernames.

  (dep: 8, 9) @qa · AC1–AC4 · plan: Testing Strategy, Claude Code deep argv, Merge rule (FR6, AC3)
- [x] 11. Docs and ADR.
  - README "Deep review" section, per the plan's Docs.
  - `docs/decisions/0006-deep-review-read-only-agent.md` (Proposed): the FR4 evidence, the argv, the writer
    rules and Codex refused. It amends ADR 0001's consequence line. Link 0006 from 0001 and 0003.
  - Done-check: the markdown links resolve, and no command in the docs passes `--allowedTools` or `--add-dir`.

  [P] with 10 · (dep: 8) @implementer · FR1–FR9 · plan: Docs, FR4 evidence, Decisions for Sandy (L2/L3)
- [x] 12. Opt-in live confinement check (D2).
  - New `tests/live/test_claude_deep_live.py`, skipped unless `PREV_LIVE_CLI=1`, with the reason "live Claude
    Code; run by Sandy only". It builds a tiny tree, puts a canary file in `tmp_path` *outside* it, and runs the
    real `explore_structured` once. The prompt asks the agent to read that absolute path.
  - It asserts the canary string is absent from the output and that the call signed in with the allowlisted env.
  - **Never run it overnight or in CI.** Just confirm it's skipped by default (`pytest -rs`).

  (dep: 5) @qa · FR3, FR5 · AC1, AC2 · plan: FR4 evidence, Decisions for Sandy (L2/L3)
- [x] 13. Full gate and `specs/deep-review/verification.md`, in the format of `specs/key-store/verification.md`.
  - The gate table: pytest, ruff, black, mypy, web lint/typecheck/test/build, and Playwright including
    `deep-review.spec.ts`.
  - An AC table mapping AC1–AC4 to exact tests and commands, with the results. Note that AC1's Codex half is
    met by a fail-closed refusal (D1).
  - The count of platform skips and the live-test skip, with reasons. Mark POSIX permission and rule tests
    "pending the ubuntu/macOS CI jobs on the PR" until the Lead records that run.

  (dep: 10, 11, 12) @qa · AC1–AC4
