# Spec: Local review history in SQLite (#27)

> **Phase:** Specify · **Status:** approved (Lead, overnight run 2026-12-07) · **Owner:** Lead · **Date:** 2026-12-07
> Depends on #25 (background jobs, in `dev`). **Stacked on #26 (PR #61)**: the history view reuses #26's report page.

## Problem
Today a finished review lives only in memory: background jobs expire and a restart forgets them. A developer can't
go back to yesterday's report, can't see which commit it checked, and can't tell whether the PR has moved on since.

## Goals
- Every finished review is kept on this machine, in SQLite under the runner's data dir, with schema migrations.
- The page lists past reviews, opens a stored report, and offers to review the PR again, saying when its head moved.

## Non-Goals
- Reviewer feedback on verdicts (#28) — the schema must leave room for it via a later migration, nothing more.
- Search, export, sync, multi-user, or storing failed/cancelled jobs.
- Changing how a review runs.

## Functional Requirements
1. **Store on success.** When a review job succeeds, its report (snapshot, claims, verdicts) and metadata (PR
   owner/repo/number, title, head commit, mode, provider, model, started/finished times, verdict counts) are saved
   in `<data_dir>/history/history.sqlite3` (an owner-only folder, so SQLite's journal file is owner-only too). A failure to save never fails the job: it's logged (no PR text) and the report
   is still shown.
2. **Migrations.** The schema is versioned (`PRAGMA user_version`) with ordered migrations in code, applied at
   startup inside a transaction. A database newer than this runner knows is never modified: history is reported
   unavailable, the rest of the app works. Tests cover a fresh DB, an upgrade from each earlier version, and the
   newer-version refusal.
3. **List.** `GET /api/history` returns stored reviews newest first (id, PR ref, title, short head, mode, model,
   finished time, verdict counts), with a bounded page size and a cursor for older ones.
4. **Open.** `GET /api/history/{id}` returns the stored report. The page shows it with #26's report view, labelled
   as a saved review ("Saved review of <owner>/<repo> #<n> from <date>, at commit <short sha>").
5. **Head moved / review again.** For a stored report the page can ask whether the PR's head has moved since
   (current head vs stored head, one GitHub read through the existing client). It says so in words
   ("This pull request has new commits since this review." / "No new commits since this review."), and
   "Review again" starts a new review of the PR (the existing job flow). A GitHub failure shows "Couldn't check GitHub for new commits. The saved review is still shown below." and doesn't block opening the report.
6. **Delete.** `DELETE /api/history/{id}` deletes one stored review; the page has a "Delete this saved review"
   control. (Stored reports can hold private code excerpts; the owner must be able to remove them.)
7. **Bounded.** At most a configured number of reviews are kept (default 200); the oldest are removed when a new one is saved.
8. **Guards.** GET endpoints use the existing local peer guard; DELETE uses the local write guard
   (`api/guards.py`), same as `/api/reviews`. Unknown/malformed ids → the same 404. Responses `no-store`.

## Non-Functional Requirements
- **Security/privacy:** the DB file is created owner-only (`fs/owner_only.py`), lives only in the data dir, never
  holds secrets (keys, tokens). Parameterised SQL only. Stored JSON is validated back into the pydantic models on
  read; a row that doesn't validate is skipped with a logged count, never served raw.
- **Reliability:** SQLite in WAL or default journal mode with a busy timeout; writes are off the event loop.
- **Accessibility:** the history list is a list of links/buttons with text (PR, title, date, counts), keyboard
  reachable; the head-moved status is text in a polite live region; WCAG AA.
- **No new dependencies** (stdlib `sqlite3`).

## Acceptance Criteria (from #27)
- AC1 SQLite in the runner's data dir, with migrations (fresh, upgrade, newer-version refusal tested).
- AC2 List past reviews; open a stored report.
- AC3 Re-review when the PR head has moved (the page says whether it moved and offers "Review again").
- AC4 Tests for persistence and migration (plus delete and the size bound).
