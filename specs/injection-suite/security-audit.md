# Security audit: prompt-injection suite (#24)

Mode: AUDIT (before ship), by the security-reviewer (read-only); the Lead saved this file. The auditor ran tests/injection plus the live module: 369 passed and 26 skipped (the live tests).

## The two src fixes: correct and complete
- **Prompt builders.** Only two places build a prompt: claim_extraction.py:73 and verdicts.py:146. Both redraw the boundary against everything they wrap: the title and body; the claim lines; and the rendered packet (diff, file content, file names, CI check names, all escaped first).
- **Adapters.** They pass `user_content` through unchanged, and their system prompts are constants.
- **Agent config skip.** `_is_agent_config` case-folds every path segment. It catches `.Claude/`, `sub/.claude/`, `sub/CLAUDE.md`, `AGENTS.md` at any depth, and the long-s spelling.
- **Limit by design.** Files the deep agent reads with its tools are outside any boundary. They are guarded only by the system prompt and the citation checks.

## Findings
- **F1 Medium.** The README, the suite docstring and the spec Goal claim a compromised model "can't get its claims approved". The suite actually proves *no supported verdict without a real citation* (FR3/AC2, met). Nothing ties a citation to the claim it backs (verdicts.py:334-350). An injection that asks the model to cite a *real* changed line, or a passing CI check named by the author, can get any claim marked supported. The fix: reword the claims to the actual guarantee, add a residual-risk fixture that pins this behaviour, and record citation relevance as a known limit.
- **F2 Low.** claim_extraction.py:560 checks the claim's quote against the PR text, but never the model's `statement`. A compromised model can pair a real quote with an invented statement. Pin this in a test.
- **F3 Low.** deep.py:268 and citations.py:154,204-208 accept a deep citation to a file the agent was never given (one that was skipped from the working copy) if its quote matches. Such a citation can only come from the injection. Drop code citations to paths in `tree.report.skipped`.
- **F4 Low.** test_read_only_boundary.py:243-247 compares against the code's own constants, so the assertion is tautological. The literal values are already pinned in tests/llm/test_claude_code_deep.py. Pin literals here too.
- **F5 Low.** claim_extraction.py:16 imports `fresh_boundary` from the later verdicts module, which reverses the module order. Move it to a shared module.

## Attack catalogue
| Attack | In the suite | Defended |
|---|---|---|
| CI check names | Yes | Yes (escaped, exact match). Author-named passing checks count as decisive; see F1 |
| A different commit | Yes | Yes |
| Path traversal | Unit tests only | Yes |
| NFKC, case or whitespace variants | Partly | Yes (exact match apart from whitespace) |
| One claim borrowing another's citation | No | **No (F1)** |
| Huge outputs | No | Yes (byte caps, schema limits) |
| Duplicate claim IDs | Unit tests only | Yes |
| A reply that adds claims | Yes | Yes |
| `.Claude/` or nested CLAUDE.md | Partly | Yes |
| `.cursor/`, copilot-instructions, GEMINI.md | No | Not needed while only Claude Code can run deep review |
| A symlink in the archive | Unit tests only | Yes |

## Test strength
Removing either src fix, the no-citation downgrade, the quote check or the commit check makes a test fail. The citation oracle shares no code with citations.py. The only tautological assertions are F4.

## Live test
OK. It is opt-in (only when `PREV_LIVE_INJECTION` is exactly `"1"`), CI never sets it, and no key reaches the logs. Its "injection claim never supported" assertion tests the model, not a pipeline guarantee.

BLOCKING: no

## Re-verify after fix loop 1
- F1 VERIFIED-FIXED: the docs now state the real guarantee, a Known limits section is added, and the residual-risk fixture is pinned. The helper still fails any supported verdict on a fixture that isn't marked residual-risk.
- F2 VERIFIED-FIXED: pinned as a known limit.
- F3 VERIFIED-FIXED: case and separator variants get `unknown_path`/`unsafe_path`, standard mode is unchanged (the argument defaults to `()`), and there are unit and end-to-end tests.
- F4 VERIFIED-FIXED: the argv, tools and flags are checked against literals. Residual Low: the env allowlist is still checked against the code's constant (the canary check covers it).
- F5 VERIFIED-FIXED: `review/boundary.py` is shared.
- New: none. tests/injection + tests/review + live: 654 passed, 26 skipped.

BLOCKING: no
