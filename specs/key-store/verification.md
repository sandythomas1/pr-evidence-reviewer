# Verification: Owner-only API key store (#21)

> **Phase:** Verify · **Date:** 2026-12-01 · **By:** qa-tester (overnight run) · Worktree
> `internal-pr-tool-overnight-21-key-store` (branch `feature/21-key-store`, stacked on `feature/20-ollama-adapter`
> at `cb168ca`), uncommitted working tree. Platform: Windows 11 (local dev box). The implementer's
> five Low fixes (F1–F5) were in progress during this run; the gate below was taken on the tree as it
> stood then.
>
> **Lead re-run on the final tree (03:08, after F1–F5):** `uv run pytest -q` 1786 passed, 20 skipped;
> ruff, black and mypy (64 files) clean; web lint, format:check and typecheck pass; `npx playwright test
> e2e/key-store.spec.ts` 4/4. The demo's AC4 scene shows the key-store suite before F1–F5 added tests (204/13).

## Gate

| Check | Command (cwd) | Result |
|---|---|---|
| Python tests | `uv run pytest -q -rs` (root) | PASS: 1786 passed, 20 skipped (see Platform skips), 1 warning (Starlette httpx deprecation, third-party) |
| Key-store tests | `uv run pytest tests/fs tests/keys tests/test_api_guards.py tests/test_keys_api.py -q -rs` | PASS: 204 passed, 13 skipped (all "POSIX permission bits"); taken before F1–F5 added tests |
| QA gap tests | `uv run pytest tests/test_keys_refused_file.py -q` | PASS: 3 passed |
| Lint | `uv run ruff check . -q` | PASS: no findings |
| Format | `uv run black --check -q .` | PASS |
| Types | `uv run mypy` | PASS: no issues in 64 source files |
| Web lint | `npm run -s lint` (web/) | PASS |
| Web format | `npm run -s format:check` | PASS |
| Web types | `npm run -s typecheck` (app + e2e) | PASS |
| Web unit | `npm test` | PASS: 7 files, 88 tests |
| Web build | `npm run -s build` | PASS |
| e2e (all specs) | `npx playwright test` (web/) | PASS: 16/16 (4 key-store, 4 ollama-adapter, 3 assess-claims, 5 structured-logging) |
| Demo recording | `PR_DEMO=1 npx playwright test e2e/key-store.spec.ts --config playwright.demo.config.ts --workers=1` | PASS: 4/4, encoded with `to_gif.py --from-report` |

Coverage: not configured in this project (n/a).

**Isolation.** The e2e makes its data dir with `fs.mkdtemp(<tmp>/prev-key-store-…)` and removes it in
`afterAll`. No `prev-key-store-*` folder was left after any run. `key_store_demo.py serve` runs the real
`cli.main(["serve", "--port", …], base_settings=Settings(data_dir=<tmp>, cache_dir=<tmp>/cache))`, so the
runner never touches the real per-user folders. Keys are `["demo", provider, randomBytes(12).hex].join("-")`,
built at runtime. No vendor is called: the keys are only stored, never used. Every subprocess runs through
`execFile`/`spawn` with an argument array, and the fixture's `icacls` call uses an absolute path and a list.

## Acceptance criteria

| AC | Proven by | Command | Result | Evidence |
|---|---|---|---|---|
| AC1 Stored in `ai_keys.json` in the runner data dir with owner-only permissions (POSIX 0600; Windows ACL limited to the current user) | e2e `AC1 · keys are stored in ai_keys.json in the data dir, readable only by you`; `tests/fs/test_windows_acl.py` (exact SDDL at creation and after a write and a replace, temp file through `create_owner_only`, icacls cross-check, Everyone grant and re-enabled inheritance → `wider`, `CREATE_NEW`, handle not inheritable); `tests/fs/test_owner_only.py`; `tests/fs/test_owner_only_rules.py`; `tests/fs/test_owner_only_posix.py` (POSIX, **pending the ubuntu/macOS CI jobs on the PR**); `tests/test_keys_api.py::test_create_app_builds_the_key_store_on_the_data_dir`, `::test_a_widened_file_is_409_with_the_fix_it_message`; QA `tests/test_keys_refused_file.py` | `npx playwright test e2e/key-store.spec.ts`; `uv run pytest tests/fs tests/test_keys_api.py tests/test_keys_refused_file.py -q -rs` | PASS (Windows); POSIX pending CI | After `PUT /api/keys/anthropic`, `<data dir>` holds `ai_keys.json` and no temp file. `perms` → `sddl: O:<you>D:P(A;;FA;;;<you>)`, `protected: true`, `ace_count: 1`, `read_owner_only: owner-only`. After `icacls … /grant *S-1-1-0:(R)` → `read_owner_only: wider`, and `GET /api/keys` → 409 `key_store_unsafe` "The key file <data dir>/ai_keys.json can be opened by other accounts on this computer…" (with `no-store`). Following the fix-it (delete, set again) recreates the file with the same exact SDDL. A PUT or DELETE against the widened file is 409 and leaves it byte-identical; a widened file at startup logs `API keys not loaded` (`key_store_unsafe`, reason `wider`, no path) and the runner still starts |
| AC2 The API never returns a key, only its last four characters | e2e `AC2 · the API never returns a key, only its last four characters`; `tests/test_keys_api.py` (`test_a_set_key_shows_only_its_last_four`, `test_a_refused_body_is_422_and_never_echoed_or_logged`, `test_the_openapi_schema_has_no_example_key`, `test_no_response_or_log_line_holds_more_than_a_keys_last_four`); `tests/keys/test_key_validation.py` | same | PASS | `PUT` openai and gemini → 200 `{provider, is_set: true, last_four}`. Raw `GET /api/keys` body (with `Cache-Control: no-store`) lists anthropic, openai and gemini in that order, and no key minus its last four appears in it or in any PUT body. A key with a space → 422 `invalid_api_key` whose body contains neither half of the input, and the stored key is unchanged |
| AC3 Set, replace and remove work, and keys are registered with the log redactor (#9) | e2e `AC3 · set, replace and remove work, and keys are registered with the log redactor`; `tests/keys/test_key_store.py` (set/replace/remove, set registers before the write, real redaction, 20-thread race); `tests/test_keys_api.py` (`test_a_replaced_key_changes_its_last_four`, `test_delete_is_idempotent_and_unsets_the_key`, `test_a_cross_site_write_leaves_the_file_byte_identical`, `test_startup_registers_stored_keys_with_the_log_redactor`); `tests/test_api_guards.py` | same | PASS | Replacing openai (sent with `Origin:` the runner's own page) → 200 and `last_four` changes. `DELETE /api/keys/gemini` → 204, then 204 again, and gemini shows unset. `PUT` with `Origin: https://evil.example` → 403 `cross_site_refused`, and without `X-Requested-With: prev` → 403; openai's last four are unchanged. In a fresh process, `KeyStore.load()` (as at startup) registers the keys: a second store that registers nothing reads them, and logging each one renders `Calling <provider> with key [REDACTED:secret]`, `stderr_held_a_key: false`. Across the whole run, `prev serve`'s stderr (28 lines) holds none of the 7 keys made (valid, refused or cross-site) and no data-dir path |
| AC4 Tests cover permissions, hints and removal | e2e `AC4 · tests cover permissions, hints and removal` | `uv run pytest tests/fs tests/keys tests/test_api_guards.py tests/test_keys_api.py -q -rs` | PASS | "204 passed, 13 skipped": every skip is "POSIX permission bits" (`tests/fs/test_owner_only_posix.py`), and the Windows ACL tests ran. The e2e fails if any skip reason falls outside {other platform, symlink privilege, root} or if any test fails |

## Platform skips

Full suite on Windows: **20 skipped**.

| Count | Reason | Where | Status |
|---|---|---|---|
| 16 | POSIX permission bits | `tests/fs/test_owner_only_posix.py` (exact 0600/0700 under `umask(0)`, temp file 0600 before replace, `wider`, `dir_wider`, `other_owner`, `O_NOFOLLOW`, plus 3 cases at line 123 added during the fix loop) | **pending the ubuntu/macOS CI jobs on the PR** |
| 3 | POSIX permission bits | `tests/checkout/test_archive.py:252`, `tests/checkout/test_cache_safety.py:246`, `tests/evidence/test_store_safety.py:50` (existing, not #21) | run in the ubuntu/macOS CI jobs |
| 1 | directory symlinks need admin on Windows | `tests/test_cli.py:169` (existing, not #21) | runs in the ubuntu/macOS CI jobs |

On ubuntu and macOS the `Windows ACLs` module (`tests/fs/test_windows_acl.py`) and the Windows 409 case
skip instead. The pure judges in `tests/fs/test_owner_only_rules.py` run on every OS.

## Coverage gaps closed by QA

`tests/test_keys_refused_file.py` (3 tests, all pass):
- A `PUT` or a `DELETE` against a widened key file → 409 `key_store_unsafe`, with no key in the body, and the
  file is byte-identical afterwards. The store refuses to rewrite or remove a file others could have
  replaced.
- A widened file at startup: the runner still starts, logs `API keys not loaded` with `error:
  key_store_unsafe` and `Key file refused` with `reason: wider`, and no log line holds the data-dir path.

## Findings

| ID | Severity | Status | Finding |
|---|---|---|---|
| Q1 | Low (test hygiene) | Open (follow-up) | `web/e2e/structured-logging.spec.ts` (AC5) and `web/e2e/ollama-adapter.spec.ts` (AC1 refusal and AC3) spawn `uv run prev serve` with the default `Settings`. Since #21, the lifespan calls `KeyStore(settings.data_dir).load()`, so those runs read the real per-user `ai_keys.json` (read-only) and sweep stale `.ai_keys.json.*.tmp` files there. Nothing is written or logged, but it breaks "no e2e touches the real data dir". Fix: start those servers through a fixture with `base_settings=Settings(data_dir=<mkdtemp>)`, or add a `--data-dir` flag. QA didn't change them: they're outside #21's spec files |

## Demo

`specs/key-store/demo/key-store.gif` (4.66 MB, 1280 px, 10 fps, 24.2 s) and `key-store.webm` (24.16 s). Both
are gitignored; the Lead publishes them to `pr-media`.

1. **0–9 s · AC1:** PUT anthropic → `last_four`; `perms` → `O:<you>D:P(A;;FA;;;<you>)`, one ACE; icacls widen →
   `wider` and 409 with the fix-it message at `<data dir>/ai_keys.json`; delete and set again → owner-only.
2. **9–15 s · AC2:** PUT openai and gemini; raw GET body with only `last_four` and `no-store`; a key with a
   space → 422 that doesn't echo it.
3. **15–22 s · AC3:** replace (last four change); DELETE 204 twice; evil-origin PUT → 403 and no-header → 403
   with openai unchanged; a fresh process logs `[REDACTED:secret]`; the server's stderr holds no key or path.
4. **22–24 s · AC4:** the key-store pytest SKIPPED lines (POSIX permission bits) and "204 passed, 13 skipped".

Frame check: frames extracted at 1 fps and the final state of every scene opened. Each caption matches its
AC. No username, home path, temp path or full key appears: keys show as `demo-<provider>-••••••••<last4>`,
the SID shows as `<you>`, and paths show as `<data dir>`. The spec's `expectClean` also asserts this on
every transcript before it's drawn. The first ~2 s of AC1 and AC3 show only the caption on a blank page
while the fixture subprocesses run.
