# Plan: Local review history in SQLite (#27)

> **Phase:** Plan · **Status:** validated · **Date:** 2026-12-07 · Spec: `spec.md` (FR1–FR8, AC1–AC4)

## Summary
A new framework-free `history` package keeps succeeded reviews in a stdlib-`sqlite3` file under the data dir.
It runs ordered migrations under `PRAGMA user_version` and calls SQLite through `asyncio.to_thread`, opening one
short-lived connection per operation. `JobManager` gets an injected `on_success` hook. After a job settles as
succeeded, the hook receives the job's frozen `ReviewJobView`, and a save error is logged and swallowed. A new
`/api/history` router lists stored reviews (keyset cursor), returns one, deletes one, and compares the stored head
with the PR's current head using one light GitHub read. The web page gains a "Saved reviews" view in plain React
state. That view reuses #26's report components under a "Saved review from …" label.

## Architecture
```
JobManager._run ─settle(succeeded)─► on_success(view) ─► ReviewHistory.save ─to_thread─► HistoryStore ─► history.sqlite3
/api/history (peer/write guards) ─► ReviewHistory (async facade, availability state) ─► HistoryStore (sync, sqlite3)
/api/history/{id}/head ─► HeadSource.fetch_head_sha(ref)  (GitHubClient: GET /repos/o/r/pulls/n only)
web: App{page: review|history} ─► HistoryPage{list | saved report} ─► ReportView (moved out of App.tsx)
```
- `src/pr_evidence_reviewer/history/`: `migrations.py` (`MIGRATIONS` + `migrate()`), `store.py` (`HistoryStore`, sync,
  no FastAPI), `service.py` (`ReviewHistory`: `open()`, `save()`, `page()`, `get()`, `delete()`, all async via `to_thread`;
  holds `status: "ready" | "too_new" | "unavailable"`), `models.py` (pydantic `HistoryItem`, `HistoryPage`, `SavedReview`,
  `VerdictTally`, and `entry_from_view(view)`).
- **Hook seam:** `JobManager(..., on_success: Callable[[ReviewJobView], Awaitable[None]] | None = None)`. In `_run`, after
  `_settle(success)`, it takes the view under `_lock`. If `job.status == "succeeded"` (a cancel can win the lock first),
  it awaits `on_success(view)` outside the lock, inside `try/except Exception`. On error it logs a warning
  `"Review not saved to history"` with `error=type(e).__name__`, and the job stays succeeded. Saving after the settle,
  never before, means a cancelled job is never stored. `review/` stays free of `history` imports, because the hook
  receives the existing view type.
- **Lifespan** (`api/app.py`): `app.state.history = ReviewHistory(settings.history_path, max_reviews=...)`. Run
  `await history.open()` before the JobManager is built, and pass `on_success=history.save`. `open()` never
  raises: if it fails, the status becomes `too_new` or `unavailable`, a warning is logged with a reason code, and
  the app runs. While unavailable, `save()` does nothing and the routes return 503.
- **Head source:** `GitHubClient.fetch_head_sha(ref) -> str` (`pulls/{n}` only, `_validated_sha`, same error mapping as
  `fetch_snapshot`). `create_app(..., head_source=None)` defaults to the snapshot source when it has
  `fetch_head_sha`, else to `SnapshotHeadSource(source)`, which runs `fetch_snapshot(ref)` and returns `.head.sha`.
  The adapter keeps existing tests and fakes working.

## Stack & Dependencies
Python 3.12 stdlib `sqlite3`, FastAPI, pydantic, React/TS. **No new dependencies** (NFR). No ADR: the project
CLAUDE.md already names SQLite for local review history.

## Deployment Target
None: this is the local-first runner (ADR 0001) and needs no cloud, IaC or CI change. Guidance skill: n/a.

## Data Model
File: `Settings.history_path = data_dir / "history" / "history.sqlite3"`. **L1 refinement of FR1:** the file sits in an
owner-only subfolder so SQLite's transient `-journal` file inherits owner-only permissions too (see Security). The
same section adds `Settings.history_max_reviews: int = 200`.

Migration v1 (one `CREATE` per list entry, never `executescript`, which commits on its own):
```
reviews(seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,      -- id = the job id (32 hex)
  owner TEXT NOT NULL, repo TEXT NOT NULL, number INTEGER NOT NULL, title TEXT NOT NULL,
  head_sha TEXT NOT NULL, mode TEXT NOT NULL, provider TEXT NOT NULL, model TEXT,
  started_at TEXT, finished_at TEXT NOT NULL,                               -- ISO-8601 UTC
  claims INTEGER NOT NULL, supported INTEGER NOT NULL, contradicted INTEGER NOT NULL,
  insufficient_evidence INTEGER NOT NULL, analysis_failed INTEGER NOT NULL,
  report_json TEXT NOT NULL)                                                -- ReviewReport.model_dump_json()
```
- **Ordering and cursor:** newest first means `ORDER BY seq DESC`. The cursor is `before=<seq>` and the page query is
  `WHERE seq < ?`. `AUTOINCREMENT` never reuses a seq, so cursors survive deletes. The PK index covers the query, and
  the list query never selects `report_json`.
- **Tally:** count per claim, using its verdict's status or `analysis_failed` when it has no verdict. This is the
  same rule as the web's `verdictCounts`. `model = verdicts.model or claims.model`.
- **Bound (FR7):** `save` runs `INSERT` and then `DELETE FROM reviews WHERE seq NOT IN (SELECT seq FROM reviews
  ORDER BY seq DESC LIMIT ?)` in one `BEGIN IMMEDIATE` transaction. If the report JSON is larger than
  `MAX_REPORT_BYTES = 8 MiB`, the review isn't saved and a log line records that. This bounds disk use at
  200 × 8 MiB in the worst case.
- **Room for #28:** a later v2 can add `feedback(review_id TEXT REFERENCES reviews(id) ON DELETE CASCADE, ...)`.
  Every connection sets `PRAGMA foreign_keys=ON` now.
- **Migrations:** `migrate(conn, migrations=MIGRATIONS)`. Read `user_version` first. If it's greater than
  `len(migrations)`, return `too_new` before any write (FR2 refusal). Otherwise run `BEGIN IMMEDIATE`, re-read the
  version, run each pending entry, `PRAGMA user_version = N`, and `COMMIT`. On any error, `ROLLBACK`, which leaves
  the DB at its old version.
- **Connections:** `sqlite3.connect(uri "file:…?mode=rw", uri=True, timeout=5.0, isolation_level=None)`, which sets a 5 s
  busy timeout and uses explicit transactions. Journal mode stays the default DELETE, so no WAL/shm files linger.
  Each operation opens and closes its own connection, so threads never share one. Writes use `BEGIN IMMEDIATE`.
- **Read validation:** list rows go through `HistoryItem` and a single report through `ReviewReport.model_validate_json`.
  A list row that fails validation is skipped, and one warning per page logs `skipped=<count>`. A stored report that
  fails validation gets the same 404 as an unknown id, plus a warning. Raw JSON is never served.

## API Contract
All routes are under `HISTORY_PATH = "/api/history"` and added to `install_no_store`. They use new guards
`require_history_peer` and `require_history_write` with this message: "Saved reviews can only be viewed or deleted
from the reviewer's own page on this computer. Open the reviewer at its address and try again." Ids go through
`_HISTORY_ID = [0-9a-f]{32}`. A malformed id, an unknown id or an invalid stored row all return
`SavedReviewNotFoundError`, a 404 with code `saved_review_not_found`: "That saved review wasn't found. It may have
been deleted." While history isn't available, every route returns `HistoryUnavailableError`, a 503 with code
`history_unavailable`. Its message depends on the reason: too_new is "Saved reviews can't be shown: they were saved
by a newer version of the reviewer. Update the reviewer to see them." Any other reason is "Saved reviews can't be
shown right now. New reviews still work."

| Method/path | Guard | Response |
|---|---|---|
| `GET /api/history?before=<int≥1>&limit=<1..50, default 20>` | peer | `200 HistoryPage{items: HistoryItem[], next_before: int\|null}` |
| `GET /api/history/{id}` | peer | `200 SavedReview{item: HistoryItem, report: ReviewReport}` · 404 · 503 |
| `GET /api/history/{id}/head` | peer | `200 HeadCheck{stored_head, current_head, moved: bool}` · 404 · GitHub errors (401/404/429/502) via existing handlers |
| `DELETE /api/history/{id}` | write (`X-Requested-With: prev`) | `204` · 404 · 503 |

`HistoryItem` = `{id, pr: PullRequestRef, title, head_sha (full; UI shortens), mode, provider, model, started_at,
finished_at, tally: {claims, supported, contradicted, insufficient_evidence, analysis_failed}}`.
`next_before` = the last item's seq when a full page came back, else null. `HistoryItem` doesn't expose seq. The
cursor is the only place the int appears.
"Review again" doesn't add an endpoint. The page calls the existing `POST /api/reviews` with
`https://github.com/<owner>/<repo>/pull/<n>`, which runs a standard review like the rest of the page does.

## Web UI
- `App` gets `page: "review" | "history"` and a `<nav aria-label="Pages">` with two buttons, "New review" and
  "Saved reviews". The active button has `aria-current="page"`. There's no router. Switching to the history page
  hides the review section but keeps its state, so polling continues.
- `components/ReportView.tsx` is the `Report` function moved out of App.tsx. It takes `mode` instead of `job`, and
  App and the saved view both use it.
- `components/HistoryPage.tsx` holds its own state: `list` or `saved(id)`.
  - **List:** `<h2>Saved reviews</h2>` and a `<ul>` of buttons, one per review. Each button reads
    "acme/shop #7: Make refunds idempotent, <date>, Of 3 claims: 1 supported, 1 contradicted, 1 insufficient
    evidence". It uses the same labels as `verdictCounts`, through a new helper that takes a tally.
  - **Paging and empty state:** a "Show older reviews" button appears when `next_before` is set. The empty state
    reads "No saved reviews yet. Finished reviews are saved here automatically." A 503 shows its message in
    `role="alert"`.
- **Saved report:** a "Back to saved reviews" button, then the label `Saved review from <date>, at commit <short sha>`.
  The date uses `toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"})` and the sha uses `shortSha`.
  Below the label sit the head status, a "Review again" button, a "Delete this saved review" button, and the
  `ReportView`. Focus moves to the label's heading on open and to the list heading on back or delete.
- **Head status:** the page checks automatically on open and shows the result in a polite live region (`role="status"`):
  "Checking for new commits…", then "This pull request has new commits since this review." or "No new commits since this
  review.", or on any error "Couldn't check for new commits". The report shows regardless.
- **Review again:** calls App's `start(prUrl)` and switches to the review page. It's disabled while a review is
  running, with the reason "A review is already running." shown beside it.
- **Delete:** asks first through an injectable `confirm` ("Delete this saved review? This can't be undone."). It then
  calls DELETE, returns to the list, and announces "Saved review deleted."
- **`api.ts` and `types.ts`:** `fetchHistory(before?)`, `fetchSavedReview(id)`, `checkHead(id)`, `deleteSavedReview(id)`
  (write header), with ids checked against the same 32-hex pattern before they go into a path. The types mirror
  the API Contract.

## Security & Privacy
- **DB creation:** if the folder is missing, create it owner-only with `make_owner_only_dir`. On Windows its protected
  ACE is inherited by the DB file and the journal. If it exists, refuse links and run `ensure_owner_only_dir`. If
  the file is missing, create it as an empty owner-only file with `create_new_owner_only(path, b"")`, which SQLite
  treats as an empty DB, and then connect with `mode=rw` so SQLite never creates it. If the file exists, check it
  with a new public `fs/owner_only.check_owner_only(path)`. That check is factored out of `read_owner_only` and
  covers no link, a regular file with one name, owner-only on the opened handle, and no read. A refusal or an
  `sqlite3.DatabaseError` sets the status to `unavailable`, and the log records only the reason code.
- **SQL:** every value goes through a `?` parameter. Column and table names are constants.
- **Stored data:** no keys or tokens: the view carries none and nothing else goes in. Logs carry ids, counts and
  error type names only, never PR text, titles or repo names (FR1).
- **Routes:** guards as in FR8. The id is checked before the store (T9 pattern). `limit`/`before` are bounded by
  pydantic `Query`. Deleting is the owner's control for private excerpts (FR6).
- **Residual risk:** the DB isn't encrypted at rest, the same posture as evidence packets. The security reviewer
  confirms this in the end-of-cycle audit.

## Observability
Log lines are structured and run under the job's review context. Every line carries only its extra fields:
- "Review saved to history" (`evicted=<n>`).
- "Review not saved to history" (`error=<type>` or `reason=too_large|unavailable`).
- "History unavailable" (`reason=too_new|unsafe_file|db_error`), logged once at startup.
- "Saved reviews skipped" (`count`).
- "History migrated" (`from`, `to`).

## Testing Strategy
- **`tests/history/test_migrations.py` (AC1, AC4):**
  - A fresh DB lands at the latest version with the expected tables.
  - Upgrade from each earlier version k: parametrize over `range(len(MIGRATIONS))` and also use a synthetic
    two-step migration list. Rows survive the upgrade.
  - A failing migration rolls back to the old version.
  - A newer `user_version` comes back as `too_new`, and the file's bytes are unchanged.
- **`tests/history/test_store.py`:**
  - Save and get round-trip.
  - The list is newest first, the cursor pages correctly, and the cursor stays stable after a delete.
  - Delete works, and an unknown id is reported as not found.
  - The bound evicts the oldest (`max_reviews=3`).
  - An invalid row is skipped and counted, and an invalid report gets a 404.
  - An oversized report isn't saved.
  - The tally rule holds.
  - The owner-only file, plus a refused link and a refused wider file on POSIX (marked skip on Windows where
    needed).
- **`tests/review/test_job_runner_history.py`:** the hook runs once on success with the view. It doesn't run on a
  failure, a cancel, or a cancel that wins the settle. When the hook raises, the job is still succeeded, the warning
  is logged, and no PR text appears in the log.
- **`tests/test_history_api.py`:**
  - Every route's 200 shape, plus `no-store` on every route.
  - 403 from a non-loopback peer, and 403 on DELETE without the header or with a foreign Origin.
  - The same 404 for a malformed id, an unknown id, and an invalid row.
  - 503 when the DB is too new, while `/api/health` and `POST /api/reviews` still work.
  - The head check returns moved and not moved, and a GitHub error is mapped.
  - An integration test runs the real `create_app`: a review succeeds and then appears in `GET /api/history`.
  - `GitHubClient.fetch_head_sha` makes a single request.
- **Web (vitest):** `api.test.ts` covers the new client functions. `HistoryPage.test.tsx` covers the list, paging,
  the empty and 503 states, opening a report, the label text, the three head statuses, review again, delete with
  confirm, and focus. `App.test.tsx` covers navigation and checks that switching pages keeps a running review.
- **E2E `web/e2e/review-history.spec.ts`:** one test per AC against the real app (see tasks.md T4).

## Risks & Trade-offs
- **Risk:** a save finishes a few ms after the job shows succeeded, so the list can lag that much. **Mitigation:**
  the list loads when the user opens it, and the e2e test waits for the item. **Trade-off:** a save that's never
  wrong (a cancelled job is never stored) over saving synchronously before the settle.
- **Trade-off:** a connection per operation (≈ sub-ms locally) over a shared connection with a lock. It's simpler
  and safe across threads, and fine at single-user rates.
- **Trade-off:** the cursor is a monotonic `seq` rather than `(finished_at, id)`. Saves happen at finish time, so
  insertion order is the order finished, and the query stays trivial.
- **Trade-off:** the history id is the job id rather than a fresh id. The job id is already 128-bit random, and
  reusing it lets the page link a just-finished review to its saved copy.
- **Trade-off:** the default journal mode rather than WAL. One writer process doesn't benefit from WAL, and DELETE
  mode leaves no lingering sidecar files.
- **Trade-off:** native `confirm` before delete rather than an inline confirm. It's the smallest accessible option,
  and it's injectable for tests.
- **Risk:** "Review again" always runs a standard review, even when the stored one was deep. **Mitigation:** this
  matches the current page, which only starts standard reviews, so it's no regression.
- **Risk:** #29 (PR #62) also edits `api/app.py` and `config.py`, so a small merge conflict is expected.

## Skills Consulted
system_design, software_architecture, security (owner-only files, guards), testing.
