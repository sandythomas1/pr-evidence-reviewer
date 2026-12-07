# Review: Local review history in SQLite (#27)

Reviewers: architect (plan), security-reviewer (audit), qa-tester (verification), ux-language-advocate (review), Lead.

| # | Source | Severity | Finding | Disposition |
|---|---|---|---|---|
| S1 | Security | LOW | Deleted/evicted reviews' bytes stayed in SQLite free pages. | **Fixed**: `secure_delete`; tests assert a deleted and an evicted marker are gone from the folder. |
| S2 | Security | LOW | On Windows, a pre-existing `history` folder's ACL isn't checked (data dir is user-only by default). | **Deferred**: follow-up issue. |
| S3 | Security | LOW | Connect followed links and checked owner-only only at startup. | **Fixed**: absolute path + check per connect; a swap at runtime makes history unavailable. |
| S4 | Security | LOW | Stored owner/repo/sha weren't re-validated before the token-bearing head check. | **Fixed**: validated on read; 7 tampered-row tests. |
| U-B1 | UX | BLOCKING | Two saved reviews of the same PR read identically. | **Fixed**: each item shows its commit. |
| U-B2 | UX | BLOCKING | "Review again" left the link field empty or stale. | **Fixed**: the field is filled and focused. |
| U-S1–S3 | UX | SHOULD | Unavailable messages didn't say new reviews aren't saved; saved-review heading didn't name the PR; Back lost your place. | **Fixed** with the exact proposed copy and focus. |
| U-N1–N2 | UX | NIT | Head-check failure copy; "Saved reviews" nav didn't return to the list. | **Fixed.** |
| Q1 | QA | — | ruff import order in history/models.py. | **Fixed** (raced with a fix round; re-checked clean). |

No open blocking findings.

Follow-ups: S2 (Windows ACL check on an existing history folder); one shared commit-id pattern (`is_commit_sha`) for the GitHub client;
reviewer feedback on verdicts (#28) adds its table through a new migration.
