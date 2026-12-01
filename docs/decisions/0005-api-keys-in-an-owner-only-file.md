# 0005 — API keys live in an owner-only file

- **Status:** Accepted
- **Date:** 2026-12-01
- **Deciders:** Sandy Thomas (owner)

## Context

The hosted providers (#22) need an Anthropic, OpenAI or Gemini API key. The runner is local-first (ADR 0001), runs on Windows, macOS and Linux, and must add no dependency.

## Decision

- **A file, not a keychain, and no encryption at rest.** Keys live in `<data dir>/ai_keys.json`, readable and writable only by your account. A key held by the same process that encrypts it adds nothing against same-user malware.
- **Owner-only from creation.** POSIX: a 0600 file in a 0700 folder. Windows: `CreateFileW` with the protected one-ACE descriptor `O:<you>D:P(A;;FA;;;<you>)`, through `ctypes`. `icacls` after creation was rejected: the file would exist with inherited permissions first. Owner-only is confirmed on the handle before any key byte is written; then fsync and an atomic replace.
- **A strict read rule.** The file is refused unless it's a single-link regular file, not a link, owned by you, and its handle shows no group or other bits (POSIX) or only allow entries for you (Windows; deny entries are fine). A file edited in Explorer gains SYSTEM and Administrators and is refused; deleting it fixes that.
- **Every settings write uses `require_local_write`**, refining ADR 0004's "Settings writes": a loopback peer (uvicorn runs with `proxy_headers=False`), `X-Requested-With: prev`, and an `Origin` that, when sent, exactly equals one built from Settings, never from the Host header. Reads need a loopback peer.
- **Nothing logs a request body.** The 422 handler and middleware never log a `RequestValidationError`, its `.body` or its `.errors()`, and a key is registered with the log redactor as soon as it's validated.

## Consequences

- **#22 handoff:** Gemini sends its key in the `x-goog-api-key` header, never `?key=` (threat T11). Adapters call `get()` per request and never cache.
- **#31 handoff:** the `vite dev` proxy must refuse non-loopback peers, rewrite `Origin` only when it's exactly the dev server's own, and set `server.cors: false` (threat T2).
- **Accepted (T15):** a key pasted into the URL (`PUT /api/keys/<key>`) reaches the access log. The README shows the body form.
- **Accepted:** macOS extended ACLs don't show in the mode bits, so the POSIX check can't see them.
- **R1:** no local authentication. Another account on this computer can set a key over loopback and so route PR code to its own vendor account. Follow-up: a per-launch session token for every write route.
- **R2:** no encryption at rest, so same-user malware can read the file.
- **R3:** old key bytes stay in freed disk blocks after a replace.
- **R4:** two runners on one data folder: the last writer wins, and every file stays whole.
