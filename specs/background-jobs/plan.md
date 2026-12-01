# Plan: Background review jobs with progress (#25)

> **Phase:** Plan · **Status:** draft · **Date:** 2026-12-01 · Architect (overnight run)
> The *how* for `spec.md` (FR1–FR7, AC1–AC4), with `threat-model.md` T1–T9 folded in (cited by ID). T1–T5
> are High and must ship. No new dependency. No existing endpoint contract changes.
> Open decisions: none at L2. Every choice below is a reversible L1, listed in "L1 decisions".

## Summary
`DELETE`-cancellable jobs: `POST /api/reviews` resolves the provider(s) up front (same 422/503 rules as
today), registers a job in an in-memory store and starts one `asyncio` task that runs the existing pipeline:
fetch snapshot → extract claims → standard or deep review (gather evidence, then assess). A semaphore caps
running jobs; the rest wait as `queued`. `GET` returns a frozen view of the job with per-step progress and,
on success, the same report the existing endpoints produce. Cancel calls `task.cancel()` once: the
`CancelledError` reaches the provider's `await`, where `llm/process.py` already kills the whole process tree,
and deep review's `working_tree` `finally` removes the working copy. The job domain (state machines, store,
runner) is framework-free and takes an injected clock, id factory and pipeline, so the AC4 tests need no
network, CLI or HTTP.

## Module layout
| File | Role | New/changed |
|---|---|---|
| `review/jobs.py` | Framework-free domain: `JobStatus`, `StepName`, `StepStatus` Literals; the two transition tables and `advance_job()` / `advance_step()`; the mutable `Job` record; `JobStore` (bounds, expiry, dedupe index); frozen pydantic read models (see API shapes); `FAILURE_REASONS`. | new |
| `review/job_runner.py` | `JobManager`: start, get, cancel, shutdown, the lock, the running-jobs semaphore, one task per job, error mapping, log lines. Depends on `jobs.py` and the `ReviewPipeline` Protocol only. | new |
| `review/pipeline.py` | `ReviewServices` (frozen dataclass of what `app.state` holds), `resolve_review_providers()`, `extract_claims()`, `run_review()` (picks `StandardReview`/`DeepReview`), and `ServicePipeline`, the real `ReviewPipeline`. | new |
| `review/standard.py`, `review/deep.py` | `run()` gains one keyword: `on_evidence_ready: Callable[[], None] | None = None`. | small change |
| `api/claims.py`, `api/verdicts.py` | Call `review/pipeline.py` instead of building `ClaimExtractor`/`StandardReview`/`DeepReview` inline. Responses, codes and the deep 429 stay identical. | refactor |
| `api/reviews.py` | Router: start, status, cancel. HTTP only: guard, parse, map domain errors to responses. | new |
| `api/guards.py` | The refusal message becomes configurable (T1): `local_write_guard(message)` / `local_peer_guard(message)` factories; `require_local_write` / `require_local_peer` keep their behaviour and the keys text. Reviews use `REVIEWS_CROSS_SITE`. | small change |
| `api/keys.py` | `install_no_store(app, prefixes)`: the existing middleware, applied to `/api/keys` and `/api/reviews` (T9). | small change |
| `api/app.py`, `config.py`, `errors.py` | Build `JobManager` in the lifespan, `await jobs.shutdown()` on exit (T5); four new `Settings` fields; three new `ReviewerError`s. | small change |
| `README.md` | "Review jobs live in memory; restarting the runner forgets them" (FR6). | doc |

Dependency direction: `api/reviews.py` → `review/job_runner.py` → `review/jobs.py`; `review/pipeline.py` →
`review/standard|deep|claim_extraction`, `llm/selection`. `review/*` never imports FastAPI.

## State machines (AC4, T3)
**Job status.** Terminal: `succeeded`, `failed`, `cancelled`. Terminal states are final.
| From \ to | queued | running | succeeded | failed | cancelled |
|---|---|---|---|---|---|
| (new) | **create** | – | – | – | – |
| queued | refused | **slot acquired** | refused | refused | **cancel** |
| running | refused | refused | **pipeline returned** | **exception** | **cancel** |
| succeeded / failed / cancelled | refused | refused | refused | refused | refused |

- `queued → failed` is refused: nothing runs while queued, so only cancellation ends a queued job
  (shutdown cancels queued jobs → `cancelled`). Self-transitions are refused.
- A refused transition raises `InvalidTransitionError` (a domain programming error, never shown; the
  runner's catch-all would surface it as `internal_error`).
- **One transition function** (`advance_job`) over one table, and every call to it from `JobManager` runs
  under `JobManager._lock` (`asyncio.Lock`, T3). The finishing transition and cancel's check therefore can't
  interleave: whichever takes the lock first wins, and the other sees a terminal state.
- **Cancel on a terminal job isn't a transition:** `cancel` returns the view unchanged (FR3). Tests still
  assert the table refuses `terminal → cancelled`.

**Step status** (`fetch_pr`, `extract_claims`, `gather_evidence`, `assess_claims`, in that fixed order).
| From \ to | pending | running | done | failed | skipped |
|---|---|---|---|---|---|
| pending | refused | **start** | refused | refused | **skip** |
| running | refused | refused | **finish** | **job fails here** | **job cancelled here** |
| done / failed / skipped | refused | refused | refused | refused | refused |

- Job fails: the running step → `failed`, later steps → `skipped`. Cancel: the running step and later
  steps → `skipped` (a cancelled step didn't fail). No claims: the last two steps → `skipped`, job `succeeded`.
- Both tables are `frozenset[tuple[from, to]]` constants, so tests iterate every pair (6×5 jobs incl. "new",
  5×5 steps) and assert allowed ⇔ in table.

## How the job runs the pipeline
**Extracted shared code (`review/pipeline.py`).** `api/claims.py` and `api/verdicts.py` mix HTTP and pipeline
today (read `request.app.state`, resolve the provider, build the extractor/review and call it). Extract:
- `ReviewServices(snapshot_source, providers, checkouts, packets, settings, deep_reviews)` and
  `review_services(app)` (in `api/reviews.py`, the only reader of `app.state` for it).
- `resolve_review_providers(providers, provider_id, mode) -> ReviewProviders(extractor, assessor)`: standard →
  one `resolve_provider` result for both; deep → `resolve_provider` for extraction and `resolve_deep_provider`
  for assessment (what the web flow's two calls do today, so validation is identical).
- `extract_claims(provider, snapshot) -> ClaimSet`; `run_review(services, mode, assessor, snapshot, claims, *,
  on_evidence_ready=None) -> VerdictSet`. Neither takes the deep slot: the endpoint keeps its refuse-if-busy
  429, and a job *waits* (Concurrency).
- The refactored endpoints' existing tests must pass unchanged; that is the refactor's gate.

**`ReviewPipeline` Protocol** (what the runner sees; `ServicePipeline` binds one job's services, ref, mode and
resolved providers. Providers read keys from the `KeyStore` at call time; the job record holds no key, T8):
```
fetch() -> PullRequestSnapshot
extract(snapshot) -> ClaimSet
review(snapshot, claims, on_evidence_ready) -> VerdictSet   # deep: holds services.deep_reviews (waits)
```
**Runner body** (inside `review_context(job.id)` and `async with running_slots`): `queued → running`; fetch →
`job.head_sha`; extract (`total = len(claims)`); no claims → skip the last two steps, report verdicts are
`VerdictSet(head_sha, [], notes=[NO_CLAIMS_NOTE])`; else `gather_evidence` running → `on_evidence_ready`
marks it done and `assess_claims` running; when `review()` returns, any step still running finishes (covers
paths that never call the hook, e.g. deep review's "couldn't run" result, which is a reported gap, not a
failure); `assess_claims.done = total`.
- The job fetches the snapshot **once** and assesses claims extracted from it, so `ensure_grounded` (a guard
  against stale browser state) isn't called.
- Per-claim provider failures stay in the `VerdictSet` as "Analysis failed" (#18): the job succeeds (FR5).
- Counts are honest, not smooth: both modes make **one** model call for all claims, so `assess_claims` goes
  `0/N → N/N` in one step.

**Report on success:** `ReviewReport{snapshot, claims: ClaimSet, verdicts: VerdictSet}`, the union of
`ClaimsResponse` and `VerdictsResponse`. Only the final report is stored, no intermediate packets (T4).

## Concurrency model
- One event loop, one `asyncio.Task` per job. **The store keeps a strong reference to every task** until the
  job is evicted (T5). A `done_callback` retrieves the task's result and logs (type name only) any exception
  that escaped the runner, so nothing is "never retrieved".
- `running_slots = asyncio.Semaphore(settings.review_jobs_max_running)` (default **2**, T4). A job is `queued`
  until it holds a slot.
- **A deep job holds `app.state.deep_reviews`** (the existing one-at-a-time slot) around `review()` (T2/T7 of
  #23). It waits for it; `/api/verdicts` deep keeps refusing with 429 while a job holds it. While waiting the
  job is `running` with `gather_evidence` still `pending`.
- **Provider CLIs run as asyncio subprocesses** (`AsyncProcessRunner`, `create_subprocess_exec`), not threads.
  Status checks, packet building, saving and citation reads already run in `asyncio.to_thread`; unchanged.
- `JobManager` is built in the lifespan (asyncio primitives belong to the running loop). Lifespan exit:
  `await jobs.shutdown()` cancels every active task once and waits for all of them (bounded by
  `review_jobs_cancel_wait_seconds`) so CLI trees die and working copies go (T5).

## Cancellation (FR3, T2)
- **Endpoint: `DELETE /api/reviews/{id}`** → 200 `ReviewJobView`. The job stays readable until it expires.
- `JobManager.cancel(id)`, under the lock: unknown/expired → `ReviewNotFoundError`; terminal → return its view;
  `cancel_requested` already set → don't cancel again; otherwise set `cancel_requested` and call
  `task.cancel()` **exactly once**. Then, outside the lock, `await asyncio.wait({task}, timeout=cancel_wait)`
  and return the view. `asyncio.wait` never cancels the task (unlike `wait_for`, which is banned here), so a
  client disconnect or timeout can't send a second cancel into the kill or the cleanup.
- The reported state is `cancelled` only once the task has ended (the runner applies the transition). If
  teardown overruns `cancel_wait` (default **15 s**; `TREE_KILL_TIMEOUT_SECONDS` is 10) the view is `running`
  with `cancel_requested: true` and the client polls. A second DELETE returns the same view without a cancel.
- The runner wraps its body in `try/except BaseException` (T5): `CancelledError` → `cancelled` (+ step skips),
  log, **re-raise**, so `async with` releases the semaphore and the deep slot. Any `Exception` → `failed`.
  Other `BaseException`s (`KeyboardInterrupt`, `SystemExit`) → `failed` with `internal_error`, then re-raise.
- **What stops:** a queued job's cancel lands in `semaphore.acquire()`. A running CLI's lands in
  `_communicate`'s `except BaseException` → `_kill` → `taskkill /F /T` (Windows) / `killpg` (POSIX), plus deep
  review's kill-on-close Job Object. `working_tree`'s `finally` removes the copy via `_settle`; the checkout
  lease is released in `CheckoutCache.lease`'s `finally`. No new kill code is written.
- Known gap: a cancelled `asyncio.to_thread` call (packet building) runs to completion in its worker thread.
  It holds no process and writes nothing the review needs; its result is dropped.

## Dedupe: one job per PR head (FR4, T7)
- The head SHA is unknown until the fetch, and `POST` answers synchronously. **Key on the PR ref:**
  `(owner.casefold(), repo.casefold(), number)`, from `parse_pull_request_url` (so URL host/case variants
  collapse). While a job with that key is `queued` or `running`, a second start → **409** with its id,
  whatever its mode or head. Check and insert happen under the lock (T3), so two concurrent starts make one job.
- Stricter than "same head": a start after a force-push waits for, or cancels, the old job. It never lets two
  jobs run for one head. Rejected: fetching inside `POST` (seconds of blocking, which this feature removes)
  and detecting the duplicate after `202` (the second job would need a confusing end state). `head_sha` is on
  the view once known. A finished job frees the key, so a new head after finish starts a new job.
- `JobStore.active_by_key: dict[key, job_id]`; entries leave when the job reaches a terminal state.

## Bounds and expiry (FR6, T4)
New `Settings` fields, following the `deep_review_*` precedent: `review_jobs_max_running=2`,
`review_jobs_max_stored=50`, `review_jobs_ttl=timedelta(hours=1)`, `review_jobs_cancel_wait_seconds=15.0`.
- **TTL sweep on access:** every store call (start, get, cancel) first drops finished jobs whose
  `finished_at + ttl <= clock()`. No timer task. Active jobs never expire. An expired id is the standard 404.
- **Hard cap:** on create, after the sweep, if the store holds `max_stored` jobs, evict the oldest *finished*
  job; never a queued or running one. If every stored job is active → **429** `review_jobs_full` ("Too many
  reviews are waiting. Wait for one to finish, or cancel one, then try again.").
- Jobs live in memory; a restart forgets them (README).

## Error mapping (FR5, T6)
- **Before 202** (synchronous, as today): bad URL 422, unknown provider 422, deep-unsupported 422, provider
  unavailable 503, through the existing error envelope.
- **Inside the job:** the running step → `failed`, the job → `failed`, `job.error = JobError(step, code,
  message)` with `(code, message)` **only** from the fixed `FAILURE_REASONS: dict[str, str]` in `jobs.py`,
  keyed by `ReviewerError.code`: `github_auth`, `github_not_found`, `github_rate_limited`,
  `github_unavailable`, `checkout_unavailable`, `repository_too_large`, `llm_unavailable`, `llm_timeout`,
  `llm_invalid_output`, `llm_failed`. Anything else (unmapped code, non-`ReviewerError`) → `internal_error` /
  "Something went wrong in the reviewer. Try again." `str(error)`, `error.message`, `__cause__` and
  `error.args` are never copied into the job. (Stricter than T6's "plus `ReviewerError.message`": some
  messages embed provider status detail.)
- **Logging (T6):** `logger.warning("Review job failed", extra={"step": ..., "reason": code, "error":
  type(error).__name__})`. Never `exc_info`, never `logger.exception`, never the message.
- The task boundary is the catch-all: the server stays up and other jobs are untouched (T5).

## API shapes (pydantic, frozen)
```
ReviewStartRequest   pr_url: str (1..MAX_URL_LENGTH) · provider: ProviderChoice = None · mode: ReviewMode = "standard"
ReviewStepView       name: StepName · status: StepStatus · done: int | None · total: int | None
ReviewJobError       step: StepName · code: str · message: str
ReviewReport         snapshot: PullRequestSnapshot · claims: ClaimSet · verdicts: VerdictSet
ReviewJobView        id · status: JobStatus · mode · provider: str (id) · pr: PullRequestRef ·
                     head_sha: str | None · steps: list[ReviewStepView] (4, fixed order) ·
                     cancel_requested: bool · error: ReviewJobError | None · report: ReviewReport | None ·
                     created_at · started_at | None · finished_at | None · expires_at | None
ReviewConflictResponse(ErrorResponse) + job_id: str
```
| Route | Guard (T1) | Success | Errors |
|---|---|---|---|
| `POST /api/reviews` | local write, reviews message | **202** `ReviewJobView` + `Location` | 403, 409 `review_in_progress` (`ReviewConflictResponse`), 422, 429 `review_jobs_full`, 503 |
| `GET /api/reviews/{id}` | local peer, reviews message | 200 `ReviewJobView` | 403, 404 `review_not_found` |
| `DELETE /api/reviews/{id}` | local write, reviews message | 200 `ReviewJobView` | 403, 404 |
- Guards run as route dependencies before any body parsing or store access, so a refused request changes no job (T1).
- **Job id (T9):** `secrets.token_hex(16)` (128 bits), server-generated. The path parameter has no pattern:
  malformed, unknown and expired ids all get the **byte-identical** 404 "That review wasn't found. It may have
  expired." Every `/api/reviews` response, errors included, is `Cache-Control: no-store`.
- **Log context (T8, FR7):** the task runs inside `review_context(job.id)`; a client's `X-Review-Id` never
  reaches the job. The job id is valid review-id syntax (32 hex chars). Logs never include the PR URL, title or body.
- New errors (`errors.py`): `ReviewNotFoundError` 404, `ReviewJobsFullError` 429, `ReviewInProgressError` 409
  (carries `job_id`; the router turns it into `ReviewConflictResponse`, since the shared envelope stays unchanged).
- T10 (409 reveals an active job's id to a local process that knows the PR URL) and T11 (loopback can't tell OS
  users apart) are accepted Lows; noted in the README's security section.

## Test seams
- `JobManager(*, clock: Callable[[], datetime], new_id: Callable[[], str], max_running, max_stored, ttl,
  cancel_wait)`; `start(ref, mode, provider_id, pipeline: ReviewPipeline) -> ReviewJobView`.
- **Fake pipeline** (`tests/review/job_fakes.py`): each method awaits an `asyncio.Event` the test controls,
  records calls, can raise a chosen exception, or blocks until cancelled and records how many times it saw
  `CancelledError` (T2 "one cancel"). Transition, dedupe, bounds and failure tests run on a real loop with no
  network, CLI or HTTP. **Fake clock** drives expiry; **fake id factory** gives readable ids.
- Transition tables are module constants, so AC4 tests are table-driven over all pairs.
- API tests use `create_app(..., snapshot_source=fake, providers=[fake], archive_source=fake)` like the
  existing API tests. Deep cancel uses a fake `AgentExplorer` that blocks in `explore_structured` inside a
  real `working_tree`. The process-tree test uses the real `AsyncProcessRunner` with a Python child that
  starts a grandchild (Windows: grandchild pid gone after cancel).

## Threat coverage (T1–T9 → design → proving test task)
| ID | Design element | Test in task |
|---|---|---|
| T1 | Guards with a reviews message on POST/DELETE (write) and GET (peer) | 4 |
| T2 | Single `task.cancel()` behind `cancel_requested`; `asyncio.wait`, never `wait_for`; deep slot held | 3 (runner, process tree), 4 (deep API) |
| T3 | One table, `advance_job` under `asyncio.Lock`; terminal final | 1 (tables), 3 (interleavings), 4 (DELETE twice) |
| T4 | Semaphore, hard cap → 429, finished-only eviction, TTL sweep, final report only | 1 (store), 3 (concurrency ≤ cap) |
| T5 | Strong task refs, `except BaseException`, done_callback, lifespan shutdown | 3, 4 (shutdown) |
| T6 | `FAILURE_REASONS` table; type-name-only logs | 3 |
| T7 | Casefolded ref key, check+insert under lock | 1 (key), 3 (concurrent starts) |
| T8 | `review_context(job.id)`; no key in the job | 3 |
| T9 | `token_hex(16)`; identical 404; `no-store` | 4 |

## L1 decisions (reversible)
1. Cancel is `DELETE /api/reviews/{id}` (threat-model preference); the job stays readable afterwards.
2. Dedupe key is the PR ref while active, not ref+head (stricter; see Dedupe).
3. Deep jobs wait for the deep slot; `/api/verdicts` deep keeps refusing with 429.
4. A cancelled step shows `skipped`, not `failed`.
5. The job fetches once and skips `ensure_grounded`.
6. Failure reasons come from a fixed table only, not `ReviewerError.message` (stricter than T6).
7. Defaults: 2 running, 50 stored, 1 h TTL, 15 s cancel wait.

## Risks
- **Refactor regressions** in `/api/claims` and `/api/verdicts`: the existing tests are the unchanged gate;
  logic moves, it isn't rewritten.
- **Debuggability:** type-name-only logs (T6) mean an unexpected job failure needs a local repro to diagnose.
  Accepted for privacy.
- **Teardown time:** taskkill can take up to 10 s, so DELETE can take that long; bounded by `cancel_wait`,
  with `cancel_requested` on overrun.
- **Orphaned worker threads** after cancel (see Cancellation). Harmless now; revisit if packet building grows.
- **Shared deep slot:** a long deep job makes interactive deep reviews 429 for its duration. Intended (#23 T7).
- **Pre-existing:** `/api/snapshots`, `/api/claims`, `/api/verdicts` have no CSRF guard (threat model,
  out of scope). The Lead should file a follow-up issue.
- **Shutdown not awaited** (hard kill): the startup `sweep_stale_trees` removes stale working copies, and the
  Job Object kills deep CLI trees when its handle closes.
