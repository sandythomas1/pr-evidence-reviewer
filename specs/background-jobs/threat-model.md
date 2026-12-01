# Threat model: background review jobs (#25)

Mode: THREAT MODEL (before code), by the security-reviewer (read-only); the Lead saved this file. T1–T5 must be fixed before ship.

**Assets:** PR text and reports (may come from private repos), provider keys (`app.state.keys`), CLI processes, deep working copies, server memory and uptime.
**Boundaries:** browser or other local process → loopback API; job task → provider CLI subprocess; job → filesystem (`worktrees_dir`).
**Verified in code:** `/api/snapshots`, `/api/claims` and `/api/verdicts` have no guards. Only `/api/keys` uses `require_local_write`, and the app has only `TrustedHostMiddleware` (api/app.py:123). So FR7 can't be met by copying those endpoints. The `CROSS_SITE` text (guards.py:24) mentions keys.

| ID | Sev | Attack | Required mitigation | Proving test |
|---|---|---|---|---|
| T1 | High | CSRF: a cross-site "simple" request (no preflight) cancels or starts reviews. | `require_local_write` on start and cancel, and `require_local_peer` on GET. Prefer DELETE for cancel. The refusal message is configurable, so review routes don't mention keys. | Start and cancel: missing `X-Requested-With`, foreign Origin, `Origin: null` and a non-loopback peer each → 403, with the job unchanged. |
| T2 | High | Orphans: cancel leaves the CLI tree or deep working copy behind. A second `task.cancel()` interrupts the kill (llm/process.py:163-203) or the cleanup (working_tree.py:272-277) partway through. | A single `task.cancel()` behind a state check, never repeated and never wrapped in `wait_for`. Await the task's end before reporting cancelled. A deep job holds `app.state.deep_reviews`. | Cancel mid-explore → process killed and worktrees_dir empty. Double cancel → one kill and one cleanup. On Windows, a grandchild is gone. |
| T3 | High | Races between cancel and finish: a terminal state is overwritten, or the reported state is wrong. | One transition function with an explicit table, under an asyncio.Lock. Terminal states are final. Cancelling a terminal job returns its final state. | All allowed and disallowed transitions. Finish and cancel interleaved both ways → exactly one terminal state. DELETE twice → same result. |
| T4 | High | Exhaustion: a flood of starts fills an unbounded queue and job map, and finished reports hold memory. | A semaphore caps running jobs. A hard cap on stored jobs → 429: evict expired jobs first, never queued or running ones. A TTL sweep on access or start. Store only the final report. | Cap+1 → 429. Expired job → 404. Concurrency never above the cap. |
| T5 | High | Unobserved exceptions: the job stays running forever, or the task is garbage-collected. | Keep a strong reference to every task. `try/except BaseException`: CancelledError → cancelled and re-raise; anything else → failed. A done_callback logs any escape. Cancel and await all tasks at lifespan shutdown. | A step raises → failed, the server still answers, and a concurrent job succeeds. Shutdown with a running job → no orphans. |
| T6 | Medium | Leaks: `str(exc)` in `job.error` or the log carries paths, CLI output or PR text. | A fixed message per step plus `ReviewerError.message`. Unknown errors → generic text. Log the exception type and step only, never exc_info. | An exception holding a path, PR text and a key shape → none of them in the GET body or the log. |
| T7 | Medium | Dedupe bypass through case or host variants, or a head that changes mid-job. | Key = (owner.casefold(), repo.casefold(), number) while queued, plus head_sha once fetched. Check and insert under the T3 lock. | Variants → 409 with the same id. Two concurrent starts → one job. A new head after finish → a new job. |
| T8 | Medium | Lost or attacker-chosen log context: create_task copies a client-supplied X-Review-Id. | A server-generated job id. The task runs in `review_context(job_id)`. The provider is resolved at start (422 fails fast), and keys are read at use time, never stored in the job. | A log line from the job carries review_id == job_id. The job record has no key. |
| T9 | Medium | Enumeration through guessable ids, or responses that differ by case. | 128 bits or more of randomness. One identical 404 for malformed, unknown and expired ids. Cache-Control: no-store. | Byte-identical 404 bodies for all three. |

**Low (accepted and documented):** T10, the 409 returns the existing job id to any local process that knows the PR URL. T11, the loopback guard can't tell OS users apart.

**Pre-existing (out of scope, follow-up):** `/api/snapshots`, `/api/claims` and `/api/verdicts` have no CSRF guard. A cross-site page could start reviews that spend Sandy's subscription.

BLOCKING: yes (until T1–T5 are implemented and verified)
