# Review: Evaluation harness and metrics (#29)

Reviewers: architect (plan), security-reviewer (audit + re-check), qa-tester (verification), Lead.

| # | Source | Severity | Finding | Disposition |
|---|---|---|---|---|
| F1 | Security | HIGH | A bad `split.json` key/value echoed a private case id (repo name) to stderr via pydantic `loc`. | **Fixed**: private sets print `<key>` for every non-field location part. Sentinel tests; re-check CLOSED. |
| F2 | Security | MEDIUM | `OSError`/`RecursionError` on a private case file crashed with the full private path in the crash log. | **Fixed**: label-only errors; fail-closed catch around load, policy and report building (class name only). Re-check CLOSED. |
| F3 | Security | MEDIUM | The Gemini CLI keeps session history under `~/.gemini` (no off switch), so a private run would leave case text outside `evals/private/`. | **Fixed**: private runs refuse `gemini` unless `--allow-provider-history`; it's never auto-picked for a private run. Re-check CLOSED. |
| F4 | Security | LOW | A link in the public set pointing into `evals/private` would run as public. | **Fixed**: links / paths outside `evals/public` refused (tested live with a junction on Windows). |
| F5 | Security | LOW | Model name unescaped in committed Markdown tables. | **Fixed**: cells escape `|` and line breaks. |
| F6 | Security | LOW | Provider CLIs run inside the repo for private runs and might read repo instruction files. | **Deferred** (documented in `evals/README.md`; verify with a live CLI). |
| F7 | Security | LOW | Private repo copies stay in `evals/private/.work/` until the next run's sweep. | **Deferred** (documented: how to delete). |
| F8 | Security | LOW | No size limit on case files. | **Fixed**: > 1 MB refused before reading. |
| F9 | Security re-check | LOW | A refused public link was named by its file name (could be a private id). | **Fixed** by the Lead: named by position; test asserts the name is absent. |
| Q1 | QA | — | 8 strict mypy errors in new tests when checking `src tests` (outside the configured scope, like ~48 older ones). | **Accepted**: the configured gate (`mypy` on the package) is clean. |

No open blocking findings.

Follow-ups: `--ollama-model` for `prev eval` (Ollama can't be chosen yet); score claim extraction separately; #30 adopts
`pr_evidence_reviewer.evaluation.cases` for its label tests and ships the public set; owner review of the labels before
any non-provisional score.
