# Structured logging with secret redaction (#9)
Branch: feature/9-structured-logging · Lead run: 2026-11-30 23:20 (overnight) · Status: in review (PR into dev)
Intent: JSON log lines with a per-review id; a redaction layer masks token/key shapes, Authorization
headers and registered secrets, including inside exception text. ACs: specs/structured-logging/spec.md AC1–AC5.
Change surfaces: logging config (cross-cutting), API middleware, gh token provider, web fetch header.
Likely touch points: new src/pr_evidence_reviewer/observability/, api/app.py, cli.py, github/token.py, web/src/api.ts.
Coordination: none (the evidence-packet plan is merged; its plan file is stale).
