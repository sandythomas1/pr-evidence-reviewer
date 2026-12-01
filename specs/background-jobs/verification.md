# Verification: Background review jobs (#25)

> QA, task 5 · 2026-12-01 05:10 · Windows 11 local run · branch working tree (uncommitted)

## Gate

| Command | Result |
|---|---|
| `uv run pytest -q` | **2779 passed, 72 skipped**, 1 warning (Starlette `httpx` deprecation, pre-existing), 57.5 s, exit 0 |
| `uv run ruff check . -q` | clean, exit 0 |
| `uv run black --check -q .` | clean, exit 0 |
| `uv run mypy` | `Success: no issues found in 72 source files` |
| `cd web && npm run -s lint && npm test && npm run -s build` | lint clean; vitest **7 files, 92 tests passed**; vite build OK |
| `cd web && npx playwright test e2e/background-jobs.spec.ts` | **3 passed** (6.8 s) against the real app on a free loopback port |

Skips are the existing POSIX-only, symlink-needs-admin and opt-in live-provider tests; none is in this feature's files.
An earlier full run before the QA test file was added reported 2710 passed; the final count includes the 56 new
literal-matrix cases.

## Acceptance criteria

| AC | Test(s) / evidence that prove it | Command | Result |
|---|---|---|---|
| AC1 `POST` returns a job id; `GET` returns status and per-step progress | `tests/test_reviews_api.py::test_a_review_starts_runs_in_the_background_and_reports` (202, 32-hex id, `Location`, 4 named steps, polls to `succeeded` with report and `assess_claims` 2/2); `tests/review/test_job_runner.py::test_a_job_reports_each_step_as_it_runs_then_the_report`, `::test_a_job_with_no_claims_skips_the_review_and_succeeds`; live HTTP: `web/e2e/background-jobs.spec.ts` "AC1" | `uv run pytest tests/test_reviews_api.py tests/review -q`; `npx playwright test e2e/background-jobs.spec.ts` | PASS |
| AC2 cancellation; one job per PR head | Cancel: `test_reviews_api.py::test_cancelling_a_running_review_stops_it_once_and_a_second_cancel_changes_nothing`, `::test_cancelling_a_finished_review_reports_its_final_status`, `::test_cancelling_a_deep_review_mid_explore_removes_its_working_copy`; `test_job_runner.py::test_cancelling_a_running_job_cancels_its_pipeline_once`, `::test_cancelling_a_queued_job_never_runs_it`, `::test_two_cancels_at_once_reach_the_pipeline_once`, the three cancel/finish race tests; `tests/llm/test_process_cancel.py::test_cancelling_the_awaiting_task_kills_the_child_and_grandchild` (Windows). Dedupe: `test_reviews_api.py::test_a_second_review_of_the_same_pull_request_is_a_409_with_the_first_id` (incl. `ACME/Shop` case variant), `::test_a_finished_review_frees_its_pull_request`; `test_job_runner.py::test_two_starts_at_once_for_one_pr_make_one_job`; `test_jobs.py::test_owner_and_repo_case_and_host_variants_share_one_key`. Live HTTP: spec "AC2" | same | PASS |
| AC3 failures become a reported analysis failure, not a crash | `test_reviews_api.py::test_a_failing_fetch_fails_the_review_with_a_fixed_reason_and_the_server_answers`; `test_job_runner.py::test_a_failing_step_fails_its_job_while_another_job_succeeds`, `::test_a_failure_after_the_evidence_is_ready_fails_the_assessment_step`, `::test_a_failure_before_the_evidence_is_ready_fails_the_evidence_step`, `::test_an_error_text_never_reaches_the_job_or_the_log`; `test_jobs.py::test_a_failing_step_fails_the_job_and_skips_the_later_steps`, `::test_a_known_reviewer_error_gets_its_fixed_reason`, `::test_an_unexpected_error_gets_the_generic_reason`, `::test_a_failure_never_copies_the_error_text` | `uv run pytest tests/test_reviews_api.py tests/review -q` | PASS (not in the demo GIF) |
| AC4 every allowed transition, every disallowed one refused | `tests/review/test_jobs.py::test_a_job_transition_is_allowed_exactly_when_it_is_in_the_table` (6×5 = 30 pairs incl. the `None` creation state), `::test_a_step_transition_is_allowed_exactly_when_it_is_in_the_table` (5×5 = 25), pinned by the literal-table tests `::test_the_job_table_is_the_planned_one` / `::test_the_step_table_is_the_planned_one`; `::test_a_terminal_job_status_is_final`, `::test_a_finished_job_refuses_any_further_change`, `::test_a_step_cannot_start_twice`. **Added by QA:** `tests/review/test_job_transition_matrix.py` (56 cases) drives `advance_job`/`advance_step` over the full matrix against expected tables written as literals in the test, with no import of `JOB_TRANSITIONS`/`STEP_TRANSITIONS` | `uv run pytest tests/review/test_jobs.py tests/review/test_job_transition_matrix.py -q` | PASS |

**Tautology check (AC4).** The developer's matrix tests use the imported `JOB_TRANSITIONS` as their oracle, which alone would be
circular. The two `..._is_the_planned_one` tests pin that table to a literal, so together they were sound. QA still added an
independent literal-oracle matrix so one test proves AC4 without importing the table. M1 below shows it catches a widened table.

## Threats (T1–T9)

| Threat | Proving test(s) | Result |
|---|---|---|
| T1 cross-site / remote | `test_reviews_api.py::test_a_cross_site_start_is_refused_and_starts_nothing` (missing header, foreign and `null` Origin), `::test_a_cross_site_cancel_is_refused_and_the_review_keeps_running`, `::test_another_computer_can_neither_start_read_nor_cancel`, `::test_the_own_origin_may_start_a_review` | PASS |
| T2 orphaned process / working copy | `test_process_cancel.py::test_cancelling_the_awaiting_task_kills_the_child_and_grandchild`; `test_reviews_api.py::test_cancelling_a_deep_review_mid_explore_removes_its_working_copy` | PASS (Windows only locally) |
| T3 illegal state change | AC4 tests above; the cancel-twice and race tests | PASS |
| T4 unbounded memory | `test_jobs.py::test_one_more_job_than_the_cap_while_all_are_active_is_refused`, `::test_at_the_cap_the_oldest_finished_job_is_evicted_never_an_active_one`, `::test_a_finished_job_is_found_until_its_ttl_then_not_found`, `::test_expired_jobs_are_swept_before_the_cap_is_checked`; `test_job_runner.py::test_no_more_jobs_run_at_once_than_the_cap` | PASS |
| T5 crash / leftover task | `test_job_runner.py::test_shutdown_cancels_every_job_and_leaves_no_task_behind`; `test_reviews_api.py::test_stopping_the_runner_cancels_a_running_review_and_removes_its_working_copy`; AC3 tests | PASS |
| T6 leak through error text | `test_job_runner.py::test_an_error_text_never_reaches_the_job_or_the_log`; `test_jobs.py::test_a_failure_never_copies_the_error_text` | PASS |
| T7 duplicate jobs | `test_jobs.py::test_owner_and_repo_case_and_host_variants_share_one_key`; `test_job_runner.py::test_two_starts_at_once_for_one_pr_make_one_job` | PASS |
| T8 key in views / wrong log id | `test_jobs.py::test_the_job_and_its_view_hold_no_key_field`; `test_job_runner.py::test_a_job_logs_under_its_own_id_not_the_callers` | PASS |
| T9 id probing / caching | `test_reviews_api.py::test_malformed_unknown_and_expired_ids_get_the_same_404`, `::test_every_reviews_response_is_no_store` | PASS |

## Mutation spot-check

`src/pr_evidence_reviewer/review/jobs.py` is untracked, so it was backed up and restored by copy (`cmp` identical afterwards). Scope: `uv run pytest tests/review tests/test_reviews_api.py -q`.

| Mutation | Result | Tests that failed |
|---|---|---|
| M1: add `("succeeded", "running")` to `JOB_TRANSITIONS` | **Killed** (3 failed, 474 passed) | `test_job_transition_matrix.py::test_job_transition_matches_the_literal_table[succeeded-running]`, `test_jobs.py::test_the_job_table_is_the_planned_one`, `test_jobs.py::test_a_terminal_job_status_is_final[succeeded]` |
| M2: drop `.casefold()` in `job_dedupe_key` | **Killed** (4 failed, 473 passed) | `test_jobs.py::test_owner_and_repo_case_and_host_variants_share_one_key`, `test_jobs.py::test_a_second_active_job_for_the_same_pr_is_refused_with_the_first_id`, `test_job_runner.py::test_two_starts_at_once_for_one_pr_make_one_job`, `test_reviews_api.py::test_a_second_review_of_the_same_pull_request_is_a_409_with_the_first_id` |

## Demo (API transcript, not published)

- `specs/background-jobs/demo/background-jobs.gif` (21 s, 2.9 MB, 1280 px, 10 fps)
- `specs/background-jobs/demo/background-jobs.webm`
- Source: `web/e2e/background-jobs.spec.ts` + `web/e2e/fixtures/background_jobs_demo.py` (real `create_app` + uvicorn on a free
  127.0.0.1 port; fake GitHub over a mock transport, fake archive, slow fake provider; no real provider or GitHub call).
- Recorded with `PR_DEMO=1 npx playwright test e2e/background-jobs.spec.ts --config playwright.demo.config.ts`, encoded with
  `to_gif.py --from-report`. All 3 tests passed in the recorded run.
- Frames inspected: POST → 202 + id + `Location`; GET polls showing `fetch_pr done / extract_claims running` →
  `assess_claims running 0/2` → `succeeded, report: present`; second POST → 409 `review_in_progress` with the same `job_id`;
  DELETE → `cancelled` (later steps `skipped`); GET of an all-zero id → 404 `review_not_found`; POST with
  `Origin: https://evil.example` → 403 `cross_site_refused`. Only fixture data (`acme/shop#7`, random job ids) is shown: no key,
  local path or real PR text.

## Gaps

- POSIX process-group cancel (`test_process_cancel.py` on Linux/macOS) and POSIX permission tests were not run here; CI only.
- The `KeyboardInterrupt` / `BaseException` branch of the job runner has no dedicated test.
- AC3 (a failure becomes a report) is proven by the unit and API tests but is not shown in the demo GIF.
- Over HTTP, the demo cancels a job during `extract_claims`. Cancelling during deep-review explore is covered only in
  `test_reviews_api.py` (TestClient), not against a live server.
- The live provider suites (`PREV_LIVE_*`) were skipped, as they are by design.
- The Playwright suite was run only for the new spec, not the whole `web/e2e` suite. `web/` is unchanged apart from the two new e2e files.

## Lead re-run after the audit fixes (2026-12-01 05:11)
The QA gate above ran before the audit fixes (job_runner F1 and the router id/extra-field checks), so the Lead re-ran the gate on the final tree:
- `uv run pytest -q` → 2779 passed, 72 skipped
- `ruff check` clean · `black --check` clean · `mypy` → no issues in 72 source files
