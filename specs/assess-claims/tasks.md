# Tasks: Assess each claim against the evidence packet (#18)

> **Phase:** Tasks · **Status:** done · **Date:** 2026-12-01 · Lead-written (gap fill on #43; no architect)

- [x] 1. Provider failure → analysis failed: in `review/standard.py` (or `ClaimAssessor.ask`'s caller), catch
  the provider error family during the assessment call and build a `VerdictSet` with every claim `analysis_failed`,
  a user-facing note naming the provider and the error's safe message, and log only the error code. Keep other
  errors unchanged. Unit and API tests (`tests/test_verdicts_api.py`), including that no raw CLI output reaches
  the note or the logs. @implementer · FR1–FR3 · AC4
- [x] 2. Web: when every claim is analysis failed, show the set's note prominently above the claims, with no
  verdict-like wording. Unit tests. (dep: 1) @implementer · FR4 · AC4
- [x] 3. Golden tests: `tests/review/golden/` holding the expected `VerdictSet` JSON for a mixed reply, an
  all-invalid-citations reply and a provider failure. Fixed snapshot, claims, fake provider and fixed boundary,
  plus a small helper to regenerate them deliberately (not on every run). @implementer · FR5 · AC2, AC3, AC5
- [x] 4. One parametrized test across the Claude Code, Codex and Gemini adapters (with their existing fakes)
  proving an off-schema `AssessmentOutput` reply raises `ProviderInvalidOutputError`. @implementer · FR6 · AC1
- [x] 5. e2e + PR demo: a Playwright UI spec (Playwright is already set up in web/ by #9) that mocks
  `/api/*` with recorded fixtures and shows (a) mixed verdicts with citations and (b) a provider failure
  marking every claim as Analysis failed, with the note. Record and encode the GIF. @qa · AC4, AC5
- [x] 6. Full gate + `verification.md`. @qa
