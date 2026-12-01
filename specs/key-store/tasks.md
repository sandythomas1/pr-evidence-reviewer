# Tasks: Owner-only API key store (#21)

> **Phase:** Tasks · **Status:** draft · **Date:** 2026-12-01 · Architect (overnight run)
> Test-first: each task writes its failing tests, then the code. Gate per task: `uv run pytest <touched tests> -q`,
> `uv run ruff check . && uv run black --check . && uv run mypy`. Agents read the cited `plan.md` sections plus Summary.
> Test keys are built at runtime from pieces (never a secret-shaped literal). Every test that touches disk uses `tmp_path`.
> The dev box is Windows, so POSIX-only tests run in the ubuntu and macOS CI jobs. Say so rather than claiming them locally.

- [x] 1. Pure rules and errors.
  - Add `KeyStoreUnsafeError`, `KeyStoreCorruptError`, `KeyStoreUnwritableError`, `InvalidApiKeyError` and
    `CrossSiteRequestError` to `errors.py`, with the codes and statuses from the plan.
  - Create `src/pr_evidence_reviewer/fs/__init__.py` and `fs/owner_only.py` with `NOFOLLOW`, `is_link`,
    `UnsafeFileError(reason)`, `posix_file_is_owner_only` and `posix_dir_is_private`.
  - Create `fs/windows_acl.py` with `SecurityFacts` and `windows_is_owner_only`, both outside the win32
    guard.
  - Tests in `tests/fs/test_owner_only_rules.py` run on every OS:
    - Windows: user-only passes. Another allow SID, Everyone, a NULL DACL, a foreign owner and an unknown
      ACE type fail. A deny ACE passes.
    - POSIX: a mode and uid table, including 0600, 0640, 0604, 0400, a foreign uid, and a 0770 or 0702
      folder.

  @implementer · FR2, FR3 · AC1 · plan: Architecture, Owner-only read (FR3)
- [x] 2. Windows ACL through ctypes.
  - Under `if sys.platform == "win32":` in `fs/windows_acl.py`, add `current_user_sid`,
    `create_owner_only(path) -> fd` (`CreateFileW` with `CREATE_NEW`, share 0, and the SDDL descriptor),
    `security_facts(fd)` and `sddl_of(path)`.
  - Every call gets explicit `argtypes`/`restype` and `use_last_error`, and `LocalFree` runs in `finally`.
  - Tests in `tests/fs/test_windows_acl.py`, skipped unless on win32 with reason "Windows ACLs":
    - `sddl_of` of the zero-byte file `create_owner_only` returns is exactly `O:{sid}D:P(A;;FA;;;{sid})`.
    - `CREATE_NEW` on an existing name raises.
    - `security_facts` of that fd passes `windows_is_owner_only`.
    - `icacls <path>` shows one ACE with no `(I)` (skip if icacls is missing).

  (dep: 1) @implementer · FR2 · AC1 · plan: Atomic owner-only write (FR2), Why ctypes, not icacls
- [x] 3. Atomic write and checked read.
  - In `fs/owner_only.py`, add `ensure_owner_only_dir`, `write_owner_only` (the 4 steps, Windows replace
    retry, POSIX folder fsync), `read_owner_only(path, max_bytes)` (the 5 steps) and `remove_stale_temp`.
  - **`tests/fs/test_owner_only.py`** (all OSes):
    - A missing file reads as None. Round trip. A replace leaves exactly one file and no temp file.
    - `os.replace` raising leaves the old bytes and no temp file.
    - A junction or symlink parent is refused on read and write.
    - A file symlink is refused on read, and its target is untouched by a write. Skip if the symlink can't
      be created.
    - Over the cap. The sweep removes old temp files and leaves fresh ones and links alone.
    - A monkeypatched swap between lstat and open → `not_regular`.
  - **`tests/fs/test_owner_only_posix.py`** (skip on win32, reason "POSIX permission bits"):
    - Under `umask(0)`, the file is 0600 and the folder 0700.
    - A spy on `os.replace` sees the temp file at 0600.
    - Files at 0644 and 0640 → `wider`. A 0770 folder → `dir_wider`.
  - **Extend `test_windows_acl.py`:**
    - A spy shows `write_owner_only` creates its temp file through `create_owner_only`.
    - The SDDL is exact after a write and after a replace.
    - `icacls /grant *S-1-1-0:(R)` → `wider`. `icacls /inheritance:e` → `wider`.

  (dep: 2) @implementer · FR2, FR3 · AC1, AC4 · plan: Atomic owner-only write (FR2), Owner-only read (FR3)
- [x] 4. Key validation and `KeyStore`.
  - In new `src/pr_evidence_reviewer/keys/__init__.py` and `keys/store.py`, add `KeyProvider`,
    `validate_api_key`, the manual codec, `KeyStatus`, `ApiKeySource`, `KeyStore(data_dir, register=register_secret)`
    with `load`, `statuses`, `get`, `set` and `remove` under one lock, and every message constant.
  - Raise everything `from None`. On `set`, register before writing.
  - **`tests/keys/test_key_validation.py`:**
    - Lengths 11, 12, 512 and 513.
    - Space, tab, inner newline, non-ASCII, `"`, `'`, `\`, DEL and NUL are refused.
    - Surrounding whitespace is stripped.
    - A canary in invalid input never appears in `str(error)`.
  - **`tests/keys/test_key_store.py`:**
    - Set, replace and remove. Removing when unset writes no file.
    - `statuses` shows `last_four` in provider order.
    - Corrupt variants: bad JSON, 10k-deep nesting, a non-object, an extra field, a bool version, an
      unknown provider, an invalid key, and over 64 KiB. Plus version 2 → `NEWER`. In every one, the
      file's canary is absent from the message, and `__cause__`/`__context__` are None.
    - Each `UnsafeFileError.reason` maps to its message.
    - Registration: load, get and set all register, and set registers before the write (call-order spy).
    - Real redaction: a later log line of the key renders `[REDACTED:secret]`.
    - 20 threads behind a barrier → all keys present, and the file always parses.
    - `repr`s hold no key.

  (dep: 3) @implementer · FR1, FR3, FR6, FR7, FR8 · AC2, AC3, AC4 · plan: Data Model, Concurrency, Security & Privacy
- [x] 5. Write guard. Add `require_local_write` and the `CROSS_SITE` message in new
  `src/pr_evidence_reviewer/api/guards.py`. Tests in `tests/test_api_guards.py` use a tiny app with
  TrustedHost and the guard on PUT and DELETE:
  - 403 for: a missing header, the wrong value, Origin `https://evil.example`, `http://localhost:5173`,
    `null`, and a non-loopback peer (`TestClient(client=("192.168.1.5", 5000))`).
  - It passes with a matching Origin for `127.0.0.1:8765`, `localhost:8765` and `[::1]:8765`, and with no
    Origin.
  - A cross-site request with an invalid body gets 403, not 422.
  - OPTIONS has no `Access-Control-Allow-Origin`.

  [P] with 2–4 · (dep: 1) @implementer · FR5 · plan: API Contract
- [x] 6. Keys API and wiring.
  - New `src/pr_evidence_reviewer/api/keys.py`: `KeysResponse` and `SetKeyRequest` (`extra="forbid"`,
    `hide_input_in_errors`). `GET` sends `Cache-Control: no-store`. `PUT` returns 200 `KeyStatus`.
    `DELETE` returns 204. Both write routes depend on `require_local_write`.
  - `api/app.py`: build `app.state.keys` before the providers, call `load()` in lifespan with the warning
    on `ReviewerError`, and include the router.
  - **`tests/test_keys_api.py`** (all with `Settings(data_dir=tmp_path)`):
    - GET shape, order and `no-store`.
    - PUT then GET shows `last_four`. A replace changes it. DELETE returns 204 twice, then the key is unset.
    - An unknown provider gets 422.
    - Invalid key, extra field, non-string and missing body give 422 without the canary.
    - A cross-site PUT or DELETE leaves the file byte-identical.
    - A widened file → 409 with `UNSAFE_POSIX` or `UNSAFE_WINDOWS`, each skipped on the other platform. A
      corrupt file → 409 `CORRUPT`.
    - Startup registration with `with local_client(app)`.
    - A leak sweep: every body and header and caplog hold no key beyond its last four.

  (dep: 4, 5) @implementer · FR4, FR5, FR6, FR7 · AC2, AC3, AC4 · plan: API Contract, Architecture
- [~] 7. Shared-helper refactor, with no behaviour change. **Deferred by the Lead (L1):** out of #21's scope; it would touch checkout/evidence code with no AC behind it. Follow-up.
  - `evidence/store.py` uses `fs.owner_only.is_link`, `NOFOLLOW` and `ensure_owner_only_dir`.
  - `checkout/cache.py` uses `is_link` and `NOFOLLOW`.
  - `checkout/archive.py`, `checkout/reader.py` and `github/archive.py` use `NOFOLLOW`.
  - Delete the local copies. Done when the full existing suite passes unchanged and
    `grep -rn "getattr(os, \"O_NOFOLLOW\"" src` finds only `fs/owner_only.py`.

  [P] with 4–6 · (dep: 3) @implementer · plan: Architecture (Reuse)
- [x] 8. Docs.
  - Module docstrings for `fs/owner_only.py`, `fs/windows_acl.py` and `keys/store.py`.
  - A README section "API keys": the file location and permissions, the three routes with a curl example
    that includes `-H 'X-Requested-With: prev'`, and the fix-it messages.
  - `docs/decisions/0005-api-keys-in-an-owner-only-file.md` (≤ 40 lines, the format of 0002), with the
    content listed in plan Docs.

  (dep: 6) @implementer · plan: Docs
- [ ] 9. e2e and PR demo. Never touch the real data dir, and never show a real path.
  - **`web/e2e/fixtures/key_store_demo.py`** has four subcommands:
    - `serve <data_dir> <port>` runs `cli.main(["serve", "--port", port],
      base_settings=Settings(data_dir=...))`. That's the real CLI, logging and lifespan.
    - `perms <data_dir>`:
      - POSIX: the file and folder modes.
      - Windows: the SDDL with the SID replaced by `<you>`, plus `protected` and `ace_count`.
      - Always the `read_owner_only` verdict, with the path shown as `<data dir>/ai_keys.json`.
    - `widen <data_dir>`: chmod 0644, or icacls grant `*S-1-1-0:(R)`.
    - `redaction <data_dir>`: load the store like startup in a fresh process with `configure_logging`, log
      each key once, and report whether stderr held one.
  - **`web/e2e/key-store.spec.ts`** creates the data dir with `fs.mkdtemp` and removes it in `afterAll`.
    It spawns `serve`, polls `/api/health`, and builds keys like `["demo", provider, randomBytes(12).hex]`.
    It sends `X-Requested-With: prev` and uses execFile argument arrays only. One test per AC:
    - **AC1:** PUT an anthropic key, then `perms`, which shows 0600/0700 or `D:P` with one ACE for
      `<you>`. Then `widen` and GET → 409 with the fix-it message, with the path replaced by `<data dir>`.
    - **AC2:** PUT openai and gemini, then GET shows only `last_four`. For each key, `key.slice(0, -4)` is
      absent from the raw body. A key with a space gets a 422 that doesn't echo it.
    - **AC3:**
      - Replace openai: `last_four` changes.
      - DELETE gemini returns 204, and DELETE again returns 204.
      - A PUT with `Origin: https://evil.example` gets 403 and the key is unchanged.
      - `redaction` shows `[REDACTED:secret]`.
      - The server's stderr over the whole run holds no key.
    - **AC4:** `uv run pytest tests/fs tests/keys tests/test_api_guards.py tests/test_keys_api.py -q -rs`.
      The summary line is shown, with the platform skip reasons.
  - Show transcripts with `showTranscript` and keep the whole run ≤ 30 s. Record and encode per
    `~/.claude/skills/pr-demo/SKILL.md`, then check the frames for paths and usernames.

  (dep: 8) @qa · AC1–AC4
- [ ] 10. Full gate and `specs/key-store/verification.md`, in the format of `specs/ollama-adapter/verification.md`.
  - The gate table: pytest, ruff, black, mypy, web lint/typecheck/test/build, and Playwright including the
    new spec.
  - An AC table mapping AC1–AC4 to exact tests and commands, with the results.
  - The count of platform skips, with reasons. Mark the POSIX permission tests "pending the ubuntu/macOS CI
    jobs on the PR" until the Lead records that run.

  (dep: 9) @qa · AC1–AC4
