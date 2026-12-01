# Build log: ollama-adapter (#20)

## Phase 0: Intake (2026-12-01 00:12, overnight run, brief docs/overnight/2026-11-30-3.md)
- Selected: #20, Week 3, promoted to Ready by Sandy at preflight. Claimed (In Progress).
- Worktree `internal-pr-tool-overnight-20-ollama`, branch `feature/20-ollama-adapter`, **stacked on
  feature/18-assess-claims** (989a040, PR #55, itself on #54), so the app wiring, logging and Playwright don't
  conflict. L1. Merge order: #54 → #55 → this.

## Phase 1: Route
Surfaces: a new provider over HTTP (network exposure: PR code sent to a configurable URL), a status probe on
a sync path, a new API endpoint, startup config.
- architect: *Reduces the risk of a status probe blocking the event loop and of a config surface that lets PR
  code leave the machine. Settles the probe/caching design, the config shape and the endpoint contract before code.*
- implementer: default for code.
- security-reviewer (audit): *Reduces the risk of SSRF, data exfiltration to a non-local host, and untrusted reply
  handling (size, redirects, error leakage).* Mandatory trigger: network exposure.
- qa-tester: default; PR demo.
- Skipped: product-owner (concrete ACs), domain-expert (no domain rule), ux-language-advocate (no screen: the
  endpoint only; the provider appears in the existing selector with its own status text), critic, devops.

## Phase 2: Plan (00:15)
- architect dispatched: plan.md + tasks.md (config shape, status() probe design, client limits, endpoint contract).
- architect: plan.md + tasks.md (11 tasks: 9 implementer, 2 qa). Config via `prev serve` flags (no env), URL checked
  textually (loopback only unless --ollama-allow-remote), sync status() with 1 s probe + new resolve_provider
  (to_thread) for async handlers, trust_env=False/no redirects/2 MiB raw cap, num_ctx sized from prompt (beyond
  spec: guards silent truncation), models endpoint returns 200 empty state when down. ADR 0004. No L2.
- Lead: accepted. num_ctx sizing is a reversible guard against wrong-but-valid verdicts; within spec intent (AC2).

## Phase 4: Implement
- implementer dispatched: tasks 1-9.
- security-reviewer dispatched in parallel (threat-model mode on plan.md → threat-model.md); findings routed to the
  implementer before QA.
- security-reviewer (threat model): 2 HIGH (T1 chat-template control tokens in PR text become real turn
  boundaries in Ollama; T2 num_ctx under-sized for token-dense text → system prompt truncated), 4 MEDIUM
  (T3 total deadline, T4 URL rebuild/normalise, T5 RecursionError in json.loads, T6 ADR rules), 11 LOW.
  SSRF clear; loopback check probed over ~40 URL forms. Routed T1–T6 + L10 to the implementer (fix loop 1).
  Lead note: the suggested `<|` replacement is a no-op in Python, so told the implementer to use a
  byte-changing defang and to check it against citation validation.
- 00:31 implementer hit its turn limit after tasks 1–4; resumed for 5–9 + T1–T6/L10.
- implementer: DONE tasks 1–9 + T1–T6, L1–L7, L10, L11. Gate: 1502 passed / 4 skipped; ruff/black/mypy clean; web 88;
  build OK. Deviations: T1 tokens broken with U+200B and restored in every reply string before validation
  (citation checks compare quoted text, so this keeps faithful quotes matching; fails safe otherwise); raw reads
  unchunked so the deadline sees slow drips; "1 model installed." wording. Lesson appended by implementer:
  "Backslash escapes in Bash-tool heredocs can arrive halved on Windows".

## Phase 5: Verify
- qa-tester dispatched (tasks 10–11) and security-reviewer (audit mode on the diff) in parallel.
- paused ~00:40: usage limit (QA and security audit both cut off mid-run; their work so far is kept). Resumed 02:00.
- security-reviewer (audit, 02:05): T1/T4/T5/T6 FIXED; T2 PARTIAL (H1 HIGH, blocking: post-check uses the
  requested num_ctx, but Ollama lowers it to the model's trained context and truncates silently; missing counts
  pass), M1 bytes/2 comment, M2 sync probe has no header deadline, L1–L4. Saved specs/ollama-adapter/security-audit.md
  (the reviewer's audit mode doesn't write files). Routed H1, M1, M2, L1–L4 to the implementer: fix loop 2 of 2.
- implementer (fix loop 2): H1 fixed via /api/show context length (cached per model; refuses CONTEXT_UNKNOWN when
  unknown rather than guessing), worst-case substitution for missing counts, truncate/shift false; M2 total
  deadline via the async client; L1–L4 done. Gate 1569 passed / 4 skipped, web 88, all clean. QA told about the
  change; security-reviewer asked to re-verify H1/M2 (read-only).
- security-reviewer re-verify (02:20): CLEAR. H1, M1, M2, L1, L2 and L4 FIXED; L3 PARTIAL (LOW, models route catch).
  Accepted LOWs recorded in security-audit.md. No open blocking finding. Waiting on QA task 11.
- qa-tester (02:18): PASS 4/4 ACs; gate green (pytest 1569/4 skipped, web 88, Playwright 12/12); demo re-recorded
  after H1 (TOO_LONG path added). D1 LOW wording on Windows (open), D2 fixed.

## Phase 6: Ship (02:22)
- Lead looked at the demo frames: every AC is shown; the white frames are page loads; nothing sensitive. review.md
  written (no open blocking finding). Committed on feature/20-ollama-adapter, stacked on #55.
