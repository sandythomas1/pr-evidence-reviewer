# Plan: Owner-only API key store (#21)

> **Phase:** Plan · **Status:** draft · **Date:** 2026-12-01 · Architect (overnight run)
> The *how* for `spec.md` (FR1–FR8, AC1–AC4). **No DECISION NEEDED.** The Windows ACL uses `ctypes` against
> `advapi32`/`kernel32` (stdlib), so there's no new runtime dependency and no L2.

## Summary
A small `fs/` package holds the owner-only file primitives. The key store needs them, and the packet store
and checkout cache already duplicate them.
- `write_owner_only` is atomic: a temp file in the same folder that's owner-only from the moment it exists,
  then fsync and `os.replace`.
- `read_owner_only` refuses links and anything that isn't a regular file, and checks permissions on the
  handle it reads from.
- POSIX uses `0600` files in a `0700` folder.
- On Windows the temp file is created by `CreateFileW(CREATE_NEW)` with a security descriptor built from
  SDDL `O:<me>D:P(A;;FA;;;<me>)`: the owner is the user, the DACL is protected (no inheritance), and its
  one ACE gives the user full control. The descriptor is applied at creation, so no byte is ever written
  under a wider ACL.

`keys/store.py` adds `KeyStore` over `<data_dir>/ai_keys.json` (versioned JSON, three fixed providers).
Every operation runs under one `threading.Lock` and reads the file fresh, so the permission check runs on
every use and keys aren't held in memory between calls. Every key read or set is registered with the
redactor, and on `set` that happens before the write.

`api/keys.py` serves `GET /api/keys` (whether each key is set, plus its last four characters),
`PUT /api/keys/{provider}` and `DELETE /api/keys/{provider}` (204, idempotent). The write routes go through
`require_local_write` in `api/guards.py`, which #31's settings writes will reuse. It requires a custom
header, refuses an `Origin` other than the runner's own, and refuses non-loopback peers. #22 reads keys
through `ApiKeySource.get(provider) -> SecretStr | None`.

## Architecture
```
PUT/DELETE /api/keys/{provider}  (sync def → threadpool)
  TrustedHostMiddleware ─> require_local_write (header · Origin == own · loopback peer) ─> body (SecretStr)
  ─> KeyStore.set/remove ── lock ─> ensure_owner_only_dir ─> read_owner_only ─> validate ─> register ─> write_owner_only
GET /api/keys ─> KeyStore.statuses() ── lock ─> read_owner_only ─> validate ─> register ─> last four only
lifespan ─> KeyStore.load()  (sweep stale temp files, register every key; a bad file logs a warning, the runner still starts)
#22 adapters ─> ApiKeySource.get(provider)  (same read path as GET)
```
- **`fs/owner_only.py`** (new, cross-platform):
  - `NOFOLLOW`, `is_link`, and `UnsafeFileError(OSError)` with `.reason` ∈ {`link`, `not_regular`, `wider`,
    `other_owner`, `dir_wider`, `unreadable`}.
  - `ensure_owner_only_dir`, `write_owner_only`, `read_owner_only(path, max_bytes) -> bytes | None` and
    `remove_stale_temp(dir, prefix, older_than)`.
  - Pure judges `posix_file_is_owner_only(mode, uid, euid)` and `posix_dir_is_private(mode, uid, euid)`.
- **`fs/windows_acl.py`** (new): the ctypes code sits under `if sys.platform == "win32":`, so mypy on Linux
  and macOS skips it and there's no `assert` for ruff's S101. It holds:
  - `current_user_sid() -> str` (`OpenProcessToken`, `GetTokenInformation(TokenUser)`, `ConvertSidToStringSidW`).
  - `create_owner_only(path) -> int` (a CRT fd via `msvcrt.open_osfhandle`).
  - `security_facts(fd) -> SecurityFacts` (`GetSecurityInfo` on `msvcrt.get_osfhandle(fd)`, ACEs walked
    with `GetAclInformation`/`GetAce`).
  - `sddl_of(path)` for tests (`GetNamedSecurityInfoW` and `ConvertSecurityDescriptorToStringSecurityDescriptorW`).

  `SecurityFacts(owner_sid, dacl_present, aces: tuple[(ace_type, sid | None)])` and the pure
  `windows_is_owner_only(facts, user_sid)` sit **outside** the guard, so the rules are tested on every OS.
- **`keys/store.py`** (new): `KeyProvider(StrEnum)` (`anthropic`, `openai`, `gemini`), `validate_api_key`,
  the file codec, `KeyStatus`, `KeyStore` (`load`, `statuses`, `get`, `set`, `remove`) and the
  `ApiKeySource` Protocol.
- **`api/guards.py`** (new): `require_local_write`. **`api/keys.py`** (new): the router.
- **`api/app.py`**:
  - `create_app` builds `app.state.keys = KeyStore(settings.data_dir)` *before* the providers, so #22 can
    pass it to `_default_providers`.
  - `lifespan` calls `keys.load()`. On `ReviewerError` it logs `warning("API keys not loaded",
    extra={"error": error.code})` and carries on.
  - Include `keys.router`.
- **`errors.py`** adds `KeyStoreUnsafeError` (409 `key_store_unsafe`), `KeyStoreCorruptError` (409
  `key_store_corrupt`), `KeyStoreUnwritableError` (500 `key_store_unwritable`), `InvalidApiKeyError` (422
  `invalid_api_key`) and `CrossSiteRequestError` (403 `cross_site_refused`).
- **Reuse (pure refactor):** `evidence/store.py` takes the shared `is_link`, `NOFOLLOW` and
  `ensure_owner_only_dir`. `checkout/cache.py` takes `is_link` and `NOFOLLOW`. `checkout/archive.py`,
  `checkout/reader.py` and `github/archive.py` take `NOFOLLOW`. `ensure_owner_only_dir` keeps today's
  Windows behaviour (mkdir only, no ACL), so packets and checkouts don't change.

### Atomic owner-only write (FR2)
`write_owner_only(path, data)`:
1. Call `ensure_owner_only_dir(path.parent)`. It refuses a link or junction, does
   `mkdir(0o700, parents=True, exist_ok=True)`, runs `chmod 0o700` on POSIX, then checks for a link again.
2. Create the temp file `.<name>.<token_hex(8)>.tmp` in the same folder.
   - **POSIX:** `os.open(O_WRONLY|O_CREAT|O_EXCL|NOFOLLOW|O_CLOEXEC, 0o600)`, then `fchmod(fd, 0o600)`.
     Umask can only narrow the mode, and an exact mode is easier to audit.
   - **Windows:** `create_owner_only` does `CreateFileW(GENERIC_WRITE, share 0, SECURITY_ATTRIBUTES{sd},
     CREATE_NEW)`. The `sd` comes from `ConvertStringSecurityDescriptorToSecurityDescriptorW` and is freed
     with `LocalFree`. Share mode 0 means nobody else can open the file mid-write. `CREATE_NEW` refuses an
     existing name, including a planted link.
3. Write, flush, `os.fsync`, close, then `os.replace(tmp, path)`.
   - A same-volume rename keeps the file's own protected DACL.
   - On Windows, a `PermissionError` (antivirus or the indexer holding the file) is retried 5 × 20 ms. The
     sleep is injectable.
   - On POSIX, the folder is then fsynced.
4. On any exception, unlink the temp file and re-raise. `KeyStore` maps that to
   `KeyStoreUnwritableError(UNWRITABLE)`, raised `from None`.

`os.replace` replaces a link at `path` itself, never its target. A crash leaves the old file or the new one,
plus at worst a stray temp file that's owner-only from creation. `load()` removes stray
`.ai_keys.json.*.tmp` regular files older than 1 minute.

### Owner-only read (FR3)
`read_owner_only(path, max_bytes)`:
1. **Parent.** A link → `link`. On POSIX, a parent not owned by the user, or writable by group or others,
   → `dir_wider`. A readable folder exposes nothing that's 0600, but a writable one lets others swap the
   file. *(Audit F5: `dir_wider` is raised only once step 2 finds the file. A too-wide folder with no key file
   reads as "no keys", and `set` tightens the folder before writing.)*
2. **lstat.** Missing → `None`. A link → `link`. Not `S_ISREG`, or `st_nlink != 1` → `not_regular`.
3. **Open.** `os.open(O_RDONLY|O_BINARY|NOFOLLOW)`. `PermissionError` → `unreadable`. If `fstat`'s
   `(st_dev, st_ino)` differs from the lstat (a swap) → `not_regular`.
4. **Permissions on that fd.**
   - POSIX: `st_uid == euid` (else `other_owner`) and `mode & 0o077 == 0` (else `wider`).
   - Windows: `windows_is_owner_only(security_facts(fd), current_user_sid())`. GENERIC_READ includes
     READ_CONTROL.
5. **Read** at most `max_bytes + 1`. Anything over the cap is corrupt.

**Windows "wider" rule (strict, fail closed).** The owner must be the user's SID, and the DACL must be
present (a NULL DACL means everyone). Every `ACCESS_ALLOWED` ACE (type 0) must be for the user's SID.
`ACCESS_DENIED` (type 1) is fine, because it only narrows access. Any other ACE type → wider.
- *Rejected: tolerating SYSTEM and Administrators ACEs.* They can bypass ACLs anyway, but each extra SID is
  one more case to audit, and "delete it and set your keys again" always fixes the file.
- *Rejected: requiring the PROTECTED bit on read.* Only the ACEs that apply decide access, and the bit is
  asserted where we create the file.

### Why ctypes, not icacls (decision 2)
`icacls` can only tighten a file that already exists. While it's still wider, another principal could open
a handle that stays valid afterwards, which the spec forbids ("never created open and tightened later").
It also spawns a process per write and prints localised output. ctypes applies the descriptor atomically
at `CreateFileW`, reads the ACL from the same handle the bytes come from (no TOCTOU), and is stdlib.
- **Cost:** about 150 lines of careful FFI: explicit `argtypes`/`restype` on every function,
  `use_last_error=True`, `ctypes.WinError` on failure, and `LocalFree` in `finally`.
- **Verification:** Windows-only tests assert `sddl_of(path) == f"O:{sid}D:P(A;;FA;;;{sid})"` on the
  zero-byte file the moment `create_owner_only` returns, and again after a full write. `icacls` appears
  only in tests, as an independent cross-check and to widen files; `*S-1-1-0` SID syntax doesn't depend
  on the locale.

### Concurrency
- One `threading.Lock` per `KeyStore` covers every read and read-modify-write. The routes are sync `def`.
- Two runners on one data dir are last-writer-wins: each file is still whole, but one update can be lost
  (see Risks).

## Stack & Dependencies
Python 3.12, FastAPI, pydantic v2 (`SecretStr`), and stdlib `ctypes`, `msvcrt`, `secrets` and `json`. **No
new runtime or dev dependencies.** No keychain, no encryption at rest, no UI (spec Non-Goals).

## Deployment Target
None: the local-first runner (`prev serve`, ADR 0001). CI already runs pytest and mypy on ubuntu, macOS
and Windows, so each platform's permission tests run there. Skill n/a.

## Data Model
`ai_keys.json`, at most 64 KiB, written as `json.dumps(obj, indent=2, sort_keys=True) + "\n"`:
`{"version": 1, "keys": {"anthropic": "<key>", "openai": "<key>"}}`. A provider is absent when it isn't set.

**Decoding is manual and fail-closed.** There's no pydantic model over key material, because a
`ValidationError` carries its input.
- `json.loads` catches `(ValueError, RecursionError)` (lesson 2026-11-04).
- The top level must be an object with exactly `version` and `keys`.
- `version` must be a non-bool int: `1` is OK, `> 1` → `KeyStoreCorruptError(NEWER)`, anything else →
  `CORRUPT`.
- `keys` must be an object whose names are `KeyProvider` values and whose values each pass
  `validate_api_key`. Otherwise → `CORRUPT`.
- Everything is raised `from None`, and no message includes the file's contents.

**Versioning and edits:**
- A new provider or field bumps `version`, so an older runner refuses with `NEWER` instead of silently
  dropping a key when it rewrites the file.
- Removing the last key writes `{"version": 1, "keys": {}}`. Removing from a missing file writes nothing.
- No vendor origin is stored. ADR 0004 hard-codes each vendor's https origin, so the provider id binds the
  key to its origin. An overridable origin would bump `version`.

**Key validation** (`validate_api_key(raw: str) -> str`, shared by the API and the codec):
- Strip surrounding whitespace first (pasted keys often end with a newline).
- Then require `MIN_SECRET_LENGTH` (12) ≤ len ≤ 512.
- Every character must be in `\x21-\x7e` **except** `"`, `'` and `\`.
  - JSON and `repr` escape those three, and an escaped copy wouldn't equal the registered value the
    redactor matches.
  - No vendor key uses them.
- Failure → `InvalidApiKeyError(INVALID_KEY)`, which never contains the value.

**No vendor-prefix check, hard or soft.** Vendors keep adding shapes (`sk-`, `sk-proj-`, `sk-svcacct-`,
`sk-ant-api03-`, `AIza…`), so a hard check would refuse valid keys of a new shape. A soft warning is a UI
nicety for #31, and whether a key works is #22's `status()`. The redactor's built-in patterns cover the
known shapes, and its registry covers any shape.

`KeyStatus(BaseModel, frozen)`: `provider: KeyProvider`, `is_set: bool`, `last_four: str | None`
(`key[-4:]` only). The API returns the raw four characters, and #31 renders "…abcd".

## API Contract
All routes are sync `def` in `api/keys.py` and use the standard error envelope.

| Route | Success | Errors |
|---|---|---|
| `GET /api/keys` | 200 `KeysResponse {keys: KeyStatus[3]}` in the order anthropic, openai, gemini; `Cache-Control: no-store` | 409 `key_store_unsafe` / `key_store_corrupt` |
| `PUT /api/keys/{provider}` with body `SetKeyRequest {key: SecretStr}` | 200 `KeyStatus` (set or replaced) | 403 `cross_site_refused`; 422 `invalid_request` (unknown provider, missing or extra field, wrong type); 422 `invalid_api_key`; 409; 500 `key_store_unwritable` |
| `DELETE /api/keys/{provider}` | 204, also when the key isn't set | 403; 422 (unknown provider); 409; 500 |

**Request handling:**
- The path param is `provider: KeyProvider`. The existing 422 handler prints field names only ("Check
  these fields: provider.").
- `SetKeyRequest` uses `ConfigDict(extra="forbid", hide_input_in_errors=True)`.
- The route calls `validate_api_key(body.key.get_secret_value())`, so the 422 states the rule without the
  value.
- No response contains key material beyond `last_four`.

**`require_local_write`** (`api/guards.py`) is used as `dependencies=[Depends(require_local_write)]` on both
write routes, and #31 reuses it. It raises `CrossSiteRequestError(CROSS_SITE)` → 403. It runs after
TrustedHost and before body validation, so a cross-site request with a bad body still gets 403.
1. **`X-Requested-With: prev` is required.** A cross-origin page can't send a custom header without a CORS
   preflight, and the runner has no CORS middleware, so the preflight fails.
2. **`Origin`, if present, must equal `f"{request.url.scheme}://{Host}"`** (case-insensitive; the Host is
   already allowlisted).
   - `Origin: null` is refused.
   - A missing `Origin` is allowed (curl, tests), because browsers always send `Origin` on PUT and DELETE.
3. **`request.client.host` must be a loopback IP.** With `--host 0.0.0.0`, a LAN machine must not be able
   to swap in its own key and so receive the PR code. ADR 0004: remote opt-ins are never set over HTTP.

**Messages:**
- `CROSS_SITE`: "Keys can only be changed from the reviewer's own page on this computer. Open the reviewer at
  its address and try again."
- `INVALID_KEY`: "An API key is one line of {MIN_SECRET_LENGTH} to 512 printable characters with no spaces
  or quotes. Copy the key again from your provider's console."

**#31 handoff:**
- The web client sends `X-Requested-With: prev` on PUT and DELETE.
- The `vite dev` proxy must rewrite `Origin` to `RUNNER_URL`, because the page's origin is
  `localhost:5173`. The built UI is same-origin.
- Threat T2: the proxy must answer 403 to a non-loopback `req.socket.remoteAddress`, rewrite `Origin`
  only when it is exactly the dev server's own origin (otherwise forward it unchanged), and set
  `server.cors: false`. Tests: `Origin: http://localhost:9999` through :5173 gets 403, the dev server's
  own origin gets 200, and a foreign-origin OPTIONS gets no ACAO. Also in ADR 0005.

**#22 interface:** `class ApiKeySource(Protocol): def get(self, provider: KeyProvider) -> SecretStr | None`.
- `KeyStore` implements it, and `_default_providers(settings, keys)` receives `app.state.keys`.
- Adapters call `get()` per request and never cache. A removed key or an unsafe file takes effect at once.
- `status()` maps `KeyStoreUnsafeError` and `KeyStoreCorruptError` to unavailable with `error.message`.
- `get_secret_value()` is called only where the HTTP header is built.

## Security & Privacy
There's no `threat-model.md` yet. The security-reviewer models threats before implementation starts and
audits after it.

- **Disk:** files are created owner-only and never tightened afterwards. Writes are atomic replaces. Links
  are refused and only single-link regular files are accepted, with the fd checked against the earlier
  lstat. Wider or foreign-owned files are refused with a fix-it message. The POSIX folder is 0700.
- **Responses:** only `last_four` leaves the store. Messages are fixed, with `hide_input_in_errors` set.
  GET sends `no-store`. There's no CORS, and a test asserts that preflight gets no
  `Access-Control-Allow-Origin`.
- **Logs (threat T5):** the 422 handler and every middleware never log a `RequestValidationError`, its
  `.body` or its `.errors()`: they hold the raw request input.
- **Logs:** on `set`, the key is registered before the write; on `load` and every read, it's registered
  first. Errors are raised `from None` and log only a code or reason, never a path or contents. A removed
  key stays registered, so any copy still around stays masked.

**Memory:** keys are held in `SecretStr` only for the length of a call, and `KeyStore`'s repr has none.
Python can't zero strings, which is accepted.

**CSRF and LAN writes:** `require_local_write`, plus TrustedHost (which blocks DNS rebinding).

**Residual risk (for the security-reviewer):** the runner has no local authentication. Another account on
the same machine can call the loopback API with the header and swap in its own key. That's already true of
every route (reviews use your gh token). Fixing it needs a per-session token, which is out of scope.

**Fix-it messages** (`{path}` and `{dir}` are shown to the local user and never logged):
- `UNSAFE_POSIX`: "The key file {path} can be read or changed by other users, so it wasn't used. If you
  trust its contents, run `chmod 600 {path}`. Otherwise delete it and set your keys again."
- `UNSAFE_WINDOWS`: "The key file {path} can be opened by other accounts on this computer, so it wasn't
  used. Delete it and set your keys again; the reviewer recreates it for your account only."
- `OTHER_OWNER`: "The key file {path} belongs to another account, so it wasn't used. Delete it and set your keys again."
- `NOT_REGULAR`: "The key file {path} is a link or not a regular file, so it wasn't used. Delete it and set your keys again."
- `DIR_WIDER`: "Other users can change the folder {dir}, so the key file in it wasn't used. Run `chmod 700 {dir}`, then try again."
  PUT and DELETE tighten the folder to 0700 themselves, then still check the file.
- `UNREADABLE`: "Your account can't read the key file {path}. Delete it and set your keys again."
- `CORRUPT`: "The key file {path} is damaged, so no keys were loaded. Delete it and set your keys again."
- `NEWER`: "The key file {path} was saved by a newer version of the reviewer. Update the reviewer, or delete the file and set your keys again."
- `UNWRITABLE`: "Couldn't save the key file in {dir}. Check that you can write to that folder, then try again."

## Observability
`keys.store` logs `info` "API key set" / "API key removed" (`extra={"provider"}`), `warning` "Key file
refused" (`extra={"reason"}`) and `warning` "Key file unreadable" (`extra={"error": "corrupt" | "newer"}`).
`lifespan` logs a warning by error code when the startup load fails. No metrics (local runner).

## Testing Strategy (AC4)
**Conventions:**
- Platform skips follow the suite's pattern: `skipif(sys.platform == "win32", reason="POSIX permission
  bits")` and `skipif(sys.platform != "win32", reason="Windows ACLs")`.
- A file symlink test calls `pytest.skip("creating symlinks needs Developer Mode or admin on Windows")` on
  `OSError`. Folder links use `tests/checkout/fakes.make_dir_link` (a junction on Windows).
- Test keys are built at runtime from pieces (`"test-" + "k" * 20 + secrets.token_hex(4)`), so there's no
  secret-shaped literal in the repo.
- API tests use `Settings(data_dir=tmp_path)`.

**Test files** (each written test-first in its task; the case lists are in `tasks.md`):
| File | Runs on | Covers |
|---|---|---|
| `tests/fs/test_owner_only_rules.py` | all | the pure Windows and POSIX judges over synthetic facts and modes |
| `tests/fs/test_owner_only.py` | all | round trip, failed replace, link refusal, cap, temp sweep, lstat/open swap |
| `tests/fs/test_owner_only_posix.py` | POSIX | exact modes under `umask(0)`, temp file 0600 before replace, `wider`, `dir_wider`, `O_NOFOLLOW` |
| `tests/fs/test_windows_acl.py` | Windows | exact SDDL at creation and after a write, temp via `create_owner_only`, icacls cross-check, Everyone grant and re-enabled inheritance refused, `CREATE_NEW` |
| `tests/keys/test_key_validation.py` | all | lengths 11/12/512/513, every refused character class, stripping, no echo |
| `tests/keys/test_key_store.py` | all | set/replace/remove, every corrupt variant and `NEWER`, reason → message, registration order, 20-thread race, real redaction, `repr` hygiene |
| `tests/test_api_guards.py` | all | every refusal and pass case of `require_local_write`, no CORS |
| `tests/test_keys_api.py` | all (409 cases per platform) | AC2/AC3 end to end, 422 without echo, cross-site leaves the file byte-identical, 409 fix-its, startup registration, leak sweep of bodies, headers and caplog |
- **e2e/demo** (`@qa`): `web/e2e/key-store.spec.ts` plus `web/e2e/fixtures/key_store_demo.py`. The fixture
  runs the real `prev serve` path through `cli.main(..., base_settings=Settings(data_dir=<tmp>))`, because
  there's no `--data-dir` flag and the demo must never touch the real data dir.

## Docs
- The README gets an "API keys" section: where the file is, its permissions, the routes with a curl example
  (including the header), and what the fix-it messages mean.
- Module docstrings for `fs/owner_only.py`, `fs/windows_acl.py` and `keys/store.py` record the rules above.
- **ADR 0005, "API keys live in an owner-only file" (≤ 40 lines):**
  - A file, not a keychain, and no encryption at rest.
  - The Windows descriptor at creation through ctypes (icacls rejected).
  - The strict read rule.
  - `require_local_write` as the rule for every settings write. That refines ADR 0004's "Settings writes".

## Risks & Trade-offs
- **Risk:** ctypes signature or lifetime bugs crash the process or leak a descriptor. → **Mitigation:**
  explicit `argtypes`/`restype`, `use_last_error`, `LocalFree` in `finally`, the exact-SDDL test, Windows
  CI, and the pure judge tested on every OS.
- **Risk:** the POSIX tests can't run on the Windows dev box overnight. → **Mitigation:** they run in the
  ubuntu and macOS CI jobs on the PR, and QA's verification cites that run.
- **Risk:** antivirus holds the file, so `os.replace` fails on Windows. → **Mitigation:** a bounded retry,
  then `UNWRITABLE`.
- **Risk:** two runners on one data dir lose an update. → **Accepted:** one runner per machine is the norm,
  files are always whole, and a cross-process lock needs platform locking code.
- **Trade-off:** the strict Windows rule refuses a file someone edited in Explorer (which adds SYSTEM and
  Administrators). We chose an auditable rule over convenience, and deleting the file fixes it.
- **Trade-off:** reading fresh on every call costs a few syscalls per review. In return, permission changes
  and removals are seen at once and keys stay out of memory.
- **Trade-off:** `curl` callers must add `-H 'X-Requested-With: prev'`. That's defence in depth on top of
  the Origin check.
- **Trade-off:** the shared-helper refactor touches five existing modules. It's mechanical, guarded by the
  existing tests, and ends four copies of `_NOFOLLOW` and two of `is_link`.

## Skills Consulted
system_design, software_architecture, security, testing. Lessons 2026-11-04 (json recursion is
platform-dependent) and 2026-11-30 (heavy work off the event loop: these routes are sync `def`).
