# Review: api-key-adapters (#22)

> Lead consolidation, 2026-12-10. Sources: security-audit.md (audit + re-audit), ux-review.md (review + re-check),
> verification.md (QA, two passes). **No open blocking finding.**

| # | Source | Severity | Finding | Disposition |
|---|---|---|---|---|
| D1 / UX B1 | QA, UX | MEDIUM / BLOCKING | The web job path showed a generic "installed and signed in" for a rejected key and for a used-up quota | Fixed: adapter copy marked `fixed_copy` is passed through for the four `llm_*` codes only, with a 10-case canary test. Security re-audit: CLEAR |
| D2 / UX B2 | QA, UX | LOW / BLOCKING | The picker still showed a rejected provider as ready | Fixed: the provider list reloads after an `llm_*` failure; the choice is cleared and no other provider is picked (T4 holds) |
| D3 / UX B3 | QA, UX | LOW / BLOCKING | The no-choice alert was long, showed an internal id and repeated every hint | Fixed: a page-side guard + hint; shorter server copy |
| UX S1–S6, N1–N3 | UX | SHOULD / NIT | Name the vendor's console, "Google" not "Gemini", flags described as startup settings, a stale alert, BAD_MODEL wording | Fixed; UX re-check PASS |
| UX re-check NIT | UX | NIT | QUOTA said "Your Gemini account" | Fixed by the Lead: `{company}` |
| Sec S1 | Security | LOW | `prev eval` with a named API-key provider didn't show the key's last four | Fixed: printed to stderr, with a test |
| Sec S2 | Security | LOW | A pre-send check failure was logged as "unreadable" | Fixed: logged at ERROR as `unsafe_request` |
| E1 | QA | n/a (environment) | `ollama-adapter.spec.ts` AC4 needs a machine without Ollama, and this machine now has it installed | Accepted: not a #22 change, and CI runners have no Ollama. Follow-up #67 |
| Task 12 | Lead | n/a | Live smoke against real vendors | Pending: no key is saved in the runner yet. The gpt-5.6 and gemini-3.8-flash defaults are unconfirmed; a wrong id fails with copy that names the flag |

Threat items T1–T10 and L1–L12: verified closed (security-audit.md). T4 decided by Sandy: pick-only + last four.
