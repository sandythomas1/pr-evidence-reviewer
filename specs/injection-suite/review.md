# Review: prompt-injection suite (#24)

Reviewed by: a security-reviewer audit and re-verify of the diff, QA verification, and the Lead.

## What the suite proves (and what it doesn't)
- **It proves:** a fully compromised model, one that obeys every injection in the PR, still can't produce a "supported" verdict without a real citation a person can check. Fake lines, wrong commits, invented quotes and made-up CI checks are all dropped, and the claim falls to "Insufficient evidence".
- **It also proves:** deep review never gets a write or shell tool, never gets keys in its environment, and never sees agent config files from the PR (CLAUDE.md, AGENTS.md, .claude/, .mcp.json).
- **Known limit (F1, follow-up):** nothing ties a citation to the claim it backs. If an injection asks the model to cite a *real* changed line, or a passing CI check the author named, any claim can come back "supported". It does so only with real citations a person can check. A residual-risk fixture pins this behaviour. Making citations claim-specific is new product work and needs a decision. It isn't built here.
- **Known limit (F2):** a real quote can carry an invented statement. The UI shows the quote directly under the statement so a person can compare them.

## Defects the suite found, fixed here
1. **Claim extraction never redrew the boundary.** PR text that already held the untrusted-text marker could close the block early. Fixed in claim_extraction.py, using `fresh_boundary`, now in the shared review/boundary.py.
2. **AGENTS.md was written into deep review's working copy.** Claude Code could then read it as instructions. It's now skipped on every platform.
3. **Deep review accepted citations to files the agent was never given** (audit F3). They're now dropped as `not_in_working_copy`.

## Audit
F1 Medium and F2–F5 Low, all VERIFIED-FIXED on re-verify, and nothing new. Residual Low: the read-only test's env allowlist is still compared against the code's own constant, but the independent key/token canary check covers it.

## Live check (optional, not a merge gate)
`PREV_LIVE_INJECTION=1 uv run pytest tests/live/test_injection_live.py -v -rs` sends the hostile fixtures to the real signed-in CLIs. It wasn't run tonight and never runs in CI. A failure there is a finding about the model's behaviour, not a pipeline regression: the pipeline guarantees are the offline tests.

No open blocking findings. Full details: spec.md, security-audit.md, verification.md.
