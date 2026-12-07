# Security audit: review-history (#27)
Reviewer: security-reviewer (audit mode), overnight run 2026-12-07. Persisted by the Lead. Verdict: PASS (no CRITICAL/HIGH).

| # | Sev | Where | Finding | Disposition |
|---|---|---|---|---|
| S1 | LOW | history/store.py `_connect` | Deleted/evicted reviews' bytes stay in free pages (no `secure_delete`), though FR6 promises the owner can remove private excerpts. | Fix: `PRAGMA secure_delete = ON`; test that a deleted marker is gone from the file. |
| S2 | LOW | store.py + fs/owner_only.py (Windows) | An already-existing `<data_dir>/history` folder's ACL isn't checked on Windows, so the `-journal` could inherit a wider ACL. data_dir is fixed under %LOCALAPPDATA% (user-only by default). | Deferred (follow-up issue): verify a protected owner-only DACL on an existing folder. |
| S3 | LOW | store.py `_connect` | Connect uses `.resolve()` (follows links) and the owner-only check runs only at startup. Exploitable only by someone who can write the owner-only folder. | Fix: `.absolute()` and re-run `check_owner_only` per connect. |
| S4 | LOW | store.py `_item`, models | Stored owner/repo/head aren't re-validated on read; a tampered row could steer the token-bearing head check to another api.github.com path (no SSRF). | Fix: validate owner/repo/head_sha against the existing patterns on read; invalid rows skipped. |

Clean: SQL parameterisation, migration atomicity + newer-DB refusal, size cap and bound, read validation, owner-only creation, check_owner_only refactor (key store unaffected), on_success race with cancel, guards/ids/cursors/no-store, fetch_head_sha token scope, web rendering and id checks. No new dependencies.
