# Spec: Design mockup — architecture view and the unbuilt screens (#50, trimmed)

> **Phase:** Specify · **Status:** clarified · **Owner:** Sandy Thomas · **Date:** 2026-12-10

## Problem
#50 asked for a Claude design mockup of every screen before #26 was built, and a picture for the
2026-12-07 presentation. Both have passed: the report UI (#26) is merged and is now the reference for the
screens it covers. Two things are still missing. Nobody has drawn the local-first setup as it is actually
built (the drawio shows the original proposal), and the Feedback (#28) and Settings and setup checks
(#31, #44) screens have no design yet. The final report (2026-12-14) needs the architecture picture.

## Scope decision (Sandy, 2026-12-10, verbatim choice)
"Trim and finish (Recommended)": rescope #50 to an architecture diagram checked against the drawio and
ADR 0001, plus mockups of only the unbuilt Feedback and Settings screens, linked in
`docs/design/README.md`.

## Non-goals
- Redrawing Start, Running, Report or History: the built UI (#26) and PR #63 (#27) are the reference.
- Building any screen. That stays in #28 and #31.

## Functional requirements
1. **R1 Technical view.** One diagram: browser ↔ local FastAPI runner (`127.0.0.1:8765`) ↔ `gh` and the
   signed-in model CLIs (Claude Code, Codex, Gemini CLI), Ollama and API-key providers ↔ GitHub and the
   model vendors. A "stays on this machine" boundary surrounds everything except GitHub and the vendors.
2. **R2 Honest delta.** Every difference from `docs/design/PR_Evidence_Reviewer_Full_Flow.drawio` and from
   ADR 0001 is listed, not hidden.
3. **R3 Feedback screen (#28).** Agree / disagree on each verdict with an optional note, saved with the
   review, plus empty, saving-error and already-given states.
4. **R4 Settings and setup checks (#31, #44).** Each check (GitHub sign-in, each CLI installed and signed
   in, Ollama running, API keys shown by last four characters) with a fix-it step, the active provider,
   and signed-out, not-installed and runner-unreachable states.
5. **R5 Index.** `docs/design/README.md` links the mockup and diagram next to the drawio flow, and says
   which screens are referenced from the built UI instead.

## Acceptance criteria
- [ ] AC1 The mockup is a Claude design artifact and its link is in `docs/design/README.md` next to the drawio.
- [ ] AC2 It uses the current tokens in `web/src/styles.css`, light and dark, or names each change and why.
- [ ] AC3 WCAG AA: token contrast pairs checked, verdicts and feedback readable without colour, keyboard focus order written down for both screens.
- [ ] AC4 Only public sample PRs; no tokens, private repo content or real usernames.
- [ ] AC5 The diagram's differences from the drawio and ADR 0001 are listed.
- [ ] AC6 #50 is updated to the trimmed scope and Milestone 2 has no open items once the PR merges.

## References
- Issues #50, #28, #31, #44; ADRs 0001, 0004, 0005, 0006; `web/src/components/VerdictView.tsx`, `ProviderSelect.tsx`.
