# Build log: design-mockup (#50, trimmed)

- 2026-12-10 `/build finish milestone 2`. Milestone 2 open items: #2 (epic) and #50. Base `dev` (e205e4a, up to date with origin). Branch `feature/50-design-mockup`.
- Closed epic #2: all sub-issues (#8, #12–#17) closed; board moved it to Done in Dev.
- L2 asked for #50 (its premise, a reference before #26 and a picture for 12-07, has passed). Sandy's choice, verbatim: "Trim and finish (Recommended)" — architecture diagram checked against the drawio and ADR 0001, plus mockups of only the unbuilt Feedback and Settings screens, linked in docs/design/README.md.
- Routing: Lead builds the Claude design artifact and docs itself (no code changes, so no implementer/qa). ux-language-advocate (review) — reduces: jargon and accessibility risk in the copy of two new user-facing screens before #28/#31 build from them. Skipped: product-owner (scope decided), architect (diagram documents existing ADRs; no new structure), security-reviewer (no code; the diagram shows existing ADR 0004/0005 boundaries), domain-expert (feedback reuses existing verdict vocabulary), critic, devops.
- Canvas built by Lead: https://claude.ai/artifact/HpCVpUm14Sgbzq1sS3DHkx (9 boards: architecture; Feedback light/dark/save-failed/no-verdicts; Settings light/dark/first-run/offline). Sample data from pallets/click#3818 @ fc518e4 with real line citations; verdicts illustrative.
- L1: contrast check found two shipped-UI AA failures (dark buttons white on #6cb6ff 2.15:1; control borders 1.43:1/1.92:1). Mockup proposes --on-accent and muted control borders; filed #65 for the built UI (out of this docs-only scope).
- docs/design/README.md written (index, delta list, tokens, contrast table, focus order, sample-data note).
- Dispatch ux-language-advocate (review) — reduces: jargon/terminology and a11y risk in Feedback and Settings copy before #28/#31 build from it.
- ux-language-advocate: CHANGES_NEEDED (1 BLOCKING jargon "evaluation labels"; 12 SHOULD; 10 NIT). Lead applied all but #12 (Remove confirm, deferred to #31 with copy in the README) and #13 (arrow order, accepted: the Design type paints arrows before cards). Canvas republished; review.md written. No re-review: all fixes are text swaps of the exact replacements the reviewer gave.
- Shipped: PR https://github.com/sandythomas1/pr-evidence-reviewer/pull/66 into dev (commit a9087d9). No demo GIF: docs-only, private canvas (stated in PR). Board: #50 → Agent Review; #65 added to Backlog.
- Lessons appended: "A design before build issue outlives its premise once the build ships"; "Compute token-pair contrast; screenshot review missed two shipped AA failures".
- Closed. Roster: Lead + ux-language-advocate (1 dispatch). Milestone 2: epic #2 closed; #50 closes when PR #66 merges.
