# Tasks: Structured logging with secret redaction (#9)

> **Phase:** Tasks · **Status:** done · **Date:** 2026-11-30 · Lead-written (no architect: one new module).

- [x] 1. `src/pr_evidence_reviewer/observability/` (new package): `redaction.py` (pattern set, `SecretRegistry`
  with `register_secret(value)` min length 12, thread-safe, `redact(text) -> str`), `logging.py`
  (`JsonFormatter` that redacts every rendered field incl. args, extras, `exc_text`, `stack_info`;
  `configure_logging(level="INFO")` idempotent; routes uvicorn loggers; fail closed), `context.py`
  (`review_id` contextvar, `new_review_id()`, `is_valid_review_id()`). Unit tests per pattern + negatives.
  @implementer · FR1, FR2, FR5, FR6, FR9 · AC1–AC4
- [x] 2. Request middleware (`api/review_context.py`): read/validate `X-Review-Id`, set the contextvar, reset
  after, set the response header. TestClient tests incl. an invalid header and a log line captured inside a
  route. (dep: 1) @implementer · FR3 · AC5
- [x] 3. Wire startup: `cli._serve` calls `configure_logging()`; `_run_uvicorn` passes `log_config=None` so
  uvicorn uses ours. `GhCliTokenProvider` registers the token it reads. Tests. (dep: 1) @implementer · FR1, FR7, FR8 · AC1, AC3
- [x] 4. Web: one review id per submitted PR link, sent as `X-Review-Id` on snapshot/claims/verdicts calls
  (`web/src/api.ts`, `App.tsx`), unit tests. (dep: 2) @implementer · FR4
- [x] 5. Bootstrap Playwright per the pr-demo skill (first time in this repo) and write
  `e2e/structured-logging.spec.ts` as a transcript demo driving the real runner; record and encode the GIF. @qa · AC1–AC5
- [x] 6. Full gate (pytest, ruff, black, mypy, web lint/format/test/build) + `verification.md`. @qa
