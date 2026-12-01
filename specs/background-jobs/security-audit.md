# Security audit: Background review jobs (#25)

The audit is in two parts, run in parallel while the code was being written. Part 1 covers the job domain, the runner and the pipeline. Part 2 covers the router, the guards and the app wiring. The security-reviewer is read-only, so the Lead saved its returned blocks here.

## Part 1: jobs.py, job_runner.py, pipeline.py, the hooks, and the claims/verdicts refactor

**Verdict: PASS for part 1.** Nothing is Critical or High, and F1 (Medium) is to be fixed before ship.

Evidence: 141 in-scope tests passed on Windows, including the grandchild-kill test. `git status --porcelain` was unchanged before and after the audit.

### Findings

**F1 · MEDIUM · `job_runner.py` (start/cancel/_on_task_done)**
A job cancelled before its task's first step stays "queued" forever.
- `task.cancel()` landing before the coroutine first runs means `_run` never runs. `_on_task_done` returns because `task.cancelled()` is true.
- The job then keeps its dedupe key, so every later start for that PR gets 409. It also keeps its store slot, so enough of these eventually give a permanent 429.
- This was reproduced directly with start then cancel and no yield between them.
- No HTTP path reaches it today, because the POST response yields first. So the bug is latent, but nothing guarantees the job ever reaches a final state.
- The same gap applies if `_settle` raises.
- Fix: the done callback applies a fallback transition for any job that isn't finished, then releases it. Add a regression test.

**F2 · LOW · tests**
T2 is missing its job-level proving test: a deep job cancelled mid-explore should leave the process killed and `worktrees_dir` empty, tested through JobManager. The code path looks right; only the proof is missing.

**F3 · LOW (suspected) · `job_runner.py` shutdown with `llm/process.py`**
At shutdown, teardown can outlast `cancel_wait`, and `asyncio.run` then cancels the task a second time. This is mitigated by KillOnCloseJob, synchronous `killpg`, and the stale-worktree sweep. Fix: document it as accepted, or log how many tasks are still pending after the wait.

**F4 · LOW · `pipeline.py` with `job_runner.py`**
A deep job holds a running slot while it waits for the deep slot, so two deep jobs can starve standard jobs. This is bounded and affects availability only. Fix: document it, or take the deep slot first.

**F5 · LOW · `jobs.py`**
When the store is full, the oldest finished report can be evicted before its TTL. This matches the threat model, and the risk is accepted under T10/T11. No change needed.

**F6 · LOW · tests**
Some failure-reason tests compare against the code's own `FAILURE_REASONS`, and one never asserts that the leaky text is absent. Cap+1 → 429 is tested only at the store level. Fix: assert the absence, pin one literal message, and optionally add a manager-level 429 test.

**F7 · LOW · `job_runner.py` `_evidence_ready`**
`_evidence_ready` changes step state outside `_lock`. That's safe while it stays synchronous, but fragile if someone adds an `await`. Fix: document the exception, or pin the hook as synchronous with a test.

### Refactor check
The claims and verdicts refactor leaves security behaviour unchanged:
- Providers are still resolved before GitHub is called.
- The deep path still refuses when busy before fetching.
- `ensure_grounded` still runs before review.
- No route dependency changed, so the pre-existing CSRF gap is unchanged. It's a follow-up, not a regression.

### Threats
| Threat | Status | Notes |
|---|---|---|
| T1 | Part 2 | |
| T2 | Verified in code | The proving test is missing (F2). |
| T3 | Verified | |
| T4 | Verified | |
| T5 | Partial | F1 is the gap. |
| T6 | Verified | |
| T7 | Verified | ASCII-only owner/repo, so casefold can't be bypassed with Unicode. |
| T8 | Verified | |
| T9 | Verified (id) | `token_hex(16)` gives 128 bits. |
| T10, T11 | Accepted | Low. |

## Part 2: api/reviews.py, guards.py, keys.py (`install_no_store`), app.py lifespan, config, README, test_reviews_api.py

**Verdict: PASS for part 2.** Nothing is Critical, High or Medium. Evidence: 85 tests passed, and a live bypass probe ran green; a running job stayed `running` after every refused request.

### Findings
- **F1 · LOW · reviews.py:108,119:** the job id's shape isn't checked before lookup. Impact is nil: it's a dict lookup, and the 404 is byte-identical. Fix: check `[0-9a-f]{32}` and raise the same 404. A `Path(pattern=)` would return 422 and break T9.
- **F2 · LOW · reviews.py:34:** `ReviewStartRequest` allows extra fields, so a typo like `"Mode":"deep"` silently runs a standard review. Fix: `extra="forbid"`.
- **F3 · LOW:** the body is decoded before the guard runs, so a cross-site POST with bad JSON gets 422 instead of 403. Nothing changes state, and the 422 names fields only. Accepted.
- **F4 · LOW · tests:** these cases aren't tested, though the probe shows each behaves correctly:
  - `Origin: null` on cancel
  - `X-Forwarded-For` on the review routes
  - HEAD/OPTIONS and `X-HTTP-Method-Override`

### T1 checks (verified by the probe)
Each of these is refused:
- A missing `X-Requested-With` returns 403.
- `Origin: null` or an uppercase foreign Origin returns 403.
- An Origin with a suffix trick returns 403.
- A `text/plain` POST returns 403.
- `X-Forwarded-For: 127.0.0.1` from a remote peer returns 403, because the guard reads `request.client.host`.
- `Host: evil.example` returns 400.
- HEAD and OPTIONS return 405.
- A method override returns 405.
- A preflight gets no CORS headers.

### Other checks
- **Keys guard:** unchanged. It's built by the factories with the same order of checks and the same message.
- **Threats:** T1, T9 (except the id shape, F1) and the lifespan part of T5 are verified, and T10/T11 are documented accurately.
- **Leaks:** clean. 404, 409, 429 and 403 use fixed messages, and the 422 names fields only.
- **Input validation:** OK. `pr_url` is parsed to a github.com PR before any network call, `mode` is a `Literal`, and the provider is resolved before a job exists.
- **`review_services` move:** behaviour-preserving.
