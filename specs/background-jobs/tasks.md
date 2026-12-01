# Tasks: Background review jobs with progress (#25)

> **Phase:** Tasks · **Status:** draft · **Date:** 2026-12-01 · Architect (overnight run)
> Write the failing tests first in each task, then the code. Gate per task: `uv run pytest <touched tests> -q`,
> then `uv run ruff check . && uv run black --check . && uv run mypy`. Read `plan.md` Summary plus the cited
> sections. No real `gh`, `claude`, `codex` or `gemini` call in any test: fakes only. Disk tests use `tmp_path`.
> POSIX-only assertions run in CI; say so rather than claiming them locally. Order: 1 ∥ 2 → 3 → 4 → 5.
> T1–T5 (threat-model.md, High) must ship; each threat's proving test is named in the task that owns it.

- [x] 1. [P] Job domain: state machines, store, errors.
  - [x] `review/jobs.py`: `JobStatus`/`StepName`/`StepStatus` Literals, `JOB_TRANSITIONS`/`STEP_TRANSITIONS`
        frozensets, `advance_job`/`advance_step` raising `InvalidTransitionError`, `Job`, `JobStore` (casefolded
        ref key, `active_by_key`, lazy TTL sweep, finished-only eviction, cap), frozen read models, `FAILURE_REASONS`.
  - [x] `errors.py`: `ReviewNotFoundError` 404, `ReviewJobsFullError` 429, `ReviewInProgressError` 409 (+`job_id`).
  - [x] `tests/review/test_jobs.py`: every pair of both tables, allowed ⇔ in table (AC4, T3); terminal is final;
        owner/repo case variants share a key (T7); cap+1 with all active → `ReviewJobsFullError`, a finished job
        is evicted instead of an active one, expired → not found (T4) via a fake clock; the view has no key field (T8).
  - Done: tests green, gate clean. Files: those three only.

  @implementer · FR2, FR4, FR6 · AC4 · plan: State machines, Dedupe, Bounds and expiry, Error mapping, API shapes

- [x] 2. [P] Extract the shared pipeline and add the evidence-ready hook.
  - [x] `review/pipeline.py`: `ReviewServices`, `resolve_review_providers`, `extract_claims`, `run_review`,
        `ReviewPipeline` Protocol, `ServicePipeline` (deep `review()` holds `services.deep_reviews`, waiting).
  - [x] `review/standard.py`, `review/deep.py`: optional `on_evidence_ready` keyword on `run()`, called once
        after the packet is built (incl. the diff-only fallback), before the model call.
  - [x] `api/claims.py`, `api/verdicts.py` call the pipeline; behaviour, codes and deep 429 unchanged.
  - [x] `tests/review/test_pipeline.py`: hook called once per path; deep `ServicePipeline` waits for a held slot.
  - Done: new tests green **and** `tests/test_claims_api.py`, `tests/test_verdicts_api.py`, `tests/review/`
    pass unmodified. Files: those listed.

  @implementer · FR1, FR2 · AC1 · plan: How the job runs the pipeline, Module layout, Concurrency model

- [x] 3. `JobManager`: runner, cancellation, failures, shutdown.
  - [x] `review/job_runner.py`: `JobManager` with injected clock/id/limits, `asyncio.Lock` around every
        transition and start's check+insert, `running_slots` semaphore, strong task refs + done_callback,
        `try/except BaseException`, single `task.cancel()` behind `cancel_requested` then `asyncio.wait` (no
        `wait_for`), `review_context(job.id)`, `FAILURE_REASONS` mapping, type-name-only logs, `shutdown()`.
  - [x] `tests/review/job_fakes.py` (event-gated fake pipeline) and `tests/review/test_job_runner.py`:
        happy path step progression and counts, no-claims skips (AC1); queued and running cancel, double cancel →
        pipeline sees one `CancelledError` (T2); finish/cancel interleaved both ways → one terminal state (T3);
        running never exceeds the cap (T4); a step raising → `failed` + fixed reason while a concurrent job
        succeeds (AC3, T5); an error holding a path, PR text and a `sk-…` key shape → absent from view and
        `caplog` (T6); two concurrent starts → one job, 409 id (T7); log `review_id == job.id` (T8); shutdown
        cancels all (T5).
  - [x] `tests/llm/test_process_cancel.py`: real `AsyncProcessRunner`, Python child that spawns a grandchild;
        cancel the awaiting task → both pids gone (Windows locally; POSIX in CI) (T2).
  - Done: tests green, gate clean.

  @implementer · FR3, FR4, FR5, FR6, FR7 · AC2, AC3, AC4 · plan: Concurrency model, Cancellation, Error mapping, Dedupe, Test seams

- [x] 4. Router, guards, no-store, settings, app wiring, README.
  - [x] `api/guards.py`: configurable refusal message (factories); `REVIEWS_CROSS_SITE`; keys behaviour unchanged.
  - [x] `api/keys.py`: `install_no_store(app, prefixes)` covering `/api/keys` and `/api/reviews`.
  - [x] `api/reviews.py`: `POST` (202 + `Location`, 409 `ReviewConflictResponse`, 429), `GET`, `DELETE`;
        guards as dependencies; identical 404. `config.py`: four `review_jobs_*` settings. `api/app.py`: build
        `JobManager` in the lifespan, `await shutdown()` on exit, include router. `README.md`: in-memory jobs, T10/T11.
  - [x] `tests/test_reviews_api.py`: start → poll → succeeded with report (AC1); DELETE running → cancelled,
        DELETE twice → same body, DELETE finished → final status (AC2, T3); same PR twice → 409 + id (AC2);
        failing fetch → `failed`, server still answers (AC3); missing header, foreign/`null` Origin, non-loopback
        peer → 403 and job unchanged (T1); deep job cancelled mid-explore → `worktrees_dir` empty (T2);
        malformed/unknown/expired → byte-identical 404, `no-store` on all (T9); lifespan exit with a running job →
        no leftover task or working copy (T5). Existing keys guard tests unchanged.
  - Done: tests green, full `uv run pytest -q` green, gate clean.

  @implementer · FR1–FR3, FR6, FR7 · AC1–AC3 · plan: API shapes, Cancellation, Bounds and expiry, Module layout, Threat coverage

- [x] 5. Verify, demo, gate.
  - [x] Map AC1–AC4 and T1–T9 to passing tests by name; run the full gate (`uv run pytest -q`, ruff, black,
        mypy; `npm test` and `npm run -s typecheck` in `web/` to prove no UI regression).
  - [x] Live check against `prev serve` with fakes or a public PR: start, poll to `succeeded`, start twice (409),
        cancel a running job, unknown id (404), cross-site attempt (403).
  - [x] Demo GIF: an API transcript of that session per `~/.claude/skills/pr-demo/SKILL.md` (non-UI change).
  - [x] Write `specs/background-jobs/verification.md`: AC → test → result, threat → test → result, gate output.

  @qa · AC1–AC4 · plan: Threat coverage, API shapes, Test seams
