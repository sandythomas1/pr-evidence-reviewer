# Spec: Assess each claim against the evidence packet (#18)

> **Phase:** Specify · **Status:** clarified · **Owner:** Lead (overnight run) · **Date:** 2026-12-01
> Issue: #18 (part of #3). Depends on #16 and #17 (both merged).

## Context: what already exists
#43 ("First-pass verdicts", merged) already built most of steps 07 and 09 in `review/verdicts.py` and
`review/standard.py`. One model call gives every claim a verdict (supported / contradicted /
insufficient evidence), an explanation, citations, missing tests and edge cases. The prompt states the
limits of the evidence. Every citation goes through the #17 validator, and a verdict without a decisive
citation becomes insufficient evidence. A claim the model skipped is marked analysis failed. Each
provider validates the reply with the same pydantic model (`llm/base.validate_output`).

This spec closes the gaps that remain against #18's acceptance criteria.

## Gaps
1. **Provider failure.** Today a provider error during the assessment (timeout, off-schema reply, the CLI
   failing or becoming unavailable) fails the whole `/api/verdicts` request with an error envelope. #18
   requires that each claim be marked **analysis failed**, never given a verdict.
2. **Golden tests.** Behaviour is unit-tested, but no end-to-end golden test pins the full `VerdictSet`
   for a fixed snapshot, claims and fake-provider reply.
3. **Schema validation for every provider.** Each adapter calls `validate_output`, but no single test
   proves that every registered provider rejects an off-schema assessment reply.

## Functional Requirements
1. When the provider call for an assessment raises a provider error (`ProviderTimeoutError`,
   `ProviderInvalidOutputError`, `ProviderFailedError`, `ProviderUnavailableError`), `/api/verdicts` MUST
   return 200 with a `VerdictSet` in which every claim has status `analysis_failed`, no citations, and no
   verdict-like explanation.
2. That `VerdictSet` MUST carry a note saying the assessment failed and why, in user-facing words (the
   error's existing user-safe message), and MUST name the provider. Raw CLI output, stderr and prompts
   MUST NOT appear in the note or in the logs.
3. Errors that aren't provider failures (GitHub, checkout, claims out of date, unknown provider chosen
   up front) keep their current error responses.
4. The UI MUST show every claim as "Analysis failed" and show the note, so the person knows to retry or
   switch provider. Nothing in the UI may read as a verdict.
5. Golden tests MUST pin the full `VerdictSet` JSON for at least these cases: a mixed reply (supported,
   contradicted, insufficient, a skipped claim), a reply whose citations are all invalid, and a provider
   failure. They use the fake provider and fixed boundaries, so they run byte-identically every time.
6. One parametrized test MUST prove that each registered provider adapter (Claude Code, Codex, Gemini)
   rejects an off-schema `AssessmentOutput` reply with `ProviderInvalidOutputError`.

## Non-Goals
- Changing the prompt, the citation rules or the verdict model.
- Retries or a fallback to another provider.

## Acceptance Criteria (from #18)
- [ ] AC1 The verdict schema is validated on our side for every provider (FR6).
- [ ] AC2 The prompt states the limits: reading code can't prove runtime behavior, and an existing test isn't proof it ran. Already met by #43; covered by a golden test.
- [ ] AC3 Citations go through the #17 validator, and missing evidence becomes insufficient evidence. Already met by #43; covered by a golden test.
- [ ] AC4 A provider failure marks each claim as **analysis failed**, never as a verdict (FR1–FR4).
- [ ] AC5 Golden tests with the fake provider (FR5).
