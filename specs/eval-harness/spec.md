# Spec: Evaluation harness and metrics (#29)

> **Phase:** Specify · **Status:** approved (Lead, overnight run 2026-12-07) · **Owner:** Lead · **Date:** 2026-12-07
> Depends on #18 (assess claims) and #23 (deep review), both in `dev`.

## Problem
There's no way to measure whether the reviewer's verdicts are right. The final report needs honest numbers:
how often a verdict agrees with a human-checked label, how often the tool calls a claim supported when it
isn't (false reassurance — the failure that matters most for a "you decide" tool), how many unsupported
claims it catches, how long a review takes, and whether deep review beats standard review.

## Goals
- `prev eval` runs the reviewer over labeled cases and writes a metrics report per provider and mode.
- Tuning and held-out cases never mix; private cases never leak outside `evals/private/`.

## Non-Goals
- Labeling cases (#30). The labeled public set lives on the local `feature/30-public-eval-labels` branch and is
  **not** part of this change; tests use small synthetic cases.
- Evaluating claim extraction quality (gold claims are fed straight to the assessor; see FR3). Follow-up.
- A web UI for results; LLM-as-judge; statistical significance tests beyond what's stated.

## Functional Requirements
1. **Case format.** A case is one JSON file, compatible with the public set's schema (see
   `evals/public/README.md` on branch `feature/30-public-eval-labels`, and the pydantic models in that branch's
   `tests/evals/test_public_labels.py`): `case_id`, `repo`, `number`, `url`, `license`, `language`, `title`,
   `base_sha`, `head_sha`, `merged_at`, `split` (`tuning`|`heldout`), `claims[]` (each `id`, `quote`, `statement`,
   `kind`, `verdict`, `diff_only_verdict`, `rationale`, `evidence[]`, `confidence`), `labeler`, `labeled_at`,
   `verification_status`, `owner_reviewed`, optional `labeler_notes` and `verification`. The schema moves into
   `src/` (strict pydantic, extra fields refused) so the harness and #30's tests can share it.
   Case sets: `evals/public/cases/` (committed) and `evals/private/cases/` (gitignored), each with a `split.json`.
2. **Split discipline.** `prev eval --split tuning|heldout` (default `tuning`). A case whose `split` disagrees with
   its set's `split.json` is an error, not a silent pick. Held-out runs must be explicit.
3. **What is run.** For each case: fetch the PR snapshot at its URL; if the snapshot's head commit isn't the
   case's `head_sha`, the case is **skipped** with that reason (never scored against a different commit). Then
   assess the case's gold claims (quote, statement, kind) with the chosen provider and mode through the same
   code path the app uses (`review.pipeline.run_review`). Claim extraction is not run.
4. **Owner review gate.** By default only cases with `owner_reviewed: true` are scored. `--include-unreviewed`
   scores the rest too, and then every report states prominently that the labels are **provisional** (not owner
   reviewed) and how many cases that covers.
5. **Metrics** per (provider, mode), overall and per language:
   - **Agreement:** share of scored claims whose verdict equals the gold `verdict`; plus a 3×3 confusion matrix
     (gold × predicted over supported / contradicted / insufficient_evidence) and a separate count of
     `analysis_failed` (excluded from agreement's denominator, reported as its own rate).
   - **False reassurance:** claims predicted `supported` whose gold verdict is not `supported`, as a count and as a
     share of gold-not-supported claims. Lower is better; the headline safety number.
   - **Unsupported claims caught:** of gold-not-supported claims, the share predicted not-`supported`
     (contradicted or insufficient_evidence; `analysis_failed` counts as not caught).
   - **Diff-only baseline:** the same agreement computed against `diff_only_verdict`, so the report shows whether the
     tool's answers track the full-evidence label or the diff-only one.
   - **Review time:** wall-clock seconds per case (median and max) and total.
   - Counts: cases scored / skipped (with reasons) / errored, claims scored.
6. **Comparison.** `--mode standard|deep|both` (default `standard`). With `both`, the report puts the two modes'
   metrics side by side for the same cases.
7. **Report.** Writes Markdown + JSON (`<timestamp>-<provider>-<mode>-<split>.{md,json}`) to
   `evals/public/results/` for public cases, and to `evals/private/results/` whenever any private case is in the
   run. Per-claim rows (case id, claim id, gold, predicted, time) are in the JSON. A private run's report content
   never goes anywhere else: not stdout (stdout prints only the path and the headline aggregate numbers),
   not logs (log lines carry case counts and ids only for public cases), not committed files.
8. **Failures.** A provider error, GitHub error or timeout on one case marks that case errored (reason class only,
   no PR text) and the run continues. Ctrl-C stops cleanly and writes nothing partial as if it were complete.
9. **CLI.** `prev eval [--cases public|private|<dir>] [--split ...] [--mode ...] [--provider <id>] [--include-unreviewed] [--limit N]`
   with help text, exit code 0 when the run completes (even with skipped/errored cases), non-zero on bad input.

## Non-Functional Requirements
- **Security/privacy:** private case content (PR text, quotes, repo names) is never written outside
  `evals/private/`, never logged, never echoed. Treat case files and PR content as untrusted input (strict schema).
  Never executes PR code (same review path as the app).
- **Testability:** the runner takes injected snapshot source / providers so tests run with fakes, no network.
- **Reproducibility:** the report records provider id, model, mode, split, case ids, label status, prev version,
  and the git commit of the tool if available.

## Acceptance Criteria (from #29)
- AC1 Case format under `evals/public/` and the gitignored `evals/private/`.
- AC2 Tuning cases kept separate from evaluation (held-out) cases.
- AC3 `prev eval` writes a metrics report per provider and mode (agreement, false reassurance, unsupported caught,
  review time; standard vs deep comparison).
- AC4 No private case content ever written outside `evals/private/`.
