# Build log: assess-claims (#18)

## Phase 0: Intake (2026-12-01 ~23:52, overnight run, brief docs/overnight/2026-11-30-3.md)
- Selected: #18, Week 3, promoted to Ready by Sandy at preflight. Claimed (In Progress).
- Worktree `internal-pr-tool-overnight-18-assess-claims`, branch `feature/18-assess-claims`, **stacked on
  feature/9-structured-logging** (ed4c20f, PR #54), so it reuses #9's Playwright bootstrap instead of adding a
  second, conflicting one. L1. Merge order: #54 first.
- Gap assessment: #43 already covers the verdict schema, the prompt limits, the citation validator, skipped
  claims marked analysis failed, and the per-provider `validate_output`. Remaining gaps: a provider failure
  still errors the whole request instead of marking claims analysis failed; no golden tests; no cross-provider
  schema test. Spec scoped to those gaps.

## Phase 1: Route
Surfaces: review orchestration (error path), API response, small UI state, tests.
- implementer: tasks 1–4.
- qa-tester: tasks 5–6, UI demo (mocked API).
- Skipped: architect (no new boundary), product-owner (the ACs are concrete), domain-expert (verdict
  semantics unchanged), ux-language-advocate (one note above the claims; wording reuses the existing
  "Analysis failed"), security-reviewer (no new input or secret; error messages are the existing
  user-safe ones; FR2 forbids raw CLI output and is tested), critic, devops.
- L1: a provider failure → 200 with every claim analysis_failed and a note (follows #18 AC literally),
  instead of the previous error envelope.

## Phase 4: Implement
- implementer, tasks 1–4. DONE: 1301 passed / 4 skipped; ruff, black, mypy clean; web lint/format/typecheck/88 tests/build.
  L1 calls: on a provider failure, no scope_limitations and packet_hash null; the note names the provider's display
  name; exc_info never logged on this path (a pydantic ValidationError carries the raw reply; leak tests prove it);
  a guard test fails if a registered provider isn't covered by the schema test; existing 502/504 tests rewritten to
  the new behaviour.

## Phase 5: Verify
- qa-tester: tasks 5–6. *Proves AC1–AC5 with evidence and records a UI demo GIF (mocked API, golden fixtures) of mixed verdicts and a provider failure.*
- qa-tester: PASS, 5/5 ACs. Golden-driven UI e2e (3 tests; 8/8 with #9's), demo GIF 23.6 s. Gate: 1301 passed /
  4 skipped; web 88 tests; all lint, type and build checks clean. No defects.
- Lead: frames checked (mixed verdicts, failure alert above the claims, all claims analysis failed), gate re-run
  green, diff reviewed for leaks (provider messages are fixed strings), review.md written.

## Phase 6: Ship (2026-12-01 ~00:12)
- Demo published to pr-media 155c80e. Commit + push feature/18-assess-claims (stacked on #54); PR into dev.

## Phase 7: Learn
- No new lessons (specialists matched existing entries 2026-11-23 and 2026-11-06).
