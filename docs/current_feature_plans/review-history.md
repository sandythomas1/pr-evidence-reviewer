# Local review history in SQLite (#27)
Branch: feature/27-review-history (stacked on feature/26-report-ui, PR #61) · Lead run: 2026-12-07 (overnight) · Status: in review (PR into dev, stacked on #61)
Intent: finished reviews are kept in SQLite in the data dir (with migrations); the page lists them, opens a stored
report, says whether the PR head moved, and offers Review again; delete one. ACs: specs/review-history/spec.md AC1–AC4.
Change surfaces: new persistence (history store + migrations), job-success hook, /api/history endpoints, web history view.
Likely touch points: new src/pr_evidence_reviewer/history/, review/job_runner.py, api/app.py, new api/history.py, config.py, web/src/{App.tsx,api.ts,types.ts}, new web/src/components/History*.tsx.
Coordination: stacked on #61 (#26). #62 (#29) also touches api/app.py and config.py: small, resolve at merge.
