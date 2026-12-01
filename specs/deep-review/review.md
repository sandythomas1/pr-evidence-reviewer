# Review: deep review (#23)

Reviewed by: a security-reviewer threat model (before the code), a security-reviewer audit (of the diff), QA verification, and the Lead.

## Merge gate
- **D2 / F1: the live confinement check (Sandy, before merge).** Run `PREV_LIVE_CLAUDE=1 uv run pytest tests/live -q -rs` on the machine where you're signed in. It uses your subscription. It checks that Read, Grep's `path` and Glob can't reach canary files outside the working copy through 7 path forms (absolute, `..`, `~`, an 8.3 alias, `\\?\`, `\\.\`, UNC to localhost), and that sign-in still works with `--safe-mode` and the allowlisted env. The test is written and is collected and skipped in CI (21 skipped plus 3 controls). Confinement depends on Claude Code's `--restricted` doing what its help text says, so it has to be seen working once before deep review is enabled.

## Decisions taken in this run (reversible)
- **D1: deep review refuses Codex.** It fails closed with a 422 before any GitHub call. The spec's AC1 asks for Codex `--sandbox read-only`, but Codex's sandbox still allows shell commands, which AC2 and the constitution's "agent mode is read-only" rule forbid. Alternatives for later: (a) Codex with a tools allowlist, if one ships; (b) Codex sandbox plus an OS-level jail; (c) keep it Claude Code only (current).
- **D3: there's no UI control to start a deep review.** The API takes `mode: "deep"` and the report shows the mode label. A control is a follow-up issue.

## Threat model and audit
- Threat model: T1–T14, with 2 High. T2 (citations without a quote) is fixed. T1 (confinement depends on help text) is mitigated in code by fail-closed flags and an exact argv, and is otherwise the D2 gate above.
- Audit: T2–T12 VERIFIED-FIXED. F1 High: the live test was written by QA, and the run is the D2 gate. F2–F6 Low, all fixed:
  - F2: owner-only DACL on every working-copy folder.
  - F3: the disk-space OSError is wrapped.
  - F4: the startup sweep has threshold 0.
  - F5: the flag allowlist is enforced at runtime.
  - F6: Explorer theme files are skipped.
- Accepted residuals:
  - R4: a grandchild started before the child joins the Job Object could escape the tree kill.
  - Because of F4, a second app process on the same cache folder would sweep a running review's copy, and that review fails closed. The app is single-instance and local.
  - T13 and T14 are Low, per the threat model.

## QA notes
- Q1 (Low, UX, existed before #23): a "supported" verdict whose citations are all dropped still shows the model's explanation ("The cited lines back the claim.") under an "Insufficient evidence" badge. This is a follow-up.
- Q2 (Info): see D3.

No open blocking findings in code. Full details: threat-model.md, security-audit.md, verification.md.
