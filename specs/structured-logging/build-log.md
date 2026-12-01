# Build log: structured-logging (#9)

## Phase 0: Intake (2026-11-30 23:20, overnight run, brief docs/overnight/2026-11-30-3.md)
- Selected by /overnight work selection: #9 is Ready, milestone Week 1, Sequence 4. Claimed (In Progress).
- Worktree `internal-pr-tool-overnight-9-structured-logging`, branch `feature/9-structured-logging` from
  origin/dev c4b5349 (project convention `feature/<issue#>-<slug>` wins over /overnight's `feat/<slug>`).
- Baseline: 956 passed, 4 skipped.

## Phase 1: Route
Surfaces: security/data (secret redaction, sensitive logging), small cross-cutting infra (logging config),
tiny UI plumbing (a header on fetch, nothing visible).
- implementer: default for code.
- qa-tester: default; also bootstraps Playwright (first PR demo in this repo).
- security-reviewer (audit, Phase 5): *Reduces the risk that a redaction bypass remains: exception text,
  extras, uvicorn/third-party loggers, regex gaps, or a fail-open path.* Mandatory trigger: sensitive logging.
- Skipped: architect (one new module, no boundary change), product-owner (issue has concrete ACs),
  domain-expert (no domain rule), ux-language-advocate (no user-visible change), critic, devops.
- L1 decisions: review id = per-request id that the UI can share across one review via `X-Review-Id`;
  stdlib only, no structlog dependency; minimum registered-secret length 12.

## Phase 4: Implement
- Dispatch: implementer, tasks 1–4, one batch. DONE: 1119 passed / 4 skipped; ruff, black, mypy clean;
  web lint/format/85 tests/build green. Notable L1: middleware wraps the whole stack (FastAPI subclass) so 500s
  carry X-Review-Id; extra url_token pattern (codeload `?token=`); fail-closed fixed line; handleError
  silenced; web API signatures gain reviewId. Lesson appended by implementer (FastAPI add_middleware vs 500 handler).

## Phase 5: Verify (dispatched in parallel, 2026-12-01 ~00:05)
- qa-tester: tasks 5–6. *Proves AC1–AC5 with evidence and bootstraps Playwright, which this repo lacks, for the demo GIF.*
- security-reviewer (audit): *Finds any redaction bypass: exc text, extras, third-party loggers, regex gaps, fail-open paths, header injection via X-Review-Id.*
  - Returned PASS WITH FINDINGS (no Critical/High). MEDIUM: sk-/sk-ant- lookbehind bypass after a repr escape
    or %-encoding (violates AC2). LOWs: authorization forms (tuple, list, encoded, Digest, x-api-key); url_token
    fragment and other names; configure_logging only on serve + no captureWarnings/excepthooks; uvicorn traceback
    line without a review id. Accepted: client-chosen review id reuse (local tool).
- Fix round 1 → implementer (SendMessage): MEDIUM + LOWs 1–5. DONE: 1259 passed; gate clean. LOW 5 resolved by
  docstring (no double traceback).
- Lead re-check: reran the auditor's probe. Every finding is now masked except `key1sk-ant-…` (key glued to a word).
  Lead fix (L0): `sk-ant-` dropped the start guard (never in prose), + test. tests/observability 279 passed; ruff,
  black, mypy clean.
- qa-tester: PASS, 5/5 ACs. Playwright bootstrapped in web/ (pinned 1.65.1), transcript demo GIF (27 s). Gate:
  1260 passed / 4 skipped; ruff, black, mypy; web lint/format/typecheck/85 tests/build; e2e 5 passed. Low: `)`
  swallowed after an Authorization value (accepted, over-masks). Lesson appended by QA (pr-demo overlay re-redacts).
- Lead: frames checked (AC2, AC5), full gate re-run green, review.md consolidated (no open blocking finding).

## Phase 6: Ship (2026-12-01 ~23:55)
- Demo published to pr-media 6976aa0. Commit + push feature/9-structured-logging; PR into dev.

## Phase 7: Learn
- Lessons appended (by specialists): "FastAPI add_middleware sits inside the 500 handler…" and "The pr-demo
  transcript overlay re-redacts, so it can hide or fake the feature being demoed".
