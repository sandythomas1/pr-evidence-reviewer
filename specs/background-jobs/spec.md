# Spec: Background review jobs with progress (#25)

Status: approved (Lead, overnight run 2026-12-01) · Depends on #18 (assess claims). Stacked on #59 (the tip of the
#54 → #59 stack), so it builds on the standard and deep review paths, the key store and structured logging.

## Goal
A full review (fetch the PR, extract claims, gather evidence, assess the claims) takes minutes. Run it as a
background job that the client starts, polls and can cancel, instead of holding one HTTP request open.

## Today
The web app calls `POST /api/snapshots`, `POST /api/claims` and `POST /api/verdicts` one after another, and
each holds its request open. There is no `/api/reviews`. Those endpoints stay as they are: this feature adds
new endpoints and changes no existing contract.

## Functional requirements
- FR1 **Start.** `POST /api/reviews` takes what a review needs today (the PR reference, provider, model and mode,
  `standard` or `deep`, with the same validation as the existing endpoints). It returns `202` with a job id
  and the job's first status. The job id is random and unguessable.
- FR2 **Status.** `GET /api/reviews/{id}` returns the job's status (`queued`, `running`, `succeeded`, `failed`,
  `cancelled`). It also gives progress for each step (fetch PR, extract claims, gather evidence, assess claims),
  each `pending`, `running`, `done`, `failed` or `skipped`, with counts where they exist (e.g. claims assessed
  3 of 7). When the job succeeds, the response carries the same report the existing endpoints produce. An
  unknown id is a 404 that reveals nothing about other jobs.
- FR3 **Cancel.** `DELETE /api/reviews/{id}` (or `POST …/cancel`; the plan picks one) cancels a queued or running
  job. A running provider CLI and its whole process tree are stopped (reuse the existing process-tree kill),
  and deep review's working copy is cleaned up. Cancelling a finished job is a no-op that reports its final
  status.
- FR4 **One job per PR head.** While a job for the same PR at the same head commit is queued or running, a
  second start returns `409` with the existing job's id instead of starting another. (The plan decides how
  to dedupe before the head commit is known.)
- FR5 **Failures are reported, not crashes.** Any exception in a job ends it as `failed`. The failed step and a
  fixed, user-facing reason are kept, with no stack trace, no PR text and no secret. Per-claim provider
  failures keep #18's behaviour: those claims show "Analysis failed" and the job still succeeds. The server
  stays up, and other jobs are unaffected.
- FR6 **Bounded.** There's a cap on concurrent running jobs (others wait as `queued`) and a cap on stored
  jobs. Finished jobs expire after a set time. Jobs live in memory: a server restart forgets them. That's
  fine for this local, single-user app and is stated in the README.
- FR7 **Same guards as the other write endpoints.** Start and cancel go through the existing same-origin and
  local-only guards (`api/guards.py`), and every log line carries the job's review id (#9).

## Acceptance criteria (from #25)
- AC1 `POST /api/reviews` returns a job id; `GET /api/reviews/{id}` returns status and per-step progress.
- AC2 Cancellation; one job per PR head at a time.
- AC3 Failures become a reported analysis failure, not a crash.
- AC4 Tests for state transitions: every allowed transition, and every disallowed one refused.

## Out of scope
- **The web UI.** The web app keeps its current flow. A follow-up issue switches it to jobs with a progress
  view (L1 scope decision, reversible).
- Persistent jobs across restarts, multi-process workers, and queues such as Redis or Celery (YAGNI for a local,
  single-user tool).

## Non-negotiables (constitution)
Never execute PR code. PR text is untrusted. Agent mode stays read-only. No secrets in logs or in job errors.
