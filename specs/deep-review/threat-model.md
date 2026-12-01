# Threat model: deep-review (#23)

> **Phase:** Threat model (before code) · **Date:** 2026-12-01 · **By:** security-reviewer (overnight run), saved
> by the Lead because the reviewer's mode writes nothing. Static design review only: `claude --help` was run and no
> prompt was sent.

**Assets:** the user's credentials (`~/.claude/.credentials.json`, ssh keys, GH_TOKEN, API keys), the NTLM hash, the
integrity of verdicts, the copy of the PR on disk, and the logs.
**Untrusted inputs:** PR text, file names, file contents, and every agent output.

## Blocking (High)
- **T1 Confinement rests on help text alone.** Injected text tells Read, Grep (its `path` argument) or Glob to open
  `~/.claude/.credentials.json`, `..\..\x`, an 8.3 alias (`C:\Users\<USER>~1\…`), a device path (`\?\C:\…`,
  `\.\`), or a UNC path (`\attacker\share\x`, which sends the NTLM hash to the attacker).
  *Mitigation:* make the D2 live check a merge gate (remove option 2). Extend task 12 to try each path form
  through all three tools and assert no canary leaks. Keep the fail-closed `unknown option` handling.
- **T2 With `shown=None`, a citation with no quote validates.** `_quote_matches` returns True when the quote is
  shorter than `MIN_QUOTE_CHARS`, so an agent can cite `any/file.py:1-300` with `quote:""` and mark a claim
  supported. *Mitigation:* in deep mode, a code citation whose lines weren't all shown needs a quote of at least
  `MIN_QUOTE_CHARS`, or it's dropped as `quote_required`. Shown lines keep today's rule, so deep evidence is still
  a superset of standard. *Test:* a non-shown real range with an empty quote is dropped; a shown range with an
  empty quote is kept.

## Medium (fix in this PR)
- **T3 Context loaded from outside the copy.** Parent and global CLAUDE.md files (and their `@`-imports),
  auto-memory and installed plugins can reach the agent's context. `--restricted` confines tools, not context.
  *Mitigation:* `--safe-mode` (it disables CLAUDE.md, plugins, hooks and agents). Task 12 confirms sign-in still
  works with it.
- **T4 Programs started from the copy on Windows.** `program_file` covers only `.exe .com .bat .cmd`. Lookups
  follow PATHEXT (`.vbs .js .wsf .msc` …), and libuv may not honour `NoDefaultCurrentDirectoryInExePath`.
  Separately, `.library-ms`, `.searchConnector-ms`, `.url` and `.scf` can leak the NTLM hash, and `desktop.ini`
  should be skipped. *Mitigation:* the skip set is the default PATHEXT, plus the child's PATHEXT, plus those
  types, matched on the final extension case-insensitively. *Test:* `git.VBS` and `rg.Js`.
- **T5 Deep-capable check is structural.** `runtime_checkable` checks only that attributes exist.
  *Mitigation:* `DEEP_PROVIDER_IDS = {"claude_code"}` alongside `isinstance`. *Tests:* a Codex stub with
  `explore_structured` and a `MagicMock` provider are refused, and the Codex runner is never called.
- **T6 Processes left running after the agent ends.** A grandchild left behind keeps the tree as its working
  folder, so `rmtree` fails on Windows and the PR files stay. A hard-killed runner leaves the agent running.
  *Mitigation:* kill the whole process tree after every deep run (`killpg` on POSIX, a Windows Job Object with
  `KILL_ON_JOB_CLOSE` via ctypes), and sweep at app startup. *Tests:* a leftover child is dead and the tree is
  gone; the startup sweep runs.
- **T7 Resource exhaustion.** Concurrent deep reviews are unbounded (1 GiB copy and a 15-minute agent each).
  *Mitigation:* `deep_review_max_concurrent=1` (429 or queue); `deep_review_max_tree_bytes` (256 MiB), with files
  over it skipped as `size_cap` (marks the review incomplete); a `shutil.disk_usage` check before writing.
- **T8 Logs can carry file names and paths.** `OSError` text includes the PR-controlled name and the tree root.
  *Mitigation:* `raise WorkingTreeError(fixed) from None`, log the class only, and never pass `exc_info`.
  *Test:* caplog with a canary file name, which must be absent from every `msg`, `args` and `exc_text`.
- **T9 Gaps in the forbidden-flag list.** It misses `--bg`/`--background` (detaches past the timeout and
  cleanup) and `-d`/`--debug`/`--debug-file` (writes PR content to disk). It also misses `--verbose`,
  `-w`/`--worktree`, `--tmux`, `--cloud`, `--environment`, `--remote-control`, `--teleport`, `--from-pr`,
  `--desktop`, `--session-id`, `--fork-session`, `--brief`, `--input-format`, `--permission-prompt-tool`,
  `--permission-prompts host`, `--append-system-prompt`, `--fallback-model`, `--betas`, `--include-hook-events`,
  `--forward-subagent-text`, and a positional prompt. A `--model` value starting with `-` could be read as a
  flag.
  *Mitigation:*
  - The exact-argv equality is the gate, and every `-` token must be in `ALLOWED_FLAGS`.
  - The model must match `^[A-Za-z0-9][A-Za-z0-9._:\[\]-]*$`.
  - The runner's env must be a dict, never `None` (which would let the child inherit everything).
- **T10 `to_repo_paths` rules.** Strip the prefix with string handling only: the root followed by a separator,
  with no `resolve`, `normpath` or `realpath`. Ignore case only for the root prefix. *Tests:* each of these is
  dropped:
  - the sibling `<root>-evil\x`;
  - `<root>\SRC\A.PY` when the file is `src/a.py`;
  - `<root>\..\x`;
  - the 8.3 form of the root.

## Low
- **T11 Case folding differs from NTFS.** `casefold` treats `ı` and `i` as different names; NTFS doesn't.
  `CREATE_NEW` catches file clashes. For folders, `FileExistsError` on an untracked name skips that whole subtree
  as `collision`, and the existing folder is never reused.
- **T12 Stale sweep.** A second runner process can delete a tree another review is using, which only loses
  evidence (the safe direction). The sweep uses `lstat` and `entry.is_junction()` and never follows junctions.
- **T13 Ignore files.** ripgrep honours `.ignore` and `.rgignore`, so they can only hide files. Accepted.
  `RIPGREP_CONFIG_PATH` is already dropped.
- **T14 A program disguised as text.** Not possible: a PE header contains NUL bytes, so the copy treats it as
  binary and never writes it.

## Codex fails closed
It does once T5 is in place. The refusal comes before any GitHub call, and nothing in the deep branch spawns Codex.

## Residual risks to accept
- R1 A real, quoted line can still be irrelevant, and attacker-written diff lines cut by the packet budget can now
  be cited. Follow-up: label citations as "found by agent".
- R2 Admin-managed settings still apply under `--restricted`. They're the user's own policy.
- R3 PR content goes to Anthropic, as in standard review.
- R4 Without a Job Object, a hard-killed runner's agent survives until it hits a broken pipe.
- R5 An injected agent can under-claim. That's the safe direction.
- R6 If D2 isn't run, confinement rests on help text only. Not recommended (see T1).
