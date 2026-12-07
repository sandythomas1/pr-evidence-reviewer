# Verification: Local review history in SQLite (#27)

> Task 4 (@qa) · 2026-12-07 · branch `feature/27-review-history` (stacked on `feature/26-report-ui`)
> E2E: `web/e2e/review-history.spec.ts` with `web/e2e/fixtures/review_history_demo.py` (real `create_app`
> serving the production build; fake GitHub with a `head.json` head override, fake archive, paced fake
> provider; a `set-version` subcommand for the newer-database case). No real GitHub or model is called.

| AC | Test(s) or screenshot that prove it | Command | Result | Evidence |
|---|---|---|---|---|
| AC1 SQLite in the runner's data dir, with migrations (fresh, upgrade, newer-version refusal) | e2e `AC1 · finished reviews are saved in SQLite in the data dir and survive a restart; a newer database leaves new reviews working` (file exists at `<data_dir>/history/history.sqlite3`; listed after a runner restart; DB at `user_version` 99 → Saved reviews shows the "saved by a newer version" alert, `/api/history` is 503, a new review still succeeds). Unit: `tests/history/test_migrations.py` (`test_a_fresh_database_lands_at_the_latest_version_with_the_reviews_table`, `test_the_real_schema_upgrades_from_each_earlier_version`, `test_a_two_step_schema_upgrades_from_each_earlier_version_and_keeps_rows`, `test_a_failing_migration_rolls_back_to_the_old_version`, `test_a_newer_database_is_reported_too_new_and_never_written`, `test_the_store_refuses_a_newer_database_without_touching_it`); `tests/history/test_service.py::test_a_newer_database_is_too_new_and_every_read_says_so`; `tests/test_history_api.py::test_a_newer_database_makes_history_a_503_while_reviews_still_work`, `::test_a_review_that_succeeds_is_saved_and_survives_a_restart` | `npx playwright test e2e/review-history.spec.ts` (from `web/`); `uv run pytest -q tests/history tests/test_history_api.py` | PASS | `screenshots/ac1-newer-database.png`; demo frames 1–2 |
| AC2 List past reviews; open a stored report | e2e `AC2 · Saved reviews lists past reviews with PR, title, date and counts, and opens a stored report` (newest first; item text `acme/shop #7: Make refunds idempotent, <date>, Of 3 claims: 1 supported, 1 contradicted, 1 insufficient evidence`; opening shows `Saved review from <date>, at commit aaaaaaa` with the full sha in `title`, the three claims and the summary). Unit: `tests/test_history_api.py` list/paging/get/404/no-store/peer-guard tests; `tests/history/test_store.py` list, cursor and validation tests; `web/src/components/HistoryPage.test.tsx` (22 tests) | same e2e; `uv run pytest -q tests/test_history_api.py`; `npx vitest run src/components/HistoryPage.test.tsx` | PASS | `screenshots/ac2-saved-list.png`, `screenshots/ac2-opened-saved-review.png`; demo frame 3 |
| AC3 Re-review when the PR head has moved | e2e `AC3 · the page says whether the PR has new commits, and 'Review again' starts a new review` (unchanged head → "No new commits since this review." in a polite live region; `head.json` moves the head → "This pull request has new commits since this review."; "Review again" shows Review progress and finishes a review at the new head `bbbbbbb`, which becomes the newest saved review; GitHub 500 → "Couldn't check for new commits" and the report still opens). Unit: `tests/test_history_api.py::test_the_head_check_says_not_moved_when_the_head_is_unchanged`, `::test_the_head_check_says_moved_when_the_pull_request_has_new_commits`, `::test_a_github_failure_in_the_head_check_is_mapped`; `tests/github/test_fetch_head_sha.py`; head-status tests in `HistoryPage.test.tsx` | same e2e; `uv run pytest -q tests/test_history_api.py tests/github/test_fetch_head_sha.py` | PASS | `screenshots/ac3-new-commits.png`; demo frames 4–5 |
| AC4 Tests for persistence and migration (plus delete and the size bound) | e2e `AC4 · a saved review can be deleted after a confirm, and stays gone` (dismissing the confirm keeps it; accepting removes it, announces "Saved review deleted.", focuses the list heading; still gone after reload; `GET /api/history/<id>` → 404). Persistence: `tests/history/test_store.py::test_a_saved_review_round_trips_with_its_metadata_and_report`, `tests/history/test_migrations.py::test_a_saved_review_survives_a_reopen`, `tests/review/test_job_runner_history.py` (hook once on success, never on fail/cancel, a failing hook leaves the job succeeded). Migration: see AC1. Delete: `test_store.py::test_delete_removes_one_review_for_good`, `::test_a_deleted_review_leaves_none_of_its_bytes_in_the_file`, `tests/test_history_api.py::test_delete_removes_a_saved_review_for_good`, `::test_a_cross_site_delete_is_refused_and_deletes_nothing`. Bound: `test_store.py::test_the_oldest_reviews_are_dropped_beyond_the_bound`, `::test_saving_within_the_bound_drops_nothing`, `::test_an_evicted_review_leaves_none_of_its_bytes_in_the_file`, `::test_the_bound_must_be_positive` | same e2e; `uv run pytest -q tests/history tests/review/test_job_runner_history.py tests/test_history_api.py tests/fs/test_check_owner_only.py tests/github/test_fetch_head_sha.py` → 116 passed, 3 skipped (POSIX-only permission cases on Windows) | PASS | `screenshots/ac4-before-delete.png`, `screenshots/ac4-after-delete.png`; demo frame 6 |

## Gate (2026-12-07, Windows 11)

| Check | Command | Result |
|---|---|---|
| pytest | `uv run pytest -q` | 2884 passed, 75 skipped |
| ruff | `uv run ruff check .` | **FAIL**: 1 error, I001 unsorted imports in `src/pr_evidence_reviewer/history/models.py:7` (blank line between `from datetime import datetime` and `from typing import Self`); production code, routed to the implementer |
| black | `uv run black --check .` | pass (212 files unchanged) |
| mypy | `uv run mypy` | pass (78 source files) |
| web lint / typecheck / format | `npm run lint`, `npm run typecheck`, `npm run format:check` | pass |
| vitest | `npm run test` | 233 passed (11 files) |
| build | `npm run build` | pass |
| e2e (all specs) | `npx playwright test` (from `web/`) | 37 passed |

## Demo

`demo/review-history.gif` (24.2 s, 6.8 MB, 1280 wide, AC1–AC4) and `demo/review-history.webm`, recorded with
`PR_DEMO=1 npx playwright test e2e/review-history.spec.ts --config playwright.demo.config.ts` and encoded with
the pr-demo `to_gif.py --from-report`. Frames checked: the AC1 newer-database caption over the New review page,
the AC3 saved review at `aaaaaaa` with "No new commits since this review.", and the AC4 saved review at
`bbbbbbb` with "This pull request has new commits since this review." under the "AC4 · Delete a saved review"
caption. Only seeded data (acme/shop #7) is on screen.

## Re-verification after the security and UX fix rounds (Lead, 03:57)
Final code: pytest 2897 passed / 75 skipped; ruff, black, mypy clean; web lint, typecheck, vitest 237, build, format:check; all Playwright specs 37/37 (implementer, after the UX round). Demo re-recorded on this code (4 passed), frames checked: newer-database AC1 caption over a working new review; saved review "of acme/shop #7 … at commit aaaaaaa" with "No new commits since this review."; at bbbbbbb "This pull request has new commits since this review."
