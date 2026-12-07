# Verification: Claim-by-claim report UI (#26)

Date: 2026-12-07 · Branch: `feature/26-report-ui` (base origin/dev de4a766) · Verified by: qa-tester (task 4)

## How it was run

`web/e2e/report-ui.spec.ts` drives the real app. `beforeAll` builds the UI with `vite build` into a
temp folder, then `web/e2e/fixtures/report_ui_demo.py` starts `create_app` + uvicorn, which serves that
build at the runner's own origin (the same path as `prev serve`, with the production CSP) and runs a fake
GitHub, a fake archive and a paced fake provider. The page uses the real `/api/reviews` job API (start,
poll, cancel). All data is seeded (acme/shop #7, commit `aaaaaaa…`). No real GitHub or provider is called.

## Acceptance criteria

| AC | Proven by | Command | Result | Evidence |
|---|---|---|---|---|
| AC1 Each claim: quote, verdict badge in text, explanation, citations to GitHub at the reviewed commit | `report-ui.spec.ts` › `AC1 · each claim shows its quote, a verdict badge in words, …`. For all 3 claims it checks the blockquote text, the badge text (`✓ Supported`, `✗ Contradicted`, `? Insufficient evidence`) and the explanation. Each link's href equals `https://github.com/acme/shop/blob/<head_sha>/<path>#L<a>-L<b>`, with head_sha taken from the runner's reply and checked against `^[0-9a-f]{40}$`. Links have `target=_blank rel=noreferrer`. Also checks the CI-check citation text, the summary counts and the Missing tests heading. Unit: `VerdictView.test.tsx`, `ClaimsView.test.tsx` | `npx playwright test` (from `web/`) | PASS | `specs/report-ui/screenshots/claim-citations-dropped.png`, demo 0–6 s |
| AC2 Evidence gaps, scope limitations and dropped citations visible | `AC2 · evidence gaps, scope limitations and dropped citations are visible`. Regions "Not inspected" (GitHub listed 3 of 4 files), "Not read" (description over 20,000 chars) and "Not checked" (PR edits its own CI). The dropped citation appears on its claim (`.dropped-citations`) and in the summary ("In all, …"). It is never linked: the claim has exactly 1 link and nothing points at `#L40`. Other claims show no dropped line. "What was inspected" lists the PR at the short sha, 4 changed files, Standard review, the model and the 12-char packet id. `assess-claims.spec.ts` AC3 also covers the golden mixed set's dropped citation | same | PASS | `claim-citations-dropped.png`, `report-summary.png` |
| AC3 Persistent "a human decides" boundary and "what this can't tell you" note | `AC3 · every report shows 'You decide' and 'What this can't tell you'`. Both h4 headings appear in the Review summary region, with the exact boundary sentence and the 4 limit bullets, in order. `assess-claims.spec.ts` AC4 also shows "You decide" on a provider-failure report (every claim Analysis failed). Unit: `ReportSummary.test.tsx` | same | PASS | `report-summary.png` |
| AC4 Progress view while a job runs (per-step state and counts), with cancel | `AC4 · while a review runs, each step shows its state and counts; Cancel stops it`. One `<ol>` holds 4 items with the step names in order. The states advance from `Done / In progress / Waiting / Waiting` to `Done / Done / Done / In progress (0 of 3 claims checked)`. During the review the submit button reads "Loading…" and is disabled, and the provider select is disabled. Pressing Cancel review shows "Review cancelled." in the view and the live region, sets the last step to Skipped, removes the button, re-enables the form and shows no report. Unit: `ReviewProgress.test.tsx`, `App.test.tsx` (fake timers) | same | PASS | `progress-mid-review.png`, `cancelled.png` |
| AC5 Accessible (WCAG AA), component tests for new views and job flow | `AC5 · accessible: keyboard use, …`. The whole review runs from the keyboard: Tab to the link field, type, Enter. The `role=status` region has `aria-live=polite` and announces "In progress: Find the claims.", then "…Check each claim.", then the final verdict counts, once per change. `toMatchAriaSnapshot` covers the progress region (h2, list of 4 listitems with text states, button "Cancel review"). Cancel is the next Tab stop and keeps focus across polls. Heading levels never skip going down. Every badge names its verdict in text. Every citation link's accessible name is `<path>, lines a–b (opens GitHub in a new tab)`. Component tests: ReviewProgress, ReportSummary, App job flow, api jobs client (vitest 150 passed) | same + `npm --prefix web run test` | PASS | demo 23–29 s |

Result: 5 of 5 criteria proven.

## Gate

| Check | Result |
|---|---|
| `npm --prefix web run lint` | pass (0 problems) |
| `npm --prefix web run typecheck` (app + e2e) | pass |
| `npm --prefix web run test` | 9 files, 150 passed |
| `npm --prefix web run build` | pass |
| `npm --prefix web run format:check` | pass |
| `uv run pytest -q` | 2779 passed, 72 skipped (live/opt-in and Windows symlink skips), 0 failed |
| `uv run ruff check .` / `uv run black --check .` / `uv run mypy` | pass / pass (196 files) / pass (72 files) |
| `npx playwright test` (from `web/`, all 9 specs) | 33 passed, 0 failed. `report-ui.spec.ts --repeat-each 3`: 15/15 |

No pre-existing failures were found.

## Existing e2e specs moved to the job flow

- `assess-claims.spec.ts` (AC3, AC4): the mocks now answer `POST /api/reviews` (202, queued) and
  `GET /api/reviews/{id}` (succeeded with the golden report). The job views are built by the runner's own
  `Job` state machine in `assess_claims_fixtures.py`, so they're still not hand-written. Assertions kept:
  - every verdict, citation href, failure alert and "Checked by" line.
  - Changed: the request check now asserts the POST body `{pr_url, provider: "fake", mode: "standard"}`,
    the `X-Requested-With: prev` and `X-Review-Id` headers, and that the old three endpoints were never
    called. It used to assert the `/api/verdicts` body with claims, which the page no longer sends.
  - Reworded: c1's dropped citation now reads the page's "1 citation the model gave didn't check out
    and was left out." (FR5c). The runner's note it replaces is hidden by design. It was not weakened:
    the assertion now targets `.dropped-citations` exactly.
  - Added to AC4: the summary says "Of 4 claims: 4 analysis failed." and still shows "You decide".
    "Each verdict covers…" stays asserted absent from the claims section.
- `deep-review.spec.ts` AC4: it failed (no verdicts rendered) because the Vite dev proxy forwards the
  page's Origin and the review write guard refuses it with 403 (see defects). The spec now builds the UI
  and loads it from the runner itself, and its route rewrites the page's `POST /api/reviews` to
  `mode: "deep"` (asserting the page sent `standard`). It still asserts all 4 "Deep review" labels, then
  all 4 "Standard review" labels. `deep_review_demo.py serve` takes an optional `<web_dist>`.

## Not proven / caveats

- No axe-core scan (not installed, no dependency added). Contrast (WCAG 1.4.3) was not measured. The
  accessibility evidence comes from role queries, an aria snapshot, live-region text and keyboard checks.
- Screen-reader output itself wasn't heard. Only the live-region text and politeness were checked.
- Failed-job and network-error UI (FR4) are covered by vitest (`App.test.tsx`) only, not e2e.

## Defects and observations (not fixed; product code untouched)

1. **Starting a review from the Vite dev server is refused (403).** `web/vite.config.ts:10` proxies `/api`
   with `changeOrigin: true`, which rewrites Host but not Origin. `require_reviews_write`
   (`src/pr_evidence_reviewer/api/guards.py`, Origin check in `local_write_guard`) then refuses
   `Origin: http://127.0.0.1:<vite port>`. Repro: run the runner on 18933 and
   `PREV_RUNNER_URL=http://127.0.0.1:18933 vite --port 18934`, then
   `curl -X POST -H 'X-Requested-With: prev' -H 'Origin: http://127.0.0.1:18934' … http://127.0.0.1:18934/api/reviews`
   returns 403 `cross_site_refused`. `prev serve` (same origin) is unaffected. Since #26, `npm run dev`
   can't run any review. Possible fix: have the dev proxy rewrite Origin to the runner's own origin
   (dev only).
2. Observation (UX): on a provider-failure report, `ReportSummary` still shows "What was inspected" with
   "Each verdict covers only the evidence…", although no claim has a verdict. Before #26 this hint was
   hidden in that case.
3. Observation (UX): after a cancel, the last step reads "Check each claim: Skipped (0 of 3 claims
   checked)". This is accurate, but "Skipped" may read oddly for a step the person stopped.

## Demo

`specs/report-ui/demo/report-ui.gif` (28.8 s, 7.06 MB, 1280 px, 10 fps, AC1–AC5 in order) and
`specs/report-ui/demo/report-ui.webm`. Recorded with `PR_DEMO=1 npx playwright test e2e/report-ui.spec.ts
--config playwright.demo.config.ts`. Frames at 3, 18 and 27 s were checked: the captions match AC1, AC4
and AC5, the outcomes are on screen, the data is seeded only and there are no error overlays. Not
published (the Lead publishes).

## Re-verification after fix round 1 (Lead, 01:17)
After D1–D3 and the UX fixes: web lint, typecheck, vitest 177 passed, build, format:check (implementer); all Playwright specs 33/33 passed (Lead); demo re-recorded on this code, frames checked (captions match AC1–AC5, seeded data only, no error overlays).
