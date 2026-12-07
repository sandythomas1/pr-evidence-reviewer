# Tasks: Claim-by-claim report UI (#26)
Status: done · Spec: specs/report-ui/spec.md · Branch: feature/26-report-ui

1. [x] @implementer **API client and types for jobs** (FR1, FR3, FR4): `ReviewJobView`/step/error/report types mirroring
   `src/pr_evidence_reviewer/review/jobs.py`; `startReview`, `fetchReview`, `cancelReview` in `web/src/api.ts`
   (write header, 409 → attach via `job_id`, id shape check). Unit tests in `api.test.ts`.
2. [x] @implementer **Job flow in App + ReviewProgress component** (FR1–FR4, FR6): App drives a job (start, poll,
   cancel, terminal states) instead of the three sequential calls; new `ReviewProgress` component. Tests
   with fake timers: progress rendering, polling stops, cancel, 409 attach, failure, network error.
3. [x] @implementer **Report additions** (FR5a–f): `ReportSummary` (verdict counts, what was inspected, dropped
   citations, "You decide", "What this can't tell you"), per-claim dropped-citations line. Component tests.
4. [x] @qa **Verification and demo**: run the gate (web lint, typecheck, vitest, build; Python suite unaffected),
   Playwright e2e `web/e2e/report-ui.spec.ts` against the real app with fakes (one test per AC), screenshots
   in `specs/report-ui/screenshots/`, demo GIF, `verification.md`.
