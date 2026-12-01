# Build log: deep-review (#23)

## Phase 0: Intake (2026-12-01 03:10, overnight run, brief docs/overnight/2026-11-30-3.md)
- Selected: #23, Week 3, promoted to Ready by Sandy at preflight. #22 was parked first (L2: new vendor SDKs),
  so #23 is next in Sequence order. Claimed (In Progress).
- Worktree `internal-pr-tool-overnight-23-deep-review`, branch `feature/23-deep-review`, **stacked on
  feature/21-key-store** (1d65aee, PR #57 → #56 → #55 → #54). #23 needs #18 (PR #55); a linear stack avoids
  conflicts in app wiring, config and README. L1. Merge order: #54 → #55 → #56 → #57 → this.
- Spec written from the issue and ADRs 0001/0003. Open point FR4: Codex may have no read tool except its shell,
  which could execute PR code. If confirmed, Codex deep review fails closed and the choice is parked for Sandy.

## Phase 1: Route
Surfaces: a tool-using agent over untrusted content, a new on-disk working tree from untrusted file names,
subprocess argv, the verdict API and report UI (one label).
- architect: *Reduces the risk of a working-tree writer that lets a hostile file name escape the temp folder,
  and of a tool allowlist that quietly grants a shell.* New subsystem (writer + deep-review runner).
- implementer: default for code.
- security-reviewer (threat model, then audit): *Reduces the risk of prompt injection turning into execution,
  writes or exfiltration.* Mandatory: an agent with tools over untrusted input, and filesystem writes.
- qa-tester: default; PR demo.
- Skipped: product-owner (concrete ACs; FR4 is a policy point for Sandy, not ambiguity), domain-expert,
  ux-language-advocate (one label on an existing view; QA checks it in the demo), critic, devops.

## Phase 2: Plan (03:12)
- architect dispatched: plan.md + tasks.md, and settle FR4 (can Codex explore without a shell?).
- architect (03:24, after a turn-limit resume): plan.md + tasks.md (13 tasks: 10 implementer, 3 qa). A text-only working
  copy written from the verified store into `<cache>/worktrees/deep-<random>/`: unsafe names, case collisions, program
  files and agent configs (CLAUDE.md, .claude/, .mcp.json) are refused; no links or exec bits; owner-only; always removed,
  plus a stale sweep. Claude Code runs there with `--tools Read,Grep,Glob --restricted --permission-prompts none` and an
  allowlisted env, and the argv is asserted exactly. Citations are checked against the verified blobs, not the copy.
  `mode` goes from domain to API to the UI label. No new dependency. ADR 0006.
- Lead decisions:
  - D1 (Codex): Codex 0.167 has no file-reading tool except its shell or MCP, and the project non-negotiables ("never
    execute PR code", agent mode read-only) plus AC2 ("no shell, no MCP") rule out both. So this is resolved from the
    constitution, not decided: deep review refuses Codex with a 422 (fail closed). It's reversible, and the
    alternatives (an MCP file server, which would change AC2) are listed in the PR for Sandy.
  - D2 (live check): it's a pre-merge HUMAN ACTION for Sandy. The test is written and opt-in, and is never run overnight.
  - D3 (UI control): out of the spec (L1). Follow-up issue suggested.
  - I changed one pronoun in plan.md.

## Phase 4: Implement (03:26)
- implementer dispatched: tasks 1–9, 11.
- security-reviewer dispatched in parallel (threat-model mode on plan.md); findings go to the implementer before QA.
- security-reviewer (03:30): threat-model.md saved by the Lead. 2 HIGH:
  - T1: confinement rests on help text alone. The live check becomes a pre-merge gate for Sandy, and task 12 is extended.
  - T2: an empty quote validated a citation to lines the agent was never shown. Now a quote is required.
  8 MEDIUM (T3–T10): --safe-mode, the PATHEXT and NTLM-leak file skips, an id-based deep-provider check, a process-tree
  kill plus a startup sweep, a concurrency and size cap, no file names in logs, a strict flag allowlist and model check,
  and string-only path stripping. Lows T11–T14.
- Lead (03:30): all of them sent to the implementer (fix loop 1, pre-code). T6 has a taskkill fallback if a Job Object
  is fragile. T7 refuses a second concurrent deep review with a 429 instead of queueing it.
- implementer (03:36): hit its 60-turn limit during tasks 1–4 and was resumed. To save time the Lead split the work (L0):
  implementer A owns tasks 1–4, 7, 8 and 11; implementer B owns tasks 5, 6 and 9 (adapter, provider resolution, UI
  label). The file sets don't overlap, and both build to the interface in plan.md.
- implementer B (03:50): tasks 5, 6 and 9 done. The deep argv includes --safe-mode, is asserted exactly, and every flag
  must be on the allowlist. The model name is validated. After every deep run the whole process tree is killed (a
  Windows Job Object via ctypes; killpg on POSIX). The deep provider check is DEEP_PROVIDER_IDS plus the protocol, and a
  Codex stub is refused. The UI shows a "Standard review"/"Deep review" text label. pytest 2132/22 skipped; web
  92 tests. Note (R4): a grandchild started before the child joins the Job Object could escape it.
- implementer B (03:57): fixed T4 — PATHEXT is pinned. Deep children always get WIN32_DEFAULT_PATHEXT and never the inherited value (found by implementer A). tests/llm: 522 passed.
- security-reviewer (04:00): audit saved to security-audit.md. T2–T12 VERIFIED-FIXED; T1 PARTIAL. F1 High: the live confinement test isn't written yet (QA owns task 12). F2–F6 Low. Fix loop 1: implementer A is fixing F2–F6; F1 closes when QA delivers task 12 and the PR records D2 as a merge gate.
- implementer A (04:03): fixed audit F2–F6. F2 makes every Windows working-copy folder owner-only (code fixed; ADR now true). F3 wraps the disk-space OSError. F4: the startup sweep uses threshold 0. F5 enforces the flag allowlist at runtime. F6 skips theme files. 1164 passed. Residual accepted (L1): a second app process started on the same cache dir would sweep a running review's copy, so that review fails closed; the app is single-instance and local.
- Lead (04:10): ship. Re-ran the gate on the final tree (all green). Frame-checked 6 GIF frames and 1 screenshot. review.md written. Media published to pr-media 535e04a. Committing feature/23-deep-review and opening a PR into dev (stacked on #57).
