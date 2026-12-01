# Review: Owner-only API key store (#21)

> **Phase:** Review · **Date:** 2026-12-01 · Lead consolidation (overnight run)

## Reviewers
- **qa-tester:** PASS, 4/4 ACs on Windows (see verification.md).
  - pytest: 1786 passed, 20 skipped. 19 of the skips are POSIX-only and **pending the ubuntu/macOS CI jobs**; the other is an existing Windows symlink test.
  - ruff, black, mypy, the web gate and Playwright 16/16 all pass.
  - Added `tests/test_keys_refused_file.py`: a PUT or DELETE against a widened file gets 409 and leaves the file unchanged, and startup with a widened file keeps running.
  - Q1 (LOW, open): see Findings.
- **security-reviewer:**
  - **Threat model (before code):** no Critical or High. 5 MEDIUM:
    - T1: X-Forwarded-For could fake a loopback peer.
    - T2: the Vite proxy rewrote Origin.
    - T3: key bytes were written before owner-only was confirmed.
    - T4: the Origin check repeated the Host header.
    - T5: 422 errors could leak a key into the logs.
  - It also listed 10 LOWs. Every Medium and every fixable LOW was folded in before or during coding. T2, T11 and T15 are documented in ADR 0005 and the #31 handoff.
  - **Audit:** not blocking. Every claimed fix (T1, T3–T10, T12–T14) was verified in code, each with a pinning test. It found 5 LOWs (F1–F5), all fixed in review fix loop 1.
- **Lead diff review:**
  - Keys never leave the store except as `last_four`.
  - Every write goes through the peer, header and Origin guard.
  - The file's ACL/mode is created owner-only at creation and checked before the first byte.
  - The read refuses links, swaps and wider files without quoting contents.
  - Keys are registered with the redactor before any write and on every load.
  - No new dependency.

## Findings
| Sev | Finding | Resolution |
|---|---|---|
| MEDIUM | T1, T3, T4, T5 (threat model) | Fixed before shipping, each with a pinning test; verified by the audit. |
| MEDIUM | T2: the #31 Vite dev proxy must not rewrite a foreign Origin | Open for #31 (documented in ADR 0005 and plan.md). Today it fails closed: Vite rewrites Host but not Origin, so a write through :5173 is refused. |
| LOW | F1: the 422 message echoed extra field names, so `{"<key>": 1}` returned the key (FR4) | Fixed. An unexpected field is named "unexpected field". Test with a canary field name. |
| LOW | F2: the README curl example put the key in argv and shell history | Fixed: the sh form uses stdin (`read -rs` … `--data-binary @-`), and the PowerShell form uses `Read-Host -AsSecureString`. |
| LOW | F3: the stale-temp sweep could raise PermissionError and stop startup | Fixed: it never raises. Tests cover the sweep and `load()`. |
| LOW | F4: an unhandled 500 had no `no-store` or security headers | Fixed for every 500 in the `unexpected_error` handler. Test with a raising store. |
| LOW | F5: on a umask-002 Linux box, GET returned a 409 before any key existed | Fixed: `dir_wider` applies only once the key file exists, and `set` tightens the folder (plan.md updated). POSIX test pending CI. |
| LOW | Q1: `structured-logging.spec.ts` and `ollama-adapter.spec.ts` start `prev serve` with default Settings. Since this PR the runner loads keys at startup, so the full Playwright run reads the real per-user `ai_keys.json` (read-only) and sweeps stale `.ai_keys.json.*.tmp` there. | Follow-up: start those servers with a temp data dir (fixture `base_settings`, or a `--data-dir` flag). Nothing is written or logged. |
| LOW | T6–T10, T12–T14 (threat model) | Fixed, each with a test. |
| ACCEPTED | R1 no local auth (another account on this machine can set a key over loopback), R2 no encryption at rest, R3 old bytes in freed blocks, R4 two runners on one data dir = last writer wins, macOS extended ACLs, T15 | Recorded in ADR 0005. A per-launch session token for write routes is the recommended follow-up to R1. |
| DEFERRED | Task 7: move five existing modules onto the shared owner-only helpers | Lead (L1): out of #21's ACs. Follow-up. |

The 16 new POSIX permission tests ran nowhere tonight (Windows box). The ubuntu/macOS CI jobs on this PR are their first run.
