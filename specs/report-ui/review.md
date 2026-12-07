# Review: Claim-by-claim report UI (#26)

Reviewers: qa-tester (verification), ux-language-advocate (review, on screenshots), Lead (diff of `web/devProxy.ts`).
Security reviewer not routed: presentation-only change, the citation URL builder is unchanged, job ids are shape-checked
before use in a path, and the one security-adjacent change (dev proxy Origin) was reviewed by the Lead (below).

| # | Source | Severity | Finding | Disposition |
|---|---|---|---|---|
| D1 | QA | High (dev only) | `npm run dev` passed the page's Origin through the proxy, so the runner's write guard refused `POST/DELETE /api/reviews` (403). | **Fixed.** `web/devProxy.ts` swaps in the runner's origin only for the dev page's own loopback origin (same host:port as the Host header); every other Origin passes through, so a cross-site page is still refused. Runner guard untouched. Unit-tested and checked live. |
| D2 | QA | Medium | "Each verdict covers…" shown on a report where no claim got a verdict. | **Fixed**, tested. |
| D3 | QA | Low | Cancelled step read "Skipped (0 of 3 claims checked)". | **Fixed**: counts only on running/done/failed steps. |
| B1 | UX | BLOCKING | Keyboard focus fell to `<body>` when a review ended on its own (Cancel unmounted). | **Fixed**: focus moves to the "Review summary" heading (succeeded) or the outcome (failed/cancelled) only if focus was lost; polling never moves focus. Unit + e2e tested. |
| S1–S5 | UX | Should | "Loading…" button; "didn't check out" read as git; "the reviewer" read as the human; Found by/Checked by duplicated the Model row; summary rendered below the file and CI tables. | **Fixed** with the exact proposed copy; summary is first, outline h1 > h2 > h3. |
| N1–N4 | UX | Nit | Double negative; "Loaded…" announcement; repeated "Standard review" label; "Evidence packet". | **Fixed.** |
| L1 | Implementer | — | Pre-existing typecheck/format failure in `web/e2e/background-jobs.spec.ts` on dev. | **Fixed** (guarded index, prettier). |
| L1 | Implementer | — | The runner's own dropped-citation note would repeat the UI's new count line. | **Accepted**: hidden by a narrow match when the count is > 0; if the runner's wording changes the note shows again (a repeat, never lost information). |

No open blocking findings.

Follow-ups (not in scope): a deep-review mode picker on the page (the job API already takes `mode`); `docs/domain.md`
for shared vocabulary (claim, verdict, citation, evidence, review type).
