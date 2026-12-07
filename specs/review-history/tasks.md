# Tasks: Local review history in SQLite (#27)

> **Phase:** Tasks · **Status:** draft · **Date:** 2026-12-07 · Spec: `spec.md` · Plan: `plan.md` · Branch: `feature/27-review-history`
> Order: T1 → T2. **T3 [P]** runs alongside T1/T2 (web/ only, disjoint files; contract fixed in plan: API Contract). T4 after all.

- [x] 1. @implementer **History store, migrations, job hook** (FR1, FR2, FR7; AC1, AC4)
  - Write the new `src/pr_evidence_reviewer/history/` package: `__init__.py`, `migrations.py`, `store.py`, `service.py`
    and `models.py`.
  - In `config.py`, add `history_path` and `history_max_reviews=200`.
  - In `fs/owner_only.py`, add a public `check_owner_only`, factored out of `read_owner_only`. Its behaviour must stay
    the same.
  - In `review/job_runner.py`, add the `on_success` hook.
  - Tests:
    - `tests/history/test_migrations.py` and `tests/history/test_store.py`.
    - `tests/review/test_job_runner_history.py`.
    - A `check_owner_only` case in `tests/fs/`.
  - **Done when:** every case in the Testing Strategy bullets for these files passes; ruff, black and mypy are clean;
    and the existing job-runner and owner-only tests still pass.
  - plan: Architecture, Data Model, Security & Privacy, Observability, Testing Strategy
- [x] 2. @implementer **History API, head check, app wiring** (FR3–FR6, FR8; AC2, AC3) (dep: 1)
  - Write the new `api/history.py` (router, `HeadSource` protocol, `SnapshotHeadSource`).
  - In `api/guards.py`, add `require_history_peer` and `require_history_write` with the history message.
  - In `errors.py`, add `SavedReviewNotFoundError` and `HistoryUnavailableError`.
  - In `github/client.py`, add `fetch_head_sha`.
  - In `api/app.py`:
    - Add the `head_source` param.
    - In the lifespan, run `history.open()`, then pass `on_success=history.save` to the JobManager.
    - Add the router, and add `/api/history` to no-store.
  - Tests: `tests/test_history_api.py`, and a `fetch_head_sha` test in `tests/github/`.
  - **Done when:** the API tests in the Testing Strategy pass, including the real-app integration test; the full
    pytest suite is green; and the OpenAPI schema lists the four routes.
  - plan: Architecture, API Contract, Security & Privacy, Testing Strategy
- [x] 3. @implementer **Saved reviews page** (FR4–FR6 UI; AC2, AC3) [P] with 1, 2
  - Move `Report` from `web/src/App.tsx` into the new `web/src/components/ReportView.tsx`, taking `mode`.
  - Write the new `web/src/components/HistoryPage.tsx` and `HistoryPage.test.tsx`.
  - In `App.tsx`, add page state and the nav, and wire "Review again" to `start`.
  - In `api.ts` and `types.ts`, add the history client and types.
  - Add a tally-counts helper in `VerdictView.tsx`.
  - Extend `api.test.ts` and `App.test.tsx`, and add styles in `styles.css`.
  - **Done when:** web lint, typecheck, vitest and build all pass, and every copy string matches the plan's Web UI
    section word for word.
  - plan: Web UI, API Contract
- [x] 4. @qa **Verification and demo** (AC1–AC4) (dep: 1, 2, 3)
  - **Gate:** ruff, black, mypy and pytest; web lint, typecheck, vitest and build.
  - **Fixture:** write the new `web/e2e/fixtures/review_history_demo.py`, reusing `report_ui_demo.py`'s fake GitHub,
    paced provider and archive. Add a `/repos/acme/shop/pulls/7` route whose head sha is read from `<dir>/head.json`
    when that file exists. Add a `set-version <dir> <n>` subcommand that sets `user_version` on the history DB.
  - **E2E:** write `web/e2e/review-history.spec.ts` in the style of `report-ui.spec.ts`, with one test per AC:
    - **AC1:** finish a review and restart the server on the same data dir, and the review is still listed. Then
      run `set-version 99` and restart, and the Saved reviews page shows the newer-version message while a new
      review still runs.
    - **AC2:** finish a review, open Saved reviews, and the item appears with PR, title, date and counts. Opening
      it shows "Saved review from …, at commit <7 hex>" and the report's claims.
    - **AC3:** opening a saved review shows "No new commits since this review.". Write `head.json` and reopen it,
      and the page shows "This pull request has new commits since this review.". "Review again" then starts a
      review whose progress shows. Also cover a GitHub failure, which shows "Couldn't check for new commits".
    - **AC4:** "Delete this saved review", accept the confirm, and the item is gone from the list and stays gone
      after a reload.
  - **Evidence:**
    - Screenshots in `specs/review-history/screenshots/`.
    - A demo GIF per `~/.claude/skills/pr-demo/SKILL.md`.
    - `specs/review-history/verification.md`, mapping each AC to its tests and including the pytest evidence for
      fresh, upgrade, refusal and bound.
  - **Done when:** every AC is mapped to a passing test.
  - plan: Testing Strategy, Web UI, API Contract

## Verification (maps 1:1 to spec Acceptance Criteria)
- **AC1** (SQLite in the data dir, with migrations): `tests/history/test_migrations.py` covers fresh, upgrade from
  each earlier version, and refusing a newer version. The e2e AC1 test covers persistence across a restart and the
  page's newer-version state.
- **AC2** (list past reviews and open a stored report): `tests/test_history_api.py` covers the list, get and the
  integration test. `HistoryPage.test.tsx` covers the page, and the e2e AC2 test covers it end to end.
- **AC3** (re-review when the head has moved): the head-check API tests, the head-status tests in
  `HistoryPage.test.tsx`, and the e2e AC3 test.
- **AC4** (tests for persistence and migration, plus delete and the size bound): `tests/history/test_store.py` covers
  persistence, delete and the bound. `test_migrations.py`, `test_job_runner_history.py` and the e2e AC4 test cover
  the rest.
