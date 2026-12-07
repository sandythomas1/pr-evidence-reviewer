# Claim-by-claim report UI (#26)
Branch: feature/26-report-ui · Lead run: 2026-12-07 00:45 (overnight) · Status: in review (PR into dev)
Intent: the web page runs a review as a background job with per-step progress and cancel, and the report
shows claim-by-claim verdicts plus what was inspected, dropped citations, gaps, a "You decide" boundary and a
"What this can't tell you" note. ACs: specs/report-ui/spec.md AC1–AC5.
Change surfaces: UI/language (new progress and report sections); no API, domain or security-rule change.
Likely touch points: web/src/{App.tsx, api.ts, types.ts, styles.css}, web/src/components/{ReviewProgress,ReportSummary,ClaimsView,VerdictView}.tsx, web/e2e/report-ui.spec.ts, web/e2e/fixtures/report_ui_demo.py.
Coordination: evidence-packet.md and structured-logging.md plans are stale (both merged). #29 and #27 run after this one tonight; #27 will touch the report view later (history), sequenced after.
