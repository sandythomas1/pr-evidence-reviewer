# Spec: Claim-by-claim report UI (#26)

> **Phase:** Specify · **Status:** approved (Lead, overnight run 2026-12-07) · **Owner:** Lead · **Date:** 2026-12-07
> Depends on #7 (web UI) and #25 (background jobs), both in `dev`.

## Problem
A developer pastes a PR link and waits minutes while the page holds three requests open (`/api/snapshots`,
`/api/claims`, `/api/verdicts`) with one spinner line. They can't see which step it's on, can't stop it,
and when the report arrives it doesn't say plainly what was inspected, what was dropped, or where the
tool's judgment ends. The runner already has background jobs with per-step progress and cancel (#25); the
page doesn't use them.

## Goals
- The page runs a review as one background job and shows live per-step progress, with a Cancel button.
- The finished report states, claim by claim, the verdict, the explanation and the citations, and states
  plainly what was inspected, what wasn't, and that a human decides.

## Non-Goals
- Stored history, re-review, feedback controls (#27, #28).
- A deep-review mode picker (the job API takes `mode`; the page sends `standard`). Follow-up.
- Changing any API contract. `/api/snapshots`, `/api/claims`, `/api/verdicts` stay as they are.
- Restyling the app beyond what the new sections need.

## Functional Requirements
1. **Start as a job.** Submitting a PR link MUST call `POST /api/reviews` with `{pr_url, provider?, mode: "standard"}`
   and the `X-Requested-With: prev` header (plus `X-Review-Id`, as today). A `409` with `job_id` MUST attach
   the page to that existing job instead of failing. Other errors show the runner's message as today.
2. **Progress view.** While the job is `queued` or `running`, the page MUST poll `GET /api/reviews/{id}`
   (about once a second; stop polling on a terminal status or when the page starts another review/unmounts)
   and show the four steps in order, in domain language: "Fetch the pull request", "Find the claims",
   "Gather the evidence", "Check each claim", each with a text state (Waiting, In progress, Done, Failed,
   Skipped), never colour alone, and counts when present ("3 of 7 claims checked"). Step changes are
   announced politely to screen readers (no announcement per poll when nothing changed).
3. **Cancel.** A "Cancel review" button is shown while the job is queued or running. It MUST call
   `DELETE /api/reviews/{id}` with `X-Requested-With: prev`, then show "Review cancelled." and re-enable
   the form. The form stays disabled while a review runs.
4. **Failure.** A `failed` job MUST show the job's `error.message` (already user-safe) and which step failed.
   Per-claim "Analysis failed" stays as today. A network failure while polling MUST show the existing
   "Couldn't reach the local runner…" message and stop polling (no tight retry loop).
5. **Report.** On `succeeded`, render `report.snapshot`, `report.claims`, `report.verdicts` with the existing
   snapshot, claims and verdict components (quote, statement, verdict badge with text+icon, explanation,
   citations linking to GitHub at the reviewed commit, missing tests, edge cases). In addition:
   a. **Verdict summary** at the top of the report: counts per verdict in text ("2 supported, 1 contradicted,
      1 insufficient evidence").
   b. **What was inspected** section: PR `owner/repo #n` at the short head commit, number of changed files,
      number of CI checks, review mode, provider/model, and the evidence packet id (short hash) when present.
   c. **Dropped citations** are visible: per claim when `dropped_citations > 0` ("1 citation the model gave
      didn't check out and was left out."), and in the report summary when the set-level count is > 0.
   d. **Evidence gaps and scope limitations** (snapshot, claims and verdicts `scope_limitations`) stay
      visible, under "Not read" / "Not checked" as today.
   e. A persistent **"You decide"** boundary: shown on the report whenever one is displayed, not only in the
      lede: the tool doesn't approve or reject; a human makes the approval decision.
   f. A persistent **"What this can't tell you"** note: reading code can't prove how it runs, a test isn't
      proof it ran, PR code is never executed, and anything not listed as inspected wasn't used.
6. **No behaviour lost.** The provider picker, review id header, and every existing announcement still work.

## Non-Functional Requirements
- **Accessibility:** WCAG AA. Steps are an ordered list with text states; live region is polite; Cancel is a
  real `<button>`; focus isn't stolen during polling; new headings keep a sensible outline.
- **Security:** PR text and model output are rendered as text only (no `dangerouslySetInnerHTML`). Citation
  links stay built by `citationUrl` (https://github.com only, encoded path, 40-hex commit). Job ids from the
  runner are validated (32 lowercase hex) before being put in a URL path.
- **Performance:** one poll in flight at a time; polling stops on terminal status.

## Acceptance Criteria (from #26)
- AC1 Each claim shows its original quote, a verdict badge (text, not colour only), explanation, and
  citations linking to GitHub at the reviewed commit.
- AC2 Evidence gaps, scope limitations, and dropped citations are visible.
- AC3 A persistent "a human decides" boundary and a "what this can't tell you" note.
- AC4 A progress view while a job runs (per-step state and counts), with cancel.
- AC5 Accessible (WCAG AA), with component tests for the new views and the job flow.
