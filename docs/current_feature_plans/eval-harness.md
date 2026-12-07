# Evaluation harness and metrics (#29)
Branch: feature/29-eval-harness · Lead run: 2026-12-07 (overnight) · Status: in review (PR into dev)
Intent: `prev eval` scores the reviewer's verdicts against labeled cases (agreement, false reassurance,
unsupported caught, review time, standard vs deep), tuning/held-out kept apart, private data stays in evals/private/.
ACs: specs/eval-harness/spec.md AC1–AC4.
Change surfaces: new evals subsystem (schema, runner, metrics, report), CLI subcommand, private-data boundary.
Likely touch points: new src/pr_evidence_reviewer/evals/, cli.py, evals/public/ and evals/private/ READMEs, tests/evals/.
Coordination: #26 (PR #61) is web-only, no overlap. #30 (local branch) will adopt the schema in src/.
