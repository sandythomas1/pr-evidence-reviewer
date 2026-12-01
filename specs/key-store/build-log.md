# Build log: key-store (#21)

## Phase 0: Intake (2026-12-01 02:24, overnight run, brief docs/overnight/2026-11-30-3.md)
- Selected: #21, Week 3, promoted to Ready by Sandy at preflight. Claimed (In Progress).
- Worktree `internal-pr-tool-overnight-21-key-store`, branch `feature/21-key-store`, **stacked on
  feature/20-ollama-adapter** (cb168ca, PR #56 → #55 → #54). #21 only depends on #9, but a linear stack avoids
  conflicts in app wiring, config and README. L1. Merge order: #54 → #55 → #56 → this.
- Spec written from the issue. Lead (L1): no settings page (#31's scope); no keychain or at-rest encryption
  (the issue asks for owner-only permissions); a new runtime dependency for the Windows ACL would be an L2,
  so the plan should avoid one.

## Phase 1: Route
Surfaces: secrets on disk, a new write API (CSRF), file permissions across OSes, the log redactor.
- architect: *Reduces the risk of a store that's briefly world-readable, a Windows ACL that doesn't really
  limit access, and an API shape #22 and #31 can't use.* Settles the store, ACL and API design before code.
- implementer: default for code.
- security-reviewer (threat model, then audit): *Reduces the risk of key disclosure through files, responses,
  logs or a cross-site write.* Mandatory trigger: secrets.
- qa-tester: default; PR demo.
- Skipped: product-owner (concrete ACs), domain-expert (no domain rule), ux-language-advocate (no screen; error
  text is reviewed by security and QA), critic, devops.

## Phase 2: Plan (02:24)
- architect dispatched: plan.md + tasks.md (store design, a dependency-free Windows ACL, API + CSRF, redaction, the #22 read interface).
- architect (02:33): plan.md + tasks.md (10 tasks: 8 implementer, 2 qa). New fs/owner_only.py (atomic owner-only
  write: O_EXCL|O_NOFOLLOW 0600 on POSIX; ctypes CreateFileW with a protected single-ACE SDDL on Windows, so the
  descriptor applies at creation); a checked read that refuses links and wider permissions; keys/store.py KeyStore
  (lock, reads fresh, versioned JSON, fail closed); GET/PUT/DELETE /api/keys (last four only); a reusable
  require_local_write guard (X-Requested-With: prev + Origin match + loopback peer); ApiKeySource Protocol for #22.
  No new dependency, no L2. ADR 0005 drafted in task 8.
- Lead: accepted, except task 7 (moving five existing modules onto the shared helpers) is deferred (L1). It's a
  refactor outside #21's ACs that would touch checkout and evidence code tonight with no reviewer asking for it.

## Phase 4: Implement (02:35)
- implementer dispatched: tasks 1–6, 8.
- security-reviewer dispatched in parallel (threat-model mode on plan.md → threat-model.md); findings go to the
  implementer before QA.
- security-reviewer (02:42): threat-model.md saved by the Lead (the reviewer's mode writes nothing). No Critical or
  High. Mediums: T1 the X-Forwarded-For peer spoof, T2 the Vite proxy origin rewrite (#31 handoff), T3 checking
  owner-only before the first key byte, T4 an Origin set built from Settings (not Host), T5 no logging of 422
  validation errors. Lows: T6–T15.
- Lead → implementer, fix loop 1 (02:42): T1, T3–T5 plus the Lows T6–T10 and T12–T14 folded into tasks 3–6, and
  T2/T11/T15/R1–R4 recorded in the #31 handoff and ADR 0005. T2 doesn't touch vite.config.ts in this feature.
- implementer (02:54, after a turn-limit resume): tasks 1–6 and 8 done, plus every threat-model ID T1, T3–T10 and
  T12–T14, each with a pinning test. T2/T11/T15/R1–R4 are in ADR 0005 and the #31 handoff. Gate: 1774 passed,
  17 skipped (16 POSIX-only, 1 symlink-admin), ruff/black/mypy clean. web/ untouched. Lesson appended: "`raise X
  from None` still sets `__context__`; raise outside the except to drop it".

## Phase 5: Verify (02:55)
- qa-tester dispatched: tasks 9–10 (e2e key-store.spec.ts with a temp data dir, demo GIF, full gate, verification.md).
- security-reviewer dispatched in parallel: audit mode on the branch diff vs origin/feature/20-ollama-adapter.
- security-reviewer audit (03:15): not blocking. Every claimed fix is verified. 5 Low: F1 the 422 echoes extra
  field names (`{"<key>":1}` echoes the key, against FR4), F2 the README curl puts the key in argv, F3
  remove_stale_temp can raise PermissionError and stop startup, F4 unhandled 500s lack no-store, F5 a umask-002
  data dir gives 409 before any key exists. Saved as security-audit.md.
- Lead → implementer, review fix loop 1 (03:15): F1, F2, F3, F5 fixed; F4 the headers in the unexpected_error
  handler. Cheap, and F1 breaks a stated requirement.
- implementer (03:05): review fix loop 1 done. F1 a 422 names extra fields "unexpected field"; F2 the README uses
  stdin and Read-Host forms; F3 the sweep never raises; F4 every unhandled 500 carries no-store and the security
  headers; F5 dir_wider only applies when the key file exists (plan.md step 1 annotated by the Lead). Root gate:
  1783 passed, 20 skipped (19 POSIX-only), ruff/black/mypy clean. Waiting on QA's verification.
- qa-tester (03:07, after a turn-limit resume): PASS 4/4 ACs. Playwright 16/16, demo 24 s (AC1–AC4), frame check clean.
  Added tests/test_keys_refused_file.py. Q1 (LOW): older e2e specs start the server with the real data dir (follow-up).
- Lead (03:08): re-ran the final-tree gate: pytest 1786 passed/20 skipped, ruff/black/mypy and web lint/format/typecheck
  clean, key-store e2e 4/4. Frames s_09/s_15/s_22/s_24 checked: no username, path or full key. review.md written.

## Phase 6: Ship (03:10)
- Demo published to pr-media (85617d9). Commit c24fd1d pushed on feature/21-key-store. PR https://github.com/sandythomas1/pr-evidence-reviewer/pull/57
  into dev, stacked on #56. Board #21 → Agent Review.
- #21 Owner-only API key store: shipped · PR https://github.com/sandythomas1/pr-evidence-reviewer/pull/57
