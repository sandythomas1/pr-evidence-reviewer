# Security audit: deep review (#23)

Mode: AUDIT (before ship) by the security-reviewer, read-only. The Lead saved this file.
Tests run by the auditor: 1256 passed and 20 skipped (POSIX permission tests) across the touched suites. After the PATHEXT change, tests/llm plus the working-tree rules gave 661 passed.

## Threat verdicts
| ID | Verdict | Evidence |
|---|---|---|
| T1 | PARTIAL → see F1 | The code fails closed (`--restricted`, no `--add-dir` or `--allowedTools`, an unknown option gives a fixed error); the live confinement test is not yet written |
| T2 | VERIFIED-FIXED | citations.py:201-205: a line the agent wasn't shown needs a quote of at least 8 normalised characters, or the citation is dropped as `quote_required` |
| T3 | VERIFIED-FIXED | `--safe-mode` is in the exact argv; whether sign-in still works is left to the live check |
| T4 | VERIFIED-FIXED | PATHEXT is pinned to `WIN32_DEFAULT_PATHEXT` and `NoDefaultCurrentDirectoryInExePath=1` is set after the allowlist; the writer skips the same set |
| T5 | VERIFIED-FIXED | The provider must be in `DEEP_PROVIDER_IDS` and pass the protocol check; Codex and MagicMock stubs are refused, and the Codex runner is never called |
| T6 | VERIFIED-FIXED | The Job Object struct layout is correct and handles are closed on every path; POSIX uses `killpg`; a startup sweep plus a per-review sweep |
| T7 | VERIFIED-FIXED | A second deep review gets a 429 (no await between the check and the acquire), and the slot is released on every path; size and disk caps |
| T8 | VERIFIED-FIXED | Fixed messages raised outside `except` blocks; logs hold classes and counts only (F3 is one missed path) |
| T9 | VERIFIED-FIXED | The argv is checked token for token, the model name is validated with `fullmatch`, and the env is always a dict |
| T10 | VERIFIED-FIXED | Paths are translated by prefix, using string handling only |
| T11 | VERIFIED-FIXED | Exclusive creates; a taken folder name skips its whole subtree |
| T12 | VERIFIED-FIXED | The sweep only touches names matching the pattern, and checks for links and junctions without following them |

## Findings
- **F1 High: tests/live/ is absent and task 12 is not done.** The opt-in live confinement test has to cover every path form (absolute, `..`, `~`, an 8.3 alias, `\\?\` and `\\.\` device paths, UNC to localhost) through Read, Grep's `path` and Glob, and D2 has to be stated as a merge gate. *Assigned to QA (task 12, extended per T1).*
- **F2 Low: working_tree.py:291, 391.** On Windows the working-copy folders inherit the cache folder's ACL; only the files get the owner-only descriptor, while ADR 0006 claims the folders do too.
- **F3 Low: working_tree.py:316.** An OSError from `shutil.disk_usage` isn't wrapped, so it is logged with a traceback that contains the root path, and the request returns a 500.
- **F4 Low: working_tree.py:418-421.** After a hard kill, the startup sweep keeps a stale copy for up to an hour.
- **F5 Low: claude_code.py:69.** `ALLOWED_DEEP_FLAGS` is only enforced in tests, while the ADR says the adapter checks it.
- **F6 Low (suspected): working_tree.py:98.** The NTLM-leak skip list leaves out the Explorer theme files `.theme`, `.themepack` and `.deskthemepack`.

Also checked, with no problems found: the writer, the concurrency slot, the test seams (constructor-only), standard mode unchanged (the golden files only gain `"mode"`), and pydantic errors detached from the reply.

BLOCKING: yes (F1, until task 12 is written and D2 is recorded as a merge gate)
