# Security audit: eval-harness (#29)
Reviewer: security-reviewer (audit mode), overnight run 2026-12-07. Persisted by the Lead (the reviewer is read-only).
Result: FAIL (one HIGH blocks the ship) → routed to implementer, fix round 1.

| # | Sev | Where | Finding | Fix |
|---|---|---|---|---|
| F1 | HIGH (verified) | evaluation/case_sets.py `_detail` + cases.py `assignments: dict[CaseId, Split]` | pydantic `loc` includes dict keys, so a bad `split.json` key or value echoes a private case id (repo name) to stderr. | Visibility-aware `_detail`: for private sets replace non-int, non-field loc parts with `<key>`. Sentinel tests for an invalid key and value. |
| F2 | MEDIUM (verified) | case_sets.py `_read_json`, glob; command.py | `OSError` (permission/sharing lock) and `RecursionError` on a private case file escape to the crash logger with the full private path. | Catch OSError/RecursionError → label-only ValueError; guard glob; fail-closed `except Exception` around load/policy and report building (class name only). Test with a sentinel path. |
| F3 | MEDIUM (verified by docs) | llm/gemini.py, command.py | The Gemini CLI keeps session history under ~/.gemini for 30 days with no off switch → private case content outside evals/private/ (AC4). | Refuse gemini for private runs unless `--allow-provider-history`; exclude it from the automatic first-ready choice for private runs. |
| F4 | LOW | case_sets.py glob, boundary.py | A public case file or cases/ dir linking into evals/private would run as public. | Refuse links / resolved paths outside evals/public for public sets. |
| F5 | LOW | report.py `_metadata`, `_table` | Model name into committed Markdown unescaped. | Escape `|` and newlines in cells. |
| F6 | LOW | command.py private temp workspace | Provider CLIs run from inside the repo might load this repo's CLAUDE.md. | Deferred: documented in evals/README.md; verify with a live CLI later. |
| F7 | LOW | boundary.py `.work/` | Private repo copies stay under evals/private/.work/ until the next eval's TTL sweep. | Deferred: documented in evals/README.md (how to delete). |
| F8 | LOW | case_sets.py `_read_json` | No size limit on case files. | Refuse files over 1 MB with a label-only message. |

Clean: logging on the eval path, quiet_http_loggers ordering, reason-class-only outcomes, private exception printing, report filenames, atomic writes, junction-safe `_inside`, .gitignore coverage, case_id traversal, fail-closed custom dirs, PR code never executed, no new deps.

## Re-check after fix round 1
security-reviewer: PASS. F1, F2, F3, F4, F5, F8 CLOSED (repros re-run, no sentinel in stderr or logs); F6/F7 deferred and documented.
New F9 LOW: a refused link in the public set was named by its file name, which can be a private case id → **fixed** by the Lead (named by position; test asserts the name is absent).
