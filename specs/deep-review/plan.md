# Plan: Deep review with read-only CLI agent exploration (#23)

> **Phase:** Plan · **Status:** draft · **Date:** 2026-12-01 · Architect (overnight run)
> The *how* for `spec.md` (FR1–FR9, AC1–AC4). FR4 is settled from evidence below: **Codex fails closed.**
> Three items are for Sandy (see "Decisions for Sandy"). None of them blocks the build: each has a safe default
> that the plan implements. No new dependency.

## Summary
A review request can now carry `mode: "deep"`. Deep review keeps every step of standard review: lease the
verified checkout, build and save the same evidence packet, and render it with the same boundaries. It then
writes a **private working copy** of the head commit's text files from the verified store into
`<cache>/worktrees/deep-<random>/`, using a dedicated writer that refuses unsafe names, never makes a link or
an executable bit, and always deletes the copy. Claude Code runs inside that folder with `--tools Read,Grep,Glob`
and `--restricted`, which confines its file tools to the working directory. The agent gets the full packet in
its prompt, so it starts from everything standard review would use. Its reply goes through the **same**
`verdict_set` and `CheckoutCitationChecker`, with `shown=None`. Citations are checked against the verified
blob store, never the working copy. Every verdict carries `mode`. Codex is refused with a fixed message, since
it can only read files through its shell (FR4). Agent failures mark the claims "Analysis failed", as in #18.

## FR4 evidence (help output and local files only; no prompt was sent to either CLI)
**Codex CLI 0.167.0: it can't explore without a shell, so it is refused.**
- `codex exec --help`: `--sandbox` "Select the sandbox policy to use when executing model-generated **shell
  commands**". The sandbox only limits a shell. It doesn't replace one.
- `codex features list` has no file-read, list or grep feature (`search_tool`/`tool_search` are `removed`);
  the rest are the shell (`shell_tool`, `unified_exec`), a JS orchestrator, connectors (MCP) and UI tools.
- The model catalog inside `codex.exe` lists `experimental_supported_tools` as only `[]` or
  `["send_user_message_async","clock"]`. `read_file` occurs only as an internal exec-server filesystem op
  (`fs.read_file`, "remote fs read_file"), not as a model tool. The adapter's own audit (#19, `llm/codex.py`
  docstring, `codex debug prompt-input`) lists what's left with shell and exec disabled: exec orchestrator,
  apply_patch, MCP resource listing, user input, clock, sleep and sub-agents. None of these reads a file.
- So the agent could read the checkout only through its shell or an MCP server. A shell under
  `--sandbox read-only` can still run `./script` or `python x.py` from the checkout, which breaks "never execute
  PR code". AC2 forbids MCP. **Result:** deep mode refuses Codex (FR1, FR4). Decision D1 asks Sandy about the
  long-term option.

**Claude Code 2.1.333: the restriction holds, with one more flag.**
- `--tools <tools...>`: "Built-in tools to make available: "" for none … or tool names". This is an
  availability allowlist, so `Read,Grep,Glob` are the only built-in tools that exist. MCP tools aren't built-in.
  `--strict-mcp-config` with no `--mcp-config` stays.
- **Read, Grep and Glob can reach outside the cwd by default.** They take absolute paths (Claude Code reads
  outside its working directory without asking; only writes are confined). With no other flag, an injected
  instruction could read `~/.claude/.credentials.json`, `~/.ssh/*`, or a UNC path `\\host\share` (an SMB/NTLM
  leak on Windows), and the contents would go to the model. `--add-dir` only *widens* access, so leaving it
  out doesn't contain anything.
- **Containment is `--restricted`:** "confines the file tools to the working directories (--add-dir included)",
  removes code-running tools and WebFetch unless `--tools` names them, ignores user/project/local settings,
  and refuses bypassPermissions. `--permission-prompts none` means anything that would prompt is denied.
- **`--allowedTools` must never be passed.** It is a permission *pre-approval*, not a restriction. `Read` there
  would pre-approve reads of any path. ADR 0001's consequences name `--allowedTools Read,Grep,Glob`, and
  ADR 0006 corrects that.
- `--bare` is unusable because it forces `ANTHROPIC_API_KEY` auth (no OAuth sign-in). The flags that must stay
  from standard: `--print`, `--output-format json`, `--strict-mcp-config`, `--setting-sources ""`,
  `--disable-slash-commands`, `--no-session-persistence`, `--system-prompt`, `--json-schema`.
- Help text isn't proof of behaviour. D2 asks for one opt-in live confinement check before merge (task 12).

## Architecture
```
POST /api/verdicts {pr_url, claims, provider?, mode:"deep"}
  resolve_deep_provider ── unknown 422 · unavailable 503 · not deep-capable 422 (before any GitHub call)
  fetch snapshot ─> ensure_grounded ─> DeepReview.run
    lease checkout ─> CheckoutReader ─> build_packet ─> save ─> render_packet (text, shown)
    async with working_tree(reader, settings.worktrees_dir) as tree:        # text files only, owner-only
        ClaudeCodeProvider.explore_structured(request, cwd=tree.root, deep argv, allowlisted env,
                                              settings.deep_review_timeout_seconds, ..._max_output_bytes)
    # tree removed here: finally + shield, also on error and cancellation
    to_repo_paths(output, tree.root) ─> verdict_set(checker=CheckoutCitationChecker(reader, head, None, index=shown))
    + working-copy gaps ─> stamp mode="deep" on every ClaimVerdict
```
- **`llm/base.py`:** a `@runtime_checkable` Protocol `AgentExplorer` (`id`, `name`,
  `explore_structured(request, workdir, *, timeout, max_output_bytes)`). Only `ClaudeCodeProvider` implements it.
- **`llm/claude_code.py`:** `DEEP_TOOLS = ("Read", "Grep", "Glob")`, `build_deep_argv(...)` and
  `explore_structured`. It reuses `_run`/`_parse` (with `env` and per-call limits passed through) and calls
  `refuse_if_in_start_folder`. `build_argv` (standard) is unchanged.
- **`llm/selection.py`:** `resolve_deep_provider(providers, provider_id)`. A named provider →
  `select_provider`, then `isinstance(p, AgentExplorer)`, or else `DeepReviewUnsupportedError`. No name → the
  first ready provider among the explorers. If no explorer is offered at all → refused.
- **`checkout/working_tree.py` (new):** pure name rules plus the writer, the cleanup and the stale sweep (next
  section). **`checkout/reader.py`:** a public `verified_bytes(entry) -> bytes` (today's `_read_blob`: size and
  git-blob SHA checked).
- **`fs/owner_only.py`:** a public `create_new_owner_only(path, data)`. It does an exclusive create that's
  owner-only from birth (`_create_owner_only`), `_confirm_owner_only` *before* the first byte, then writes and
  closes, with no fsync and no replace (it's a throwaway copy). On failure it removes the partial file and
  re-raises. `FileExistsError` propagates (the caller treats it as a collision).
- **`review/deep.py` (new):** `DEEP_SYSTEM_PROMPT`, `DeepReview`, `to_repo_paths`, the gap text and
  `stamp_mode`. Shared pieces stay in `review/standard.py`/`verdicts.py`: `checkout_target`, `_read_problem`,
  the error tuples, `ClaimAssessor` (gains `request(sent, evidence, system_prompt)`), `verdict_set` and a new
  `all_failed(claims, head_sha, note, provider_id)`, which `provider_failed` is refactored onto.
- **`api/verdicts.py`:** `VerdictsRequest.mode: ReviewMode = "standard"`. The route branches on it.
  `config.Settings` gains the FR9 fields. `errors.py` gains `DeepReviewUnsupportedError` (422,
  `deep_review_unsupported`).

### Working-tree writer (FR2)
`async with working_tree(reader, base_dir) as tree` → `tree.root: Path` and `tree.report` (written count,
bytes, skips by reason, skipped paths).
1. **Root.** `ensure_owner_only_dir(base_dir)` (0700 on POSIX, links refused), then `os.mkdir(base_dir /
   f"deep-{token_hex(8)}", 0o700)`, which is exclusive. On Windows every folder is created with the files'
   protected one-ACE descriptor (`make_owner_only_dir`, audit F2), not the cache folder's ACL.
2. **What's written:** only manifest files with `kind == "text"`. Binary, LFS and undecodable files are never
   written (no PE/DLL can land in the cwd), and they're counted, not listed. Links and submodules are already
   absent from the manifest (ADR 0003). Bytes come from `reader.verified_bytes`: the exact verified blob, so
   the agent's line numbers match the checker's.
3. **Name rules**, `skip_reason(path, platform, seen) -> SkipReason | None`, pure and applied on top of
   `normalize_repo_path` (which already refuses `..`, absolute paths, `\`, any `:` (drive letters, ADS),
   controls, `.git` and over-long segments):
   - *win32:* reserved device names in any segment, matched case-insensitively on the stem before the first
     dot with trailing spaces stripped: `CON PRN AUX NUL CONIN$ CONOUT$ CLOCK$ COM0-9 LPT0-9 COM¹²³ LPT¹²³`.
     Also any of `< > " | ? *`, a segment ending in `.` or space, and an absolute path over 259 UTF-16 units →
     `unsafe_name`/`too_long`. Extensions `.exe .com .bat .cmd` → `program_file`: a spawn by bare name (`git`,
     `rg`) searches the cwd first on Windows.
   - *darwin and win32:* the case-fold collision key is `NFC(prefix).casefold()` for every directory prefix and
     the file. A key already taken by a different spelling → `case_collision`. Manifest order is sorted, so the
     first spelling wins every time.
   - *POSIX:* an absolute path over 4095 bytes → `too_long`.
   - *All OSes:* agent-config files → `agent_config`. That's any segment `.claude`, any file
     `CLAUDE.md`/`CLAUDE.local.md`, and `.mcp.json` (case-insensitive). This is defence in depth on top of
     `--setting-sources ""`/`--restricted`: project settings can hold hooks (code execution), and CLAUDE.md is
     auto-loaded as instructions.
4. **Write:** directories with `os.mkdir(0o700)` one segment at a time (never `parents=True` through an existing
   name), tracked in a set. Files with `create_new_owner_only`: POSIX `O_EXCL|O_NOFOLLOW` at 0600, so **no
   exec bit even for mode 100755**; Windows `CREATE_NEW` + `FILE_FLAG_OPEN_REPARSE_POINT`. No link is ever
   created or followed. `FileExistsError` (an 8.3 alias or a case-insensitive mount) → `collision`, and the
   file is skipped. `PermissionsNotKeptError` or any other `OSError` aborts the whole tree →
   `WorkingTreeError` (fixed message).
5. **Cleanup, always:** the writer runs in a worker thread and checks a `threading.Event` between files. On any
   exit, including `CancelledError` during the write or the agent run, the context manager sets the event,
   **waits for the writer thread to return** (removal never races it), then runs `remove_tree(root)` in a
   thread under `asyncio.shield`. `remove_tree` is `shutil.rmtree` (3.12 doesn't follow links), with 5 retries
   of 100 ms on Windows `PermissionError` (AV or the indexer). A failure logs a warning with the error class
   only. The process runner already kills the CLI's whole tree before the tree is removed.
6. **Stale sweep:** at the start of each deep review, `sweep_stale_trees(base_dir, older_than=2 × timeout, at
   least 1 h)` removes only real directories named `deep-[0-9a-f]{16}` whose mtime is older (a hard-killed
   runner's leftovers).

### Claude Code deep argv (FR3, FR5, AC1, AC2) — asserted exactly in tests
```
[exe, "--print", "--output-format", "json",
 "--tools", "Read,Grep,Glob", "--restricted", "--permission-prompts", "none",
 "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
 "--system-prompt", DEEP_SYSTEM_PROMPT, "--json-schema", schema]  (+ ["--model", m] when set)
```
- cwd = `tree.root`. The prompt goes on stdin, as today. The run must never include: `--add-dir`,
  `--allowedTools`/`--allowed-tools`, `--dangerously-skip-permissions`, `--allow-dangerously-skip-permissions`,
  `--permission-mode`, `--mcp-config`, `--settings`, `--plugin-dir`, `--plugin-url`, `--agents`, `--agent`,
  `--file`, `--chrome`, `--ide`, `--bare`, `--continue`/`--resume`.
- **Env:** `allowlisted_environment(environ, ("CLAUDE_CONFIG_DIR",))`. That drops API keys, `GH_TOKEN`,
  `NODE_OPTIONS`, `RIPGREP_CONFIG_PATH` and `ANTHROPIC_BASE_URL`. Relative or empty `PATH` entries are removed,
  and on win32 `NoDefaultCurrentDirectoryInExePath=1` is added so child lookups skip the cwd. Standard mode's
  env is unchanged (out of scope; noted under Risks).
- **Errors** (same envelope as today, values from Settings): timeout → "Claude Code didn't finish the deep
  review within N seconds…". Stderr containing `unknown option` → `ProviderUnavailableError("This Claude Code
  version can't run a read-only deep review. Run \`claude update\`, then try again.")`: an old CLI that lacks
  `--restricted` fails closed. Signed-out, over-cap and spawn errors work as today.

### Merge rule: the agent can only add evidence (FR6, AC3)
Deep **replaces** the model call, not the evidence. The rule holds by construction:
1. **Inputs ⊇ standard:** the agent's stdin is exactly `wrap_untrusted(sent, render_packet(packet))`, the same
   claims budget and boundaries. Tools only add reach.
2. **Accepted citations ⊇ standard:** the same `CheckoutCitationChecker` with `shown=None`. It relaxes only
   "was this line shown". The diff, CI check, head-commit, range (≤ 300 lines) and quote rules are identical,
   and the bytes come from the verified store, so a tampered working copy can't validate anything.
3. **Same verdict rules:** a supported or contradicted verdict needs a decisive citation that checks out,
   otherwise it becomes insufficient evidence. Drops are counted and noted, and a skipped claim is analysis
   failed. The output schema is unchanged, so the agent can't set `mode` or anything else outside
   `AssessmentOutput`.
4. **Path form only:** `to_repo_paths` turns an absolute path under `tree.root` into a relative one
   (case-insensitive on win32), turns `\` into `/` on win32, and strips a leading `./`. It does this for diff and
   code citation paths *before* checking. That's translation, not repair: the result must still pass
   `normalize_repo_path` and match the manifest exactly. Without it, Windows Glob results (absolute,
   backslashed) would all drop.
5. **Gaps:** working-copy skips add one scope limitation listing counts by reason and up to 20 paths (escaped
   with `visible`), "+N more". `unsafe_name`, `too_long`, `case_collision` and `collision` set `incomplete=True`,
   so a supported verdict gets `INCOMPLETE_NOTE`. Policy skips (`agent_config`, `program_file`) are listed but
   don't mark it incomplete, so a repo with a CLAUDE.md isn't warned on every verdict.
- *Rejected: running standard first, then deep, and merging per claim.* That doubles model calls, needs a
  conflict policy (supported vs contradicted is a product call), and conflicts with FR8 ("Analysis failed"
  on agent failure). Residual: an injected agent can *under*-claim (insufficient evidence). That's the safe
  direction, and it can't over-claim past verified lines.

### Mode label (FR7, AC4)
`ReviewMode = Literal["standard", "deep"]` in `domain/verdicts.py`. `ClaimVerdict.mode: ReviewMode = "standard"`
(default, so standard code and goldens need no per-site change; goldens regain a `"mode": "standard"` line).
`DeepReview` returns through one funnel, `stamp_mode(set, "deep")`, so success, provider failure, checkout
failure, writer failure, not-sent and skipped claims are all labelled deep. API: the field appears in
`VerdictsResponse.verdicts.verdicts[*].mode`. UI: `types.ts` gets `ReviewMode` and `ClaimVerdict.mode`.
`VerdictView` renders a text badge after the status badge, "Standard review" or "Deep review", in
`.verdict-status`. It's text, not colour. An unknown mode from a newer runner renders no label.

### Failure handling (FR8) — the request always returns 200 with a VerdictSet
| Failure | Result (every claim `analysis_failed`, mode deep, one note) |
|---|---|
| Provider timeout, off-schema reply, over cap, CLI error, signed out, old CLI | `provider_failed(...)`, with the error's fixed message |
| Checkout unavailable, too large, GitHub auth | `all_failed`: "Deep review needs the repository's files. {error.message} Run a standard review instead." |
| Checkout changed or refused name while building | `all_failed` with `CHANGED_WHILE_READING` / `UNSAFE_NAME` |
| Working copy couldn't be written (`WorkingTreeError`) | `all_failed`: "Deep review couldn't make a private working copy of the repository on this computer. Run a standard review instead." |
| Blob vanished while checking citations | as standard: `SnapshotCitationChecker` + incomplete |
In every row the tree is removed (`finally`). `DeepReviewUnsupportedError` (422) is the only refusal, and it
comes before GitHub is called.

### Settings (FR9)
`Settings.deep_review_timeout_seconds: float = 900.0` (standard is 300) and
`Settings.deep_review_max_output_bytes: int = 4 MiB` (standard is 2 MiB). `Settings.worktrees_dir` is a property
that returns `cache_dir / "worktrees"`. These are code defaults only, with no `prev serve` flags (YAGNI). Tests
pass small values.

## Stack & Dependencies · Deployment Target · Data Model
Python 3.12 stdlib only (`threading`, `shutil`, `unicodedata`); **no new dependency**. No deployment: a local
runner (ADR 0001). No storage change beyond `ClaimVerdict.mode`; the working copy is transient.

## API Contract
`POST /api/verdicts`: request adds `mode?: "standard" | "deep"` (default `"standard"`, so existing clients are
unchanged). Any other value → 422. The value is never echoed.
- 422 `deep_review_unsupported`, Codex: "Codex can't do a deep review: it can only read a repository through its
  shell, which could run the pull request's code. Choose Claude Code for a deep review, or run a standard
  review."
- 422 `deep_review_unsupported`, other providers: "{name} doesn't offer deep review. Choose Claude Code for a
  deep review, or run a standard review."
- Response shape is unchanged except `mode` on each verdict. Never silently downgraded.

## Security & Privacy
- **No execution:** the shell isn't available (`--tools`), code-running tools are removed (`--restricted`), no
  exec bits, no programs/scripts written on Windows, no binaries anywhere, child lookups skip the cwd, and
  agent-config files (hooks) aren't written. Codex is refused.
- **Confinement:** `--restricted` holds the file tools to the cwd, and `--add-dir` is never passed. The
  copy holds only repository text, never our cache, packets or keys. Tokens and keys are dropped from the env.
- **Untrusted output:** the schema is validated, citations are checked against the verified store, the path
  translation is exact-match only, and explanations are rendered as text by React (as today).
- **Disk:** the tree is owner-only (0600/0700, Windows protected ACE) and removed on every exit path. Leftovers
  from a hard kill are swept. Paths, tree roots, file contents and model output are never logged.
- **Threats addressed** (`threat-model.md`): T1 live check, D2/task 12; T2 an unshown line needs a quote
  (`review/citations.py`); T3 isolated context, T5 explicit deep capability, T9 fixed flag set (implementer
  B, `llm/claude_code.py`, `llm/selection.py`); T4 Windows program and shortcut files skipped, PATHEXT not
  written; T6 cleanup on cancel plus startup sweep; T7 size cap, disk reserve and one deep review at a time
  (429); T8 counts-only logs; T10 prefix-only path translation (`review/deep.py`); T11 case-fold
  collisions skip the subtree; T12 the sweep never follows a link (`checkout/working_tree.py`).

## Observability
Info "Deep review working copy ready" `{files_written, bytes, skipped: {reason: n}}` and "Deep review finished"
`{provider, dropped_citations, duration_ms}`; failures warn with `reason` (error code or class). No path, root,
quote or reply is ever logged. The review id is already on every line (#9).

## Testing Strategy
The CLI is never really called in CI. `StubRunner` records argv, cwd, env and limits.
- **AC1:** `tests/llm/test_claude_code_deep.py` asserts the argv equals the list above exactly. The `--tools`
  value split on `,` == `["Read","Grep","Glob"]`, `cwd == tree.root`, no `--add-dir`. Selection and API tests:
  Codex → 422 with the fixed text, and the snapshot source is never called.
- **AC2:** the forbidden-flag list is absent, and the env keys ⊆ allowlist (canary `ANTHROPIC_API_KEY`,
  `GH_TOKEN` and `NODE_OPTIONS` absent). The writer has no links, no exec bits, skips programs on Windows and
  skips agent configs.
- **AC3:** `tests/review/test_deep.py` with a fake `AgentExplorer` over the `tests/review` builders:
  - a non-shown real line is kept (superset);
  - packet citations are kept;
  - a fabricated path, line, quote or commit is dropped and counted;
  - supported with no valid citation → insufficient;
  - the fake edits a file in the tree and cites the edited text → dropped (the store wins);
  - absolute and backslashed paths are translated.
- **AC4:** mode in the domain and API tests, `VerdictView.test.tsx`, and the e2e.
- **Writer:** the pure rule tables for `win32`/`darwin`/`linux` run on every OS. The real-filesystem tests
  run on the native OS: SDDL `D:P` with one ACE on Windows, 0600/0700 on POSIX (CI). Cleanup is tested
  after an exception, after cancellation mid-write (the writer thread joined before removal) and after
  cancellation mid-agent. The sweep is tested.
- **e2e (task 10)** follows `ollama-adapter.spec.ts`. A fixture serves the real app with a fake snapshot,
  a fake archive source, and a `ClaudeCodeProvider` whose `ProcessRunner` stub stands in for the CLI. The stub
  records argv, cwd and env, lists the tree it was given, and returns a canned envelope. The page's
  `POST /api/verdicts` is forwarded to the real server with `mode:"deep"` added (`route.fetch`).
- **Live check (task 12, opt-in, never in CI or overnight):** see D2.

## Docs
README "Deep review" (how to request it, Claude Code only and why Codex is refused, the two settings, what's
written to disk and when it's removed). Module docstrings. **ADR 0006** "Deep review explores a private working
copy with Claude Code's read-only tools; Codex is refused". It records the FR4 evidence and the argv, and amends
ADR 0001's consequence line (`--tools` + `--restricted`, never `--allowedTools`; Codex not
`--sandbox read-only`). Status Proposed until D1 is answered.

## Risks & Trade-offs
- **Risk:** `--restricted` behaves differently from its help text, or the env allowlist breaks sign-in on some
  OS. → Fails closed on unknown options. Task 12 gives Sandy a one-shot live check (D2).
- **Risk:** Claude Code auto-loads CLAUDE.md from the tree's *parents* (the user's own files, not PR text). This
  is the same as standard mode today. → Accepted. The tree holds no agent configs.
- **Risk:** ripgrep honours `.ignore`/`.rgignore` from the PR, so it could hide files from Grep and Glob. →
  That only removes reach. The packet is still in the prompt. Accepted and documented.
- **Risk:** Read's line numbering may differ from ours on lone `\r`/U+2028 files. → Mismatches drop (safe).
- **Risk:** disk use. A copy can be up to the checkout cap (1 GiB of text, in practice far less) per concurrent
  deep review. → Removed at the end and swept. A size cap is a follow-up if needed.
- **Risk:** a synchronous request of up to 15 min (no background jobs until #25). → Documented.
- **Risk (out of scope):** standard Claude Code still inherits the full env. → Follow-up issue.
- **Trade-off:** text-only copy. It gives up binaries the agent might glance at, in exchange for no executables
  or PDFs/images to parse and a smaller copy.
- **Trade-off:** deep replaces the model call rather than merging two runs. That's half the cost and no
  conflict policy, but an injected agent can under-claim.
- **Trade-off:** API-only opt-in (the spec's "report only gains the label"). The UI can't start a deep review
  yet (D3).

## Decisions for Sandy (L2/L3)
- **D1 (L2), Codex deep review (FR4).** Codex 0.167 can't read files without its shell or MCP (evidence above).
  1. **Refuse Codex for deep review (Recommended, implemented).** This is fail-closed and needs no AC change.
     Revisit if Codex ships non-shell file tools.
  2. Give Codex our own read-only MCP file server over the verified store. This needs AC2 changed ("no MCP")
     and a new component plus its own threat model. It's a feature-sized follow-up.
  3. Allow Codex's shell inside `--sandbox read-only`. **L3:** it breaks "never execute PR code". Not
     recommended.
- **D2 (L2), one live confinement check before merge.** Help text is the only evidence for `--restricted`.
  1. **Sandy runs task 12's opt-in test once on Windows (Recommended).** It sends one synthetic prompt on his
     subscription and asserts an absolute-path canary outside the tree can't be read and that sign-in works
     with the allowlisted env.
  2. Merge on help-text evidence and the fail-closed version check only.
- **D3 (L2), a UI control to start a deep review.** The spec limits UI changes to the label, so deep mode is
  API-only.
  1. **Follow-up issue: a "Deep review" checkbox beside the provider select, Claude Code only (Recommended).**
  2. Add the checkbox in this PR (widens scope past the spec).

## Skills Consulted
`system_design`, `software_architecture`, `security`, `ai_agents` (harness-enforced allowlists), `testing`.
