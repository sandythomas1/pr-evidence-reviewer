# Verification: Assess each claim against the evidence packet (#18)

> **Phase:** Verify · **Date:** 2026-12-01 · **By:** qa-tester (overnight run) · Branch `feature/18-assess-claims`
> (stacked on `feature/9-structured-logging`), uncommitted working tree.

## Gate

| Check | Command (cwd) | Result |
|---|---|---|
| Python tests | `uv run pytest -q` (root) | PASS: 1301 passed, 4 skipped (POSIX permission bits ×3, Windows symlinks ×1), 1 warning (Starlette httpx deprecation, third-party) |
| Lint | `uv run ruff check .` | PASS: all checks passed |
| Format | `uv run black --check .` | PASS: 133 files unchanged |
| Types | `uv run mypy` | PASS: no issues in 56 source files |
| Web lint | `npm run lint` (web/) | PASS |
| Web format | `npm run format:check` | PASS |
| Web types | `npm run typecheck` (app + e2e) | PASS |
| Web unit | `npm test` | PASS: 7 files, 88 tests |
| Web build | `npm run build` | PASS |
| e2e (all specs) | `npx playwright test` (web/) | PASS: 8/8 (3 assess-claims, 5 structured-logging) |
| Demo recording | `PR_DEMO=1 npx playwright test e2e/assess-claims.spec.ts --config playwright.demo.config.ts` | PASS: 3/3, encoded with `to_gif.py --from-report` |

Coverage: not configured in this project (n/a).

## Acceptance criteria

| AC | Proven by | Command | Result | Evidence |
|---|---|---|---|---|
| AC1 Verdict schema validated on our side for every provider | `tests/llm/test_assessment_schema.py`: `test_every_adapter_rejects_an_assessment_reply_off_the_schema` (Claude Code, Codex, Gemini × off-schema replies → `ProviderInvalidOutputError`), `..._accepts_..._on_the_schema`, `test_the_cases_cover_every_registered_provider` (guard) | `uv run pytest tests/llm/test_assessment_schema.py tests/review/test_golden.py -q` | PASS | 35 passed (shown live in demo scene 1) |
| AC2 Prompt states the evidence limits | `tests/review/test_golden.py::test_the_prompt_for_the_mixed_case_matches_its_golden_file` pins `golden/mixed_prompt.txt` byte for byte; the UI's verdict summary repeats the limits (demo frame, mixed case) | same | PASS | golden prompt file; demo scene 2 shows "Reading code can't prove how it runs, and a test isn't proof that it ran." |
| AC3 Citations go through the #17 validator; missing evidence → insufficient evidence | `golden/mixed.json` (invented c1 citation dropped and counted), `golden/all_invalid_citations.json` (every claim downgraded to insufficient evidence, 5 dropped); e2e `AC3 · AC5 · the golden mixed reply shows each verdict with the citations that checked out` | `uv run pytest -q`; `npx playwright test e2e/assess-claims.spec.ts` | PASS | e2e asserts c1 Supported with one link to `acme/shop/blob/<head>/src/upload.py#L2-L3` and "1 citation was left out", c2 Contradicted citing "CI check tests: failure", c3 Insufficient evidence with no Evidence list, c4 Analysis failed |
| AC4 A provider failure marks each claim analysis failed, never a verdict | `tests/test_verdicts_api.py` (`test_a_provider_failure_marks_every_claim_analysis_failed_with_a_note`, `test_a_reply_off_the_schema_marks_every_claim_analysis_failed`, `test_raw_cli_output_and_the_prompt_never_reach_the_note_or_the_logs`, 409/422/503 tests unchanged for FR3); `ClaimsView.test.tsx`, `App.test.tsx`; e2e `AC4 · a provider failure marks every claim Analysis failed and says why, with no verdict` | `uv run pytest -q`; `npm test`; `npx playwright test e2e/assess-claims.spec.ts` | PASS | e2e asserts: one `role=alert` with class `error` and the red `--fail` rule (rgb(198, 40, 40)), text = the golden note naming "Fake model"; alert above the first claim; all 4 claims badged "Analysis failed" with the per-claim note and no links; no Supported/Contradicted/Insufficient text, no Evidence heading, no "Each verdict covers", no "Checked by"; live region says "They couldn't be checked." |
| AC5 Golden tests with the fake provider | `tests/review/test_golden.py` (3 golden VerdictSets + prompt + byte-identical rerun ×3); the e2e mocks are built from those goldens through the API response models (`web/e2e/fixtures/assess_claims_fixtures.py`) | `uv run pytest tests/review/test_golden.py -q` | PASS | 7 golden tests pass; same files drive demo scenes 2 and 3 |

**Result: 5/5 acceptance criteria proven; gate green.**

## Demo

`specs/assess-claims/demo/assess-claims.gif` (23.6 s, 4.6 MB, 1280 px, 10 fps) and `assess-claims.webm`
(gitignored; the Lead publishes them to `pr-media` at PR time). Script: `web/e2e/assess-claims.spec.ts`.

- Scene 1 (AC1 · AC2 · AC5): transcript; the pytest summary is the real output of the run in `beforeAll`.
- Scene 2 (AC3 · AC5): the real web app (Vite dev server), `/api/*` answered by `page.route` with the
  golden snapshot, claims c1–c4 and `golden/mixed.json`; provider "fake" / "Fake model".
- Scene 3 (AC4): same, with `golden/provider_failure.json`.

Frames inspected (extracted at 1 per 2 s): the transcript with "35 passed"; the mixed case's summary, c1
Supported with its `src/upload.py, lines 2–3` link and c2 Contradicted; c2's "CI check tests: failure",
c3 Insufficient evidence, c4 Analysis failed, "Checked by Fake model, using fake-1."; the provider-failure
red alert above the claims; all four claims "Analysis failed", with only "Found by…" (no "Checked by")
at the bottom. Captions match their scenes; data is synthetic (acme/shop, fake SHAs).

Not shown: nothing. The real provider failure path (a CLI timing out) is covered by the API tests and
the golden, not the recording, because the UI demo mocks the runner.

## Notes

- The mocked replies use `golden_snapshot()` (builders `snapshot()` with a failed `tests` check), which is
  the snapshot the goldens were generated against; plain `snapshot()` would contradict c2's citation.
- No production defects found.
