# Security audit: Owner-only API key store (#21)

> security-reviewer · 2026-12-01 · Mode: audit (pre-ship) · Base: origin/feature/20-ollama-adapter plus untracked files
> Scope: fs/{owner_only,windows_acl}.py, keys/store.py, api/{guards,keys,app,errors}.py, errors.py, cli.py, tests, README, ADR 0005. web/e2e excluded.
> **Verdict: FINDINGS, not blocking.** 5 Low. Every claimed fix (T1, T3–T10, T12–T14) is verified in code, each with a pinning test.
> (The reviewer's mode writes nothing, so the Lead saved this file from its report.)

## Evidence
- `uv run pytest tests/fs tests/keys tests/test_api_guards.py tests/test_keys_api.py tests/test_cli.py tests/observability -q`
  → 506 passed, 14 skipped. The skipped tests are POSIX-only on this Windows host; CI's ubuntu and macOS jobs run them.
- Scratch probes (outside the repo) reproduced F1, F3 and F4.
- Secret hygiene:
  - Test keys come from `tests/keys/builders.py` and are built at runtime.
  - The diff has no `sk-`, `AIza`, `gh*_` or `github_pat_` literal, no real user path and no email.
  - The SIDs in the tests are synthetic.

## Findings
| # | Sev | Status | Location | Issue | Fix + test |
|---|---|---|---|---|---|
| F1 | Low | Verified | api/errors.py:38-41 | The 422 message echoes extra field names, so `{"<key>": 1}` returns the key (FR4). | Replace `extra_forbidden` loc names with "unexpected field". Test: `{canary: 1}` gives 422 with no canary in the body. |
| F2 | Low | Verified | README.md:98-99 | The curl example puts the key in argv (visible in `ps` to other accounts, and in shell history). | Use a stdin form (`read -rs`, `printf`, `--data-binary @-`) plus a PowerShell equivalent. |
| F3 | Low | Verified | fs/owner_only.py:162; api/app.py:74-80 | `remove_stale_temp` can raise `PermissionError` (3.12 `is_symlink`). `load()` passes it on, and the lifespan dies. | Wrap in `try/except OSError: return 0`. Test with a patched `is_link` that raises. |
| F4 | Low | Verified | api/keys.py:46-53 | An unhandled 500 under /api/keys is sent by ServerErrorMiddleware without no-store or security headers. The body is generic. | Document it, or set the headers in the `unexpected_error` handler. Test with a raising route. |
| F5 | Low | Suspected | fs/owner_only.py:260-263 | With umask 002, `data_dir` (made as a parent by the packet store) is 0775. GET then returns `dir_wider` 409 before any key exists. | Only refuse `dir_wider` when the file exists, or tighten an own-uid dir on load. POSIX test with umask 002. |

## Areas reviewed with no issue found
- **Windows ACL (ctypes):**
  - The SDDL is correct.
  - Every descriptor is `LocalFree`d in a `finally`, SID strings are freed and the token is closed.
  - The error code is captured before `LocalFree` runs, and `INVALID_HANDLE_VALUE` is handled.
  - If `open_osfhandle` fails, the handle is closed.
  - `bInheritHandle` is FALSE.
  - Unknown ACE types and NULL DACLs fail closed.
- **POSIX flags:** writes use O_EXCL|O_NOFOLLOW|O_CLOEXEC 0o600 plus fchmod. Reads use O_NOFOLLOW|O_CLOEXEC. The folder is tightened through an O_DIRECTORY|O_NOFOLLOW fd with an owner check.
- **Atomic replace:**
  - The temp file is in the same folder, and it's fsynced and closed before `os.replace`.
  - The temp file is removed on every failure, and Windows retries are bounded.
  - A refused or damaged file is never overwritten.
- **TOCTOU in the read:** lstat → open without following links → fstat dev/ino, S_ISREG and nlink==1 → permissions judged on the same fd.
- **Guard:**
  - Peer parsing is fail-closed.
  - The header value is exact.
  - The Origin set is frozen from Settings; `null` and an empty Origin are refused.
  - There's no CORS middleware.
- **Redaction order:** keys are validated, then registered, then written. File keys are registered on every read, and startup `load()` registers stored keys.
- **409/500/422 bodies:** fixed messages, never file contents or a key (except F1). Logs never contain the path.
- **Lifespan:** `load()` catches `ReviewerError`, so the runner keeps starting (except F3).
- **no-store middleware:** it covers 200/400/403/409/422 and ReviewerError 500s.

## Residual notes (no action this feature)
- The loopback check means "this host", not "this user". Local forwarders extend trust (R1; the follow-up is a session token).
- On Windows the data folder's ACL isn't checked, so a custom folder under C:\ allows a delete or replace (denial of service only).
- UX:
  - An antivirus sharing violation reads as "unreadable".
  - `PermissionsNotKeptError` maps to UNWRITABLE, which is misleading on FAT/exFAT volumes.

## Threat re-verification
- **VERIFIED-FIXED:** T1, T3–T10, T12–T14.
- **DOCUMENTED in ADR 0005:** T2 (#31; it fails closed today, because vite rewrites Host and not Origin), T11 (#22), R1–R4 and macOS ACLs.
- **DOCUMENTED, PARTIAL:** T15 (F2).
