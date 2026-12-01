# Review: Structured logging with secret redaction (#9)

> **Phase:** Review · **Date:** 2026-12-01 · Lead consolidation (overnight run)

## Reviewers
- **security-reviewer (audit):** PASS WITH FINDINGS. No Critical/High.
- **qa-tester:** PASS, 5/5 ACs proven (see verification.md).

## Findings and resolution
| Sev | Finding | Resolution |
|---|---|---|
| MEDIUM | `sk-`/`sk-ant-` start guard let a key through right after a repr escape (`\n`, `\t`) or a URL-encoded byte (`%3D`), violating AC2 | Fixed (round 1): the start guard also accepts a written escape or `%NN`. Tests per form. |
| MEDIUM (Lead re-check) | `sk-ant-` glued to a word (`key1sk-ant-…`) still leaked | Fixed by the Lead: `sk-ant-` never appears in prose, so it has no start guard. Test added. |
| LOW | Authorization in tuple/bytes, list-valued, URL-encoded, Digest and `x-api-key`/`api-key`/`x-goog-api-key` forms | Fixed (round 1), tests per form |
| LOW | URL secrets: fragment (`#access_token=`), `client_secret`, `apikey`, `signature`, `sig` | Fixed (round 1) |
| LOW | Logging configured only on `serve`; no `captureWarnings`, no excepthooks | Fixed: configured at the top of `main()`, warnings and sys/threading excepthooks routed |
| LOW | uvicorn's own traceback line has `review_id: null` | Accepted, documented in the `review_context` docstring. The app's 500 line carries the id, and there's no double traceback. |
| LOW (QA) | `(Authorization: token abc)` loses its closing `)` | Accepted: it over-masks, so nothing leaks. Revisit if it hurts log readability. |
| INFO | A client can reuse another review's id | Accepted: it's a local single-user tool, and the id is a correlation tag, not an auth token. |
| INFO | `npm audit`: 1 critical (cross-spawn via eslint), 7 moderate | They predate this branch and Playwright adds none. Out of scope. |

No open blocking finding.
