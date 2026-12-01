# Review: Background review jobs (#25)

Lead summary of the reviews for this feature (overnight /build, 2026-12-01). Details: `threat-model.md`, `security-audit.md`, `verification.md`.

## Security
- **Threat model (before code):** found 5 High threats: cross-site starts and cancels, orphaned processes on cancel, state races, resource exhaustion, and unobserved task crashes. Each became a design element and a test before any code was written.
- **Audit part 1 (job domain, runner, pipeline):** PASS.
  - F1 (Medium) **fixed**: a job cancelled before its first step stayed "queued" forever and blocked its PR. Now any job that isn't finished is closed and released when its task ends, with a regression test.
  - F3, F4, F6 and F7 (Low) fixed.
  - F5 (Low) accepted: the oldest finished report can be evicted early when the store is full.
  - **F2 (Low) open as a follow-up:** there's no end-to-end test of a *deep* job being cancelled through the job manager. Process-tree kill and working-copy cleanup are each proven separately.
- **Audit part 2 (router, guards, app wiring):** PASS.
  - A live bypass probe was refused on every vector: missing header, `null` or foreign Origin, suffix tricks, `X-Forwarded-For`, Host, HEAD/OPTIONS and method override.
  - F1 (id shape) and F2 (unknown fields refused) fixed; F4 tests added.
  - F3 (Low) accepted: a cross-site POST with broken JSON gets 422 instead of 403, and changes nothing.
- **Keys endpoints:** the guards were refactored into factories, and the existing keys-guard tests pass **unmodified**.
- **Refactor:** the claims and verdicts endpoints now share `review/pipeline.py`. Their existing tests pass unmodified, and the audit confirmed their security behaviour is unchanged.

## Known limits / follow-ups (not blocking)
- **Pre-existing:** `/api/snapshots`, `/api/claims` and `/api/verdicts` have no cross-site guard (only `/api/keys`, and now `/api/reviews`, do). This needs its own issue.
- **Web UI:** the app still uses the old three-call flow. Switching to jobs with a progress view is a follow-up (L1 scope decision).
- **Untested platforms and branches:** the process-tree cancel is proven on Windows only (POSIX is left to CI), and the `KeyboardInterrupt`/`SystemExit` branch is untested.
- **Deep slot:** a deep job holds a running slot while it waits for the deep slot (accepted; documented).

## Blocking findings
None open.
