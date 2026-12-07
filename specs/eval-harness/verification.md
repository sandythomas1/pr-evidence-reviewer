# Verification: eval-harness (#29)

QA run 2026-12-07 on `feature/29-eval-harness` (base `de4a766`, uncommitted implementation). All data is synthetic
(`acme/...` cases from `tests/evaluation/builders.py`); no real provider or GitHub was called.

| AC | Test(s) that prove it | Command | Result | Evidence |
|---|---|---|---|---|
| AC1 Case format under `evals/public/` and the gitignored `evals/private/` | `tests/evaluation/test_cases.py`, `tests/evaluation/test_case_sets.py` (strict schema, file names, split membership); `tests/test_gitignore.py` (6 paths); e2e `web/e2e/eval-harness.spec.ts` "AC1 · case format…" | `uv run pytest -q tests/evaluation tests/test_gitignore.py`; `npx playwright test e2e/eval-harness.spec.ts` (from `web/`) | PASS | Valid public set exits 0 and writes `…-claude_code-standard-tuning.{md,json}` under `evals/public/results/`; a case with an extra field exits 2 with `case file py-uploader-11.json: reviewer_mood (extra_forbidden)` and writes nothing; `git check-ignore --no-index evals/private/cases/x.json` exit 0, `evals/public/cases/x.json` exit 1. Demo frame: AC1 transcript. |
| AC2 Tuning cases kept separate from held-out cases | `tests/evaluation/test_case_sets.py` (split checks, both directions); `tests/evaluation/test_eval_cli.py::test_heldout_runs_only_heldout_cases`; `tests/evaluation/test_report.py` (file stem + `split` field); e2e "AC2 · tuning by default…" | same as above | PASS | Default run's report: `case_ids ["py-uploader-11","ts-web-12"]`, `split: tuning`; `--split heldout`: `["go-api-13"]`, `split: heldout`, stem `-standard-heldout`; a case whose `split` disagrees with `split.json` exits 2 ("the case's split disagrees with split.json"), no results folder. Demo frame: AC2 transcript. |
| AC3 `prev eval` writes a metrics report per provider and mode (agreement, false reassurance, unsupported caught, review time; standard vs deep) | `tests/evaluation/test_metrics.py`, `tests/evaluation/test_runner.py`, `tests/evaluation/test_report.py`, `tests/evaluation/test_eval_cli.py::test_both_modes_write_side_by_side_results`; e2e "AC3 · --mode both…" | same as above | PASS | `--mode both` writes `…-claude_code-both-tuning.{md,json}`; numbers match the scripted provider exactly: standard agreement 3/4, false reassurance 1/3, unsupported caught 2/3; deep 4/4, 0/3, 3/3; review time median >= 0.2 s (fake pauses 0.2 s per call), 2 cases, 4 per-claim rows per mode; Markdown has `| Metric | standard | deep |`. Demo frame: AC3 transcript. |
| AC4 No private case content written outside `evals/private/` | `tests/evaluation/test_boundary.py`; `tests/evaluation/test_eval_cli.py::test_private_case_content_never_leaves_evals_private`, `::test_a_custom_dir_writes_private_results_only`, `::test_a_private_run_keeps_temp_files_inside_evals_private`, `::test_an_unexpected_private_failure_prints_only_the_error_class`; e2e "AC4 · a private run leaves no private content…" | same as above | PASS | A random per-run marker in the private case's repo, title and quotes goes through the real `GitHubClient`, review path and JSON log handler (`--cases private --mode both`): absent from stdout and all 12 stderr log lines; 0 of the files outside `evals/private/` hold it (positive control: 6 hits inside); `evals/public/results/` absent; report paths under `evals/private/results/`. The marker is never shown in the recording. Demo frame: AC4 transcript. |

## Gate

| Check | Command | Result |
|---|---|---|
| Python tests | `uv run pytest -q` | 2959 passed, 72 skipped (live/opt-in and Windows-symlink skips) |
| Lint | `uv run ruff check .` | clean |
| Format | `uv run black --check .` | clean (215 files) |
| Types | `uv run mypy` (configured: `packages = ["pr_evidence_reviewer"]`) | clean (80 files); driver `web/e2e/fixtures/eval_harness_demo.py` also clean |
| Web lint | `npm --prefix web run lint` | clean |
| Web typecheck | `npm --prefix web run typecheck` | new spec clean; **pre-existing** error `e2e/background-jobs.spec.ts(131,5) TS2532` from `dev` |
| Web format | `npm --prefix web run format:check` | new files clean; **pre-existing** warning on `e2e/background-jobs.spec.ts` from `dev` |
| e2e (this feature) | `npx playwright test e2e/eval-harness.spec.ts` | 4 passed |
| e2e (all) | `npx playwright test` | 32 passed |

## Demo

`specs/eval-harness/demo/eval-harness.gif` (24 s, 3.9 MB, AC1–AC4) and `eval-harness.webm`, recorded with
`PR_DEMO=1 npx playwright test e2e/eval-harness.spec.ts --config playwright.demo.config.ts` and encoded with the
pr-demo `to_gif.py`. Frames checked for AC1, AC2, AC3 and AC4: captions match, outcomes on screen, only synthetic
data, private marker not visible.

## Re-verification after security fix round 1 and F9 (Lead, 03:26)
Full gate on the final code: pytest 2981 passed / 72 skipped; tests/evaluation 196 passed after F9; ruff, black, mypy clean; web lint clean; all Playwright specs 32/32. Demo re-recorded on this code (4 tests passed), frames checked: AC3 shows standard vs deep side by side with the expected numbers; AC4 shows only private report paths and aggregate numbers, no case text.
