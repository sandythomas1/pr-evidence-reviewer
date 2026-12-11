# Build log: api-key-adapters (#22)

## Phase 0: Intake (2026-12-10)
- Input: "finish milestone 3". Milestone 3 open items: #22 and epic #3. So this run = #22, then close epic #3.
- Base: dev (b90cc3e). Branch `feature/22-api-key-adapters`. No overlapping active plan.
- #22 was parked on 2026-12-01 as L2 (new vendor SDKs). Asked Sandy.
  **Sandy, 2026-12-10, verbatim:** "Plain httpx, no SDKs (Recommended)".

## Phase 1: Route
Surfaces: new providers over HTTPS (PR code sent to vendor), API keys (secrets), a shared transport refactor,
startup flags, provider status copy shown in the picker.
- architect (plan, tasks): *Reduces the risk of three copies of ADR 0004's transport rules drifting, and settles
  each vendor's structured-output request shape, retry policy, status design and model defaults before code.*
- security-reviewer (threat-model, then audit): *Mandatory: secrets and network exposure. Reduces key leakage
  (URLs, logs, errors, retries) and untrusted-reply handling risk.*
- implementer: default for code.
- qa-tester: default; demo GIF.
- ux-language-advocate (review only, Phase 5): *New status and error copy appears in the provider picker; checks
  it speaks the user's language.* No design phase: no new screen.
- Skipped: product-owner (ACs concrete), domain-expert (no domain rule changes), devops (no infra), critic
  (no disagreement yet).
- Model-id note for the architect: web results conflict on current OpenAI/Gemini model ids. Anthropic default
  claude-sonnet-5-5 is known. Defaults must be overridable flags and a wrong model must fail clearly.

## Phase 2: Consult (2026-12-10)
- Board: #22 → In Progress.
- architect dispatched (plan + tasks): shared transport, per-vendor structured output, retries, status, model flags.
- security-reviewer dispatched (threat-model) in parallel, on the spec + existing code.
- security-reviewer (threat model): 3 HIGH (T1 a refused/truncated reply can still pass the schema; T2 tools/store
  fields in the body enable server-side egress or retention; T4 ADR 0005 R1 turns into a code-exfiltration route
  via auto-select), 7 MEDIUM, 12 LOW. All except T4 and T8 have cheap plan-level fixes.
- Lead: T8 resolved L1: gemini_api joins PROVIDERS_WITH_HISTORY (same policy as the Gemini CLI) + README/status
  disclosure. T4 → L2, asked Sandy. Threat model forwarded to the architect (SendMessage) with Lead decisions:
  native response-format (no tools), store:false, local-only status().
- **Sandy, 2026-12-10, verbatim (T4):** "Pick-only + show last 4 (Recommended)". API-key providers are never
  auto-selected; status shows the key's last four. Task 11 is now active.
- architect: plan.md + tasks.md (implementer 11, qa 3). Shared `llm/http_transport.py` (a pure move out of ollama.py),
  `llm/hosted.py` core + 3 vendor modules, native schema fields with no tools, store:false, a 3-attempt retry inside
  one deadline, a local-only status(), model flags, ADR 0007. Default ids gpt-5.6 / gemini-3.8-flash unconfirmed (L1:
  overridable flags; a wrong id fails with copy that names the flag). Task 12 (live smoke, real keys, costs money)
  needs Sandy's OK. Lead accepted.

## Phase 4: Implement
- Dispatch plan: implementer batch 1 (tasks 1–7), then continued via SendMessage for batch 2 (8–11). QA 13–14.
- implementer dispatched: batch 1, tasks 1–7.
- **Sandy, 2026-12-10, verbatim (task 12):** "Run it with my stored keys (Recommended)". The live smoke runs
  before the PR. Vendors without a stored key are skipped and noted.
- implementer batch 1: DONE tasks 1–7. Gate green (pytest 3392 passed / 72 skipped, ruff, black, mypy). Ollama tests
  unedited. Ten minor deviations (extra Vendor fields, a stricter pre-send URL check, the OpenAI quota check also
  reads error.type), all accepted, L0/L1. Flag for UX: the BAD_MODEL copy wording.
- implementer continued (SendMessage): batch 2, tasks 8–11 + writing the live smoke test (task 12 file only).
- implementer batch 2: DONE tasks 8–11, task 12 written. Gate green (pytest 3504 passed / 75 skipped; ruff, black,
  mypy; web 179, lint, typecheck). Deviation accepted (L1): the web picker's defaultProvider() also skips pick-only
  ids, otherwise the UI would have auto-picked a hosted provider by id and bypassed T4. Note 3 accepted (L1): a
  key rejected by the vendor stays unavailable even when chosen by name, until a new key is saved or the reviewer
  restarts. Fails safe, and the README says so.
- Lead ran task 12 (live smoke, Sandy approved): all 3 SKIPPED because no key is saved in the runner's key
  store. Issued HUMAN ACTION REQUIRED. Not using the Lab_1/.env Gemini key: Sandy didn't authorize storing it.

## Phase 5: Verify
- qa-tester dispatched: tasks 13–14 (the e2e spec per AC, the demo GIF, screenshots, verification.md).
- security-reviewer dispatched (audit) in parallel: implementation vs threat model; T4 pick-only on every path.
- ux-language-advocate: queued until QA's screenshots exist.
- security-reviewer (audit): CLEAR, not blocking. 2 LOW: S1 (`prev eval` with a named API-key provider doesn't show
  the key's last four), S2 (a pre-send check failure is logged as "unreadable"). T1–T10 and L1–L12 verified closed.
  Lead saved the report to security-audit.md. S1 and S2 go to the implementer after QA returns, so QA's gate run
  isn't racing edits.
- qa-tester hit its 40-turn limit (PARTIAL); continued via SendMessage.
- qa-tester: AC1, AC2, AC4, AC5 proven; AC3 partial. D1 (MEDIUM): the web job path flattens rejected-key and quota
  errors into the generic "installed and signed in" copy (jobs.py FAILURE_REASONS). D2 (LOW): the picker isn't
  refreshed after a rejected key. D3 (LOW): the no-choice alert shows the internal id and repeats every hint. Full
  Playwright run stopped by low memory on the machine (not a test failure); still to do. Demo GIF + 7 screenshots done.
- ux-language-advocate dispatched (review): screenshots + copy, with exact wording for D1–D3.
- Next: one implementer fix round covering D1–D3 + S1, S2 + the UX findings; then QA re-checks AC3 and runs the full
  Playwright suite one spec file at a time.
- ux-language-advocate: CHANGES_NEEDED. 3 BLOCKING (= D1–D3, with exact wording), 6 SHOULD (copy: name the vendor
  console, Google vs Gemini, flags described as startup settings, stale alert), 3 NIT. Saved to ux-review.md.
- Fix round 1 → implementer (SendMessage): UX B1–B3, S1–S6, N1–N3 + security S1, S2. Lead constraint on B1: pass through
  fixed copy only, with a canary test. Skipped docs/domain.md (out of scope, L1).
- implementer fix round 1: DONE. B1: `fixed_copy` flag + PASSTHROUGH_CODES, with a 10-case canary test; B2 provider
  reload; B3 a page-side guard + hint; S1–S6, N1–N3; security S1 (eval prints the last four), S2 (logged at ERROR as
  unsafe_request). Gate green: pytest 3552/75 skipped, ruff, black, mypy, vitest 185, lint/typecheck/prettier;
  e2e api-key-adapters 5/5.
- Re-check: qa-tester continued (AC3 page path, full Playwright run one file at a time, GIF re-recorded);
  security-reviewer continued (scoped re-audit of the passthrough). UX re-check after QA's final screenshots.
- security-reviewer re-audit: CLEAR. B1 passthrough verified (fixed_copy set only from the copy tables; {model} from
  config only; canary test over 10 cases). S1 and S2 closed. 1263 scoped tests passed.
- ux-language-advocate re-check: PASS. All B/S/N findings closed. One new optional NIT: QUOTA says "Your Gemini account"
  → use {company}. The Lead applies it after QA finishes, so QA's gate run isn't racing an edit.
- qa-tester re-check: AC1–AC5 proven (AC3 now on the page path too). Gate green. Playwright 41/42, one file at a time;
  the one failure is E1 (ollama-adapter AC4 needs a machine without Ollama, and Ollama is installed here). Not #22;
  follow-up #67. Demo re-recorded. QA's cleanup stopped 4 python processes matching `prev serve` or the fixtures
  without logging their command lines. Flagged to Sandy in the brief.
- Lead: applied the UX QUOTA nit ({company}); tests/llm + test_reviews_api 1035 passed; ruff, black, mypy clean.
- Lead re-ran the live smoke: still 3 skipped (no key saved). Shipping with the defaults marked unconfirmed in the PR.
- review.md written: no open blocking finding.

## Phase 6: Ship
- Committed a7d09db on feature/22-api-key-adapters, pushed. Demo published to pr-media 5bfabc8.
  GIF: https://github.com/sandythomas1/pr-evidence-reviewer/blob/5bfabc87aac667c7175a8023b3c96b527cddd4e8/api-key-adapters/api-key-adapters.gif?raw=true
- PR #68 → dev (non-draft, standing rule). Board: #22 → Agent Review. Follow-up #67 filed (E1).
- CI: the Web UI job fails exactly as on dev b90cc3e (pre-existing #53). Waiting on the Python jobs.

## Phase 7: Learn
- Lessons appended: "A pick-only server rule is bypassed by a UI that preselects by id"; "Agent cleanup by
  command-line match can kill the user's own server".
- Routing review: all 5 roles added value. The security threat model drove 3 HIGH design fixes before any code;
  the UX review turned QA's D1–D3 into exact wording. No wasted spawn. A miss: QA's 40-turn limit was too small for
  e2e + GIF + the full suite; split those across two dispatches next time.
- Roster: architect, security-reviewer (threat model, audit, re-audit), implementer (batch 1, batch 2, fix round),
  qa-tester (2 passes), ux-language-advocate (review, re-check). Dispatches: 11 (5 spawns + 6 continuations).
