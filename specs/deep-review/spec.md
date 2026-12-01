# Spec: Deep review with read-only CLI agent exploration (#23)

> **Phase:** Specify · **Status:** clarified (one open point, below) · **Owner:** Lead (overnight run) · **Date:** 2026-12-01
> Issue: #23 (part of #3). Depends on #10 (provider interface, Claude Code adapter), #17 (citation validator),
> #18 (assess claims, PR #55). ADR 0001 §4 (hybrid evidence) and ADR 0003 (checkout store; "deep review will
> materialise a working tree from the verified store with a dedicated writer"). The *what* and *why*.

## Problem
Standard review gives every provider the same deterministic evidence packet. Claims that span several files
("all callers now handle the new error") often need evidence the packet doesn't hold. Deep review lets a
signed-in CLI agent look around the checkout at the head commit to find that evidence. An agent with tools
reading hostile PR text and repository content is a prompt-injection risk, so its tools must be read-only,
scoped to the checkout, and unable to run anything. What it finds is never trusted: it can only *add*
evidence, and every citation it returns goes through the same validator as standard review.

## Goals
- An opt-in deep review mode for the signed-in CLI providers, which explores the checkout with read-only tools.
- The agent can only add evidence. It never overrides the validator, and a verdict without a valid citation
  isn't supported.
- Every verdict in the report says which mode produced it (standard or deep).

## Non-Goals
- Deep review for API-key providers (#22) or Ollama (#20). They have no sandboxed tool loop of ours.
- Running, building or testing the PR's code. That's never done (ADR 0001 §6).
- A UI redesign. The report only gains the per-verdict mode label.
- The prompt-injection test suite. That's #24 (it builds on this).
- Background jobs or progress. That's #25.

## Functional Requirements
1. **Opt-in mode.** A review request can ask for `deep` mode. The default stays `standard`. Deep mode runs only
   with a CLI agent provider that supports it; any other provider is refused with a clear message, never
   silently downgraded.
2. **A checkout the agent can read.** The agent needs real files. Deep review writes a working tree of the
   head commit from the verified checkout store (ADR 0003) into a fresh private temp folder with a dedicated
   writer. The writer:
   - refuses names that are unsafe on this OS (`..`, absolute paths, drive letters, reserved device names,
     alternate data streams, trailing dots and spaces, case-fold collisions, over-long paths);
   - never writes a symlink, hard link or executable bit, and never follows a link;
   - writes owner-only, and deletes the whole tree when the review ends, even on error or cancellation.
   A skipped file is listed, not fatal.
3. **Claude Code.** Deep review runs with `--tools Read,Grep,Glob` only, its working directory is the
   materialised tree, and nothing outside that tree is added (`--add-dir` is never passed). Settings, MCP,
   slash commands, session persistence and user config stay off, as in standard review.
4. **Codex.** The issue asks for `--sandbox read-only`. **Open point (L2/L3 candidate):** Codex has no read
   tool except its shell. A shell inside a read-only sandbox can still *execute* files from the checkout,
   which breaks "never execute PR code" and "no shell". If the architect confirms Codex can't explore
   without its shell (or an MCP server, which the ACs also forbid), deep review refuses Codex with a clear
   message (fail closed), and the choice goes to Sandy. Nothing in this feature gives Codex a shell.
5. **No other tools.** No shell, write, edit, network, web, MCP, sub-agent or notebook tools. The exact
   allowlist and every disabling flag are asserted in tests against the built argv.
6. **Add evidence only.** The agent returns the same structured verdict schema, and its citations go through
   the #17 validator against the checkout at the head commit (`CheckoutCitationChecker` with `shown=None`).
   A citation that fails is dropped and counted, as in standard review, and a verdict left with no valid
   citation isn't supported. Deep review can't remove or weaken evidence standard review would have used.
7. **Mode label.** Each verdict in the API response and in the report UI carries `mode: "standard" | "deep"`.
8. **Failure.** If the agent fails, times out or returns off-schema output, the affected claims are marked
   "Analysis failed" with the reason, as in #18, and the error carries a fixed, user-safe message. A deep
   review never crashes the request. The materialised tree is removed either way.
9. **Limits.** Deep review has its own timeout (longer than standard) and an output size cap, set in
   Settings with sane defaults.

## Non-Functional Requirements
- **Security:** PR text and repository content are untrusted (ADR 0001 §6). Read-only, checkout-scoped
  tools; no execution; no secrets or file contents in logs; owner-only temp tree, always removed.
- **Dependencies:** none new. (A new dependency is a decision for Sandy.)
- **Tests:** the CLI is never really called in CI. Subprocesses are stubbed, and argv and env are asserted.
  The writer's unsafe-name rules are tested on the platform they apply to.

## Acceptance Criteria (from #23)
- [ ] AC1 Claude Code: `--tools Read,Grep,Glob` scoped to the checkout; Codex: `--sandbox read-only` (see FR4).
- [ ] AC2 No shell, write, network, or MCP tools; the allowlist is asserted in tests.
- [ ] AC3 Agent may only add evidence; every citation goes through the validator (#17).
- [ ] AC4 Report labels which mode produced each verdict.
