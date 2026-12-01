# Spec: Owner-only API key store (#21)

> **Phase:** Specify · **Status:** clarified · **Owner:** Lead (overnight run) · **Date:** 2026-12-01
> Issue: #21 (part of #3). Depends on #9 (structured logging and redaction, PR #54). The *what* and *why*.

## Problem
#22 will add bring-your-own-key providers for Anthropic, OpenAI and Gemini. Those need the person's API keys
somewhere on their machine. A key is a credential that bills their account, so it must be readable only by
them, must never come back out of the API, and must never reach a log line.

## Goals
- Keys for Anthropic, OpenAI and Gemini are stored on this machine and readable only by the current user.
- The API can set, replace and remove a key, and can show which keys are set, but it never returns a key.
- Every stored key is masked by the log redactor from #9.

## Non-Goals
- Using the keys to call a vendor. That's #22.
- A settings page. That's #31. This feature exposes the API the page will use.
- Encrypting keys at rest or using an OS keychain. Owner-only file permissions are the control the issue asks
  for, and it matches how CLIs like `gh` keep tokens. (Revisit if a keychain is wanted later.)
- Syncing keys anywhere, or importing them from environment variables.

## Functional Requirements
1. Keys live in `ai_keys.json` in the runner's data dir (`Settings.data_dir`). The providers are a fixed set:
   `anthropic`, `openai`, `gemini`. Anything else is refused.
2. **Permissions.** On POSIX, the file is `0600` and its directory is `0700`. On Windows, the file's ACL grants
   access to the current user only, with inheritance turned off. The file is created with these permissions
   (never created open and tightened later). It's written atomically (temp file, then replace), so a crash
   never leaves a half-written or wider-permission file. Symlinks are not followed.
3. **Reading.** If the file has wider permissions than owner-only, or isn't a regular file, the store
   refuses to use it and says how to fix it. It doesn't silently read a key others could have read or
   replaced. A missing file means no keys. A corrupt file is a clear error, never a crash, and the error
   doesn't contain the file's contents.
4. **API.**
   - `GET /api/keys` lists each provider with whether a key is set and, if it is, a hint of the key's last
     four characters only.
   - `PUT /api/keys/{provider}` sets or replaces a key.
   - `DELETE /api/keys/{provider}` removes it. Removing a key that isn't set succeeds (idempotent).
   - No response, error, or log line ever contains a key or more than its last four characters.
5. **Write protection.** The write routes refuse cross-site requests: they check the `Origin` (or require a
   custom header) on top of the existing host allowlist (ADR 0004). A page on another site must not be able to
   set or remove a key.
6. **Validation.** A key must be a single line of printable ASCII without spaces, within sane length bounds,
   and long enough for the redactor to mask (`MIN_SECRET_LENGTH`). Invalid input gets a 422 with a message
   that doesn't echo the value.
7. **Redaction.** Every key is registered with the log redactor (#9) when it's loaded at startup and when it's
   set.
8. Keys are held in memory as opaque secrets (e.g. pydantic `SecretStr`), so a repr or a validation error
   can't print them.

## Non-Functional Requirements
- **Security:** keys are credentials (OWASP A02/A07). Least privilege on disk, nothing in responses or logs,
  CSRF-safe writes.
- **Dependencies:** no new runtime dependency unless it's unavoidable for the Windows ACL. (A new dependency
  is a decision for Sandy.)
- **Tests:** permission tests run on the platform they test. A Windows-only test is skipped on POSIX and vice
  versa, with a reason.

## Acceptance Criteria (from #21)
- [ ] AC1 Stored in `ai_keys.json` in the runner data dir with owner-only permissions (POSIX 0600; Windows ACL limited to the current user).
- [ ] AC2 The API never returns a key, only its last four characters.
- [ ] AC3 Set, replace and remove work, and keys are registered with the log redactor (#9).
- [ ] AC4 Tests cover permissions, hints and removal.
