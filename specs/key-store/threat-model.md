# Threat model: Owner-only API key store (#21)

> security-reviewer · 2026-12-01 · Mode: threat-model · Inputs: spec.md, plan.md, tasks.md, config.py, api/app.py,
> api/errors.py, api/web.py, cli.py, observability/{redaction,logging}.py, ADR 0004, web/vite.config.ts,
> installed fastapi 0.162.7 / starlette 1.10.0 / uvicorn 0.54.0. Task 7 is out of scope.
> **Verdict: nothing blocks.** T1–T5 (Medium) are plan changes folded in by ID. The low-severity items are one line each.
> (The reviewer's mode writes nothing, so the Lead saved this file from its report.)

## Assets
- **A1** Anthropic/OpenAI/Gemini keys in `ai_keys.json`. They bill the person's account. Under #22 they also decide *whose vendor account receives the PR code*, so a **key swap is a code-exfiltration path**, not just a billing problem.
- **A2** Key status (which providers are set, last four characters).
- **A3** Log stream, API responses and OpenAPI docs: places a key could leak.

## Trust boundaries
- **B1 Browser ↔ runner (loopback HTTP):** `GET/PUT/DELETE /api/keys[/{provider}]`. Adversaries: a cross-site page, a DNS-rebinding page, another `localhost:*` origin, XSS in the runner's own UI.
- **B2 LAN ↔ runner:** only reachable with `--host 0.0.0.0` or another non-loopback bind.
- **B3 Other local accounts ↔ data dir and loopback port:** accepted residual risk R1.
- **B4 Vite dev proxy (:5173) ↔ runner:** a loopback hop that can hide the real Origin and peer.
- **B5 Process ↔ filesystem:** non-ACL volumes, links, swaps, crash leftovers.

## Findings

**T1 [Medium] [VERIFIED] The loopback-peer check can be spoofed (B2).**
- **Issue:** `_run_uvicorn` calls `uvicorn.run(...)` with the default `proxy_headers=True`, which rewrites `scope["client"]` from `X-Forwarded-For` for peers in `FORWARDED_ALLOW_IPS` (an env var; `*` is common in containers). With `--host 0.0.0.0`, a LAN client sends `X-Forwarded-For: 127.0.0.1` and `X-Requested-With: prev` and passes the guard.
- **Fix:**
  - Use `uvicorn.run(..., proxy_headers=False)`.
  - The guard parses `request.client.host` with `ipaddress.ip_address`, unwraps `ipv4_mapped`, and requires `.is_loopback`.
  - `None` or a non-IP value (such as `"testclient"`) gets 403, never 500. Never allow-list `"testclient"`; tests pass `client=("127.0.0.1", 50000)`.
- **Tests:**
  - A spy shows `proxy_headers=False`.
  - These each get 403: `"testclient"`, `None`, `"::ffff:192.168.1.5"`, and `("192.168.1.5", …)` sending XFF 127.0.0.1.
  - `"::1"`, `"127.0.0.1"` and `"127.5.5.5"` pass.

**T2 [Medium] [SUSPECTED] The Vite dev proxy hides the real Origin and peer (B4).**
- **Issue:** the plan's "#31 handoff" rewrites Origin unconditionally. Vite's default `server.cors` accepts any localhost origin and answers preflights itself, so another `http://localhost:*` app can set keys through :5173. With `vite --host`, a LAN client can too.
- **Fix (#31):** in `proxyReq`:
  - Return 403 for non-loopback `req.socket.remoteAddress`.
  - Rewrite Origin only when it is exactly the dev server's own origin; otherwise forward it unchanged.
  - Set `server.cors: false`.
- **Tests (#31):**
  - A PUT through :5173 with `Origin: http://localhost:9999` gets 403.
  - A PUT with the dev server's own origin gets 200.
  - A foreign-origin OPTIONS gets no ACAO header.

**T3 [Medium] [VERIFIED] Key bytes are written before owner-only is confirmed (B5).**
- **Issue:**
  - On Windows, the CreateFileW descriptor is dropped silently on volumes without ACLs (FAT/exFAT, some SMB redirects).
  - On POSIX, `fchmod` is a no-op on vfat/drvfs.
  - The write, fsync and replace run with no check in between, so plaintext could replace a good file with a world-readable one.
- **Fix:** before writing any byte:
  - **Windows:** open with `GENERIC_WRITE | READ_CONTROL`, and require `windows_is_owner_only(security_facts(fd), sid)` plus `SE_DACL_PROTECTED`.
  - **POSIX:** `fstat` must show `S_ISREG`, `st_uid == geteuid()` and mode `0o600`.
  - On failure: close, unlink, and raise `KeyStoreUnwritableError` with the destination untouched.
- **Test (monkeypatched, all OSes):** with a NULL DACL or a 0o777 mode, the write raises, `os.write` is never called, no temp file remains, and the old file is byte-identical.

**T4 [Medium] [VERIFIED] The Origin check repeats the Host header (B1).**
- **Issue:** a rebinding page at `http://evil.example:8765` is same-origin with itself, so only TrustedHost stops it. Any later widening of `allowed_hosts` silently opens key writes.
- **Fix:** the expected origins are a frozen set built from Settings: `{f"http://{h}:{settings.port}" for h in settings.allowed_hosts}`. Compare by exact lowercase equality.
- **Test:** in a tiny app with `TrustedHostMiddleware(allowed_hosts=["*"])`, each of these gets 403:
  - `Host: evil.example:8765` with Origin `http://evil.example:8765`;
  - Origin `http://127.0.0.1:8765.evil.example`;
  - Origin `http://127.0.0.1:9999`.

**T5 [Medium] [VERIFIED] The raw key sits in an unregistered validation error (A3).**
- **Issue:** FastAPI's `RequestValidationError` keeps `body=e.doc` for malformed JSON, and its error dicts carry `input`. On every 422 path the key isn't registered yet. Nothing logs it today, so this is latent.
- **Fix:**
  - The 422 handler and any middleware never log a `RequestValidationError`, its `.body` or its `.errors()`. Say so in the plan and ADR 0005.
  - FastAPI request telemetry stays off.
  - The PUT route registers the stripped key right after `validate_api_key` succeeds.
- **Test:** caplog at DEBUG on root, for malformed JSON with a canary, `{"key": canary, "x": 1}`, `{"key": 123}`, and a canary containing a space. No record, response body or header contains the canary.

**T6 [Low] [VERIFIED] `raise … from None` keeps `__context__`.** `__context__` still points at the `JSONDecodeError` (whose `.doc` is the whole file) or the `UnicodeDecodeError`. Fix: decode in a helper that returns a failure sentinel, and raise outside the except block. Keep the test's "`__context__` is None" assertion.

**T7 [Low] [VERIFIED] The body is parsed before the dependencies run.** Malformed JSON gets 422 before `require_local_write` runs. Nothing changes state and nothing is echoed. Tests: the cross-site 403 case uses a well-formed but invalid body, plus malformed JSON → 422 with no echo.

**T8 [Low] `GET /api/keys` has no peer check.** Fix: split the guard into `require_local_peer` (GET) and `require_local_write` (peer + header + Origin). Test: a GET from 192.168.1.5 gets 403.

**T9 [Low] Windows reads follow reparse points.** Fix: also require `S_ISREG` and `st_nlink == 1` on the fstat result. Test: nlink 2 → `not_regular`.

**T10 [Low] Handle inheritance.** `bInheritHandle` must be FALSE, because CLI subprocesses are spawned. Test: `os.get_handle_inheritable(msvcrt.get_osfhandle(fd)) is False`.

**T11 [Low] The charset allows `% & + / = # ? < >`.** An encoded copy of the key won't match the registry. #22 handoff: Gemini sends `x-goog-api-key`, never `?key=`. The test for #22: request URLs never contain the key.

**T12 [Low] `no-store` is only on GET.** Also send it on the PUT 200 and on 409s.

**T13 [Low] OpenAPI.** `SetKeyRequest` has no `examples`, and `key` is `format: password, writeOnly: true`. Test: an openapi.json check finds no example or canary.

**T14 [Low] Crash leftovers persist until the next startup.** Fix: also run `remove_stale_temp` at the start of `set`/`remove`, under the lock. Test: a stale temp file is gone after a PUT.

**T15 [Low] Misuse puts a key in a URL** (`PUT /api/keys/<key>` ends up in the access log). Accepted. The README shows the body form.

**Notes:**
- macOS extended ACLs don't show in the mode bits. Accepted; record it in ADR 0005.
- UI XSS could swap a key and route PR code elsewhere. CSP `script-src 'self'` holds. #31 must not use `dangerouslySetInnerHTML` for untrusted text.

## Accepted residual risks
- **R1** No local authentication. Another account on the machine (RDP, fast user switching) can PUT over loopback, and the impact is routing PR code to the attacker's vendor account. Follow-up: a per-launch session token for every write route.
- **R2** No encryption at rest. Same-user malware can read the file.
- **R3** Old key bytes stay in freed disk blocks.
- **R4** Two runners on one data dir: last writer wins.

## Plan controls confirmed sound
- **Windows creation:** `CreateFileW(CREATE_NEW, share 0)` with `O:<me>D:P(A;;FA;;;<me>)` leaves no window, and `D:P` blocks inheritance.
- **Windows replace:** a same-volume `os.replace` keeps the temp file's descriptor.
- **POSIX creation:** `O_CREAT|O_EXCL|O_NOFOLLOW|O_CLOEXEC, 0o600` plus fchmod leaves no window.
- **Read:** permissions are judged on the fd that's read, with an lstat/fstat dev-ino comparison, so there's no TOCTOU.
- **Strict Windows rule:** fails closed on a NULL DACL, a foreign owner, unknown ACEs, and inherited ACEs.
- **Owner check:** defeats planted-file swaps.
- **Errors:** never include file contents.
- **Browser CSRF:** the custom header with no CORS middleware stops cross-site writes. `Origin: null` is refused, and a missing Origin is fine.
- **Codec and logging:** the manual fail-closed codec, registering before the write, the redaction formatter, and the 64 KiB cap.
