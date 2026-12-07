# Plan: Evaluation harness and metrics (#29)

> **Phase:** Plan · **Status:** draft · **Date:** 2026-12-07 · Architect (overnight run)
> Derived from `spec.md` (FR1–FR9, AC1–AC4). L1 decisions are marked **L1** with the rejected alternative.

## Summary
A new package `pr_evidence_reviewer/evaluation/` and a `prev eval` subcommand. It loads a case set (strict pydantic,
moved from #30's test file), checks every case against `split.json` before any network call, then runs the cases one
at a time. For each case it fetches the snapshot, skips it on a head-SHA mismatch, and feeds the gold claims to
`review.pipeline.run_review` for each requested mode. Pure functions compute the metrics, and a writer emits
`<ts>-<provider>-<mode>-<split>.{json,md}` atomically. One module, `boundary.py`, decides from the case set alone where
results, caches and temp files go and whether case ids may be logged, so nothing private leaves `evals/private/`.

## Architecture
```
prev eval (cli.py) -> evaluation/command.py
  case_sets.load(CaseSelector) -> CaseSet{visibility, cases, split}   (all validation; exit 2 on error)
  boundary.policy(case_set, settings) -> OutputPolicy{results_dir, settings', temp_dir, log_ids}
  runner.EvalRunner(env, policy.settings).run(cases, modes, provider) -> list[CaseOutcome]
      per case: snapshot_source.fetch_snapshot -> head check -> per mode: run_review(...) timed
  metrics.summarize(outcomes) -> ModeResult per mode     (pure)
  report.write(EvalReport, policy.results_dir) -> paths; report.headline(...) -> stdout
```
- `evaluation/cases.py`: schema. `Evidence`, `LabeledClaim`, `Dispute`, `Verification`, `EvalCase`, `SplitFile`,
  copied from #30's `test_public_labels.py` with every validator (extra="forbid", frozen). **L1:** the permissive-
  license allowlist becomes `check_public_policy(case)`, applied only to the public set, because private repos aren't
  permissively licensed. Rejected: one model for both, which would refuse every private case. Everything else,
  including the py/ts/go language set and the `case_id` pattern, stays identical, so #30's tests can import it later.
- `evaluation/case_sets.py`: `--cases public|private|<dir>` resolves to a root holding `cases/*.json` and `split.json`.
  It fails as `EvalInputError` (exit 2) on: a missing root, `cases/` or `split.json`; a file name that isn't
  `<case_id>.json`; a case missing from `split.json`, or a `split.json` entry with no file; a case `split` that
  disagrees with `split.json` (FR2); or a schema error. It then filters by `--split` (default `tuning`), applies the
  owner gate (FR4: unreviewed cases become `skipped: not_owner_reviewed` unless `--include-unreviewed`), and applies
  `--limit` in `case_id` order.
- `evaluation/boundary.py`: the private-data boundary (see Security & Privacy).
- `evaluation/runner.py`: `EvalEnvironment` (snapshot_source, providers, archive_source) is the test seam (NFR
  Testability). The runner builds the `CheckoutCache`, `PacketStore` and deep semaphore inside the running loop the way
  `api/app.py`'s lifespan does, and sweeps stale worktrees first. **L1:** cases run sequentially, so review times
  mean something and deep's one-at-a-time limit holds. Rejected: concurrent cases, which are faster but skew timing.
- `evaluation/metrics.py`, `evaluation/report.py`: pure. `evaluation/command.py`: the orchestration and exit codes
  that `cli.py` calls.
- `llm/selection.py` gains `default_providers(settings)`, moved from `api/app.py` (which then imports it), so the CLI
  and the app build the same providers without the eval package importing the API layer.
- `config.Settings` gains `evals_dir: Path`, defaulting to `<repo>/evals` like `web_dist`. Tests pass `tmp_path`.

## What is run (FR3, FR6, FR8)
- Gold claims map to `domain.claims.Claim(id, quote, statement, kind)`. Claim extraction is never called.
- If `snapshot.head_sha != case.head_sha`, the case is `skipped: head_sha_mismatch`. It's never scored.
- Modes are `standard` / `deep` / `both`. The snapshot is fetched once per case and shared by both modes.
- **L1:** with `both` and no `--provider`, the deep provider is resolved first and its id is pinned for standard, so
  both columns come from one provider. Resolution errors (unknown, not ready, deep unsupported) exit 2 before any case.
- Each case's review time is `monotonic()` around `run_review` for one mode (an injected clock). Fetch time is
  excluded. **Trade-off:** in `both`, the second mode (deep) reuses the checkout the first mode warmed. The report
  states this.
- Errors: `Exception` from fetch or review gives `errored`, with a reason class only: `ReviewerError.code`, then
  `timeout` for `TimeoutError`, then `unexpected_error`. The exception text is never kept. A `VerdictSet` where every
  claim is `analysis_failed` (how StandardReview reports a provider failure) is errored with reason
  `all_claims_failed`. Partial `analysis_failed` stays scored (FR5). A missing verdict for a claim counts as
  `analysis_failed`.
- **L1 (paired rule):** with `both`, a case is scored only if both modes scored it. Otherwise it's errored in both
  modes; the failing mode gets the real reason and the other gets `paired_mode_errored`. This makes the side-by-side
  cover "the same cases" (FR6). Rejected: per-mode case sets, which make the comparison incomparable.
- Ctrl-C: `KeyboardInterrupt` reaching `command.py` prints `Interrupted: no report written.` to stderr and returns
  130. Reports are written only after every case finishes. Cancellation already kills provider process trees and
  deep working copies.

## Metrics (FR5): code-level definitions
Per mode, over scored cases. Let `S` be the scored claims, `P` the predicted status, `G` = `verdict`,
`D` = `diff_only_verdict`, `F = {c in S : P = analysis_failed}`, `A = S - F`, `N = {c in S : G != supported}`.
A `Ratio` is `{count, of, rate}`, where `rate = count/of` and `None` when `of = 0`. It's never reported as 0.
- `agreement = Ratio(|{c in A : P = G}|, |A|)` · `diff_only_agreement = Ratio(|{c in A : P = D}|, |A|)`
- `analysis_failed = Ratio(|F|, |S|)` · `confusion[g][p] = |{c in A : G=g, P=p}|`, a 3×3 grid with every cell present
- `false_reassurance = Ratio(|{c in N : P = supported}|, |N|)` (the headline safety number, lower is better)
- `unsupported_caught = Ratio(|{c in N : P in {contradicted, insufficient_evidence}}|, |N|)`. This means
  `false_reassurance.count + unsupported_caught.count + |N ∩ F| = |N|` (a property test).
- `review_seconds = {median: statistics.median, max, total, cases}` over the scored cases' times, `None` when empty.
- `counts = {selected, scored, skipped, errored, claims_scored}`, plus `skipped[]`/`errored[]` as `{case_id, reason}`.
- Everything is computed `overall` and `by_language[language]` with the same function on a filtered list.
- No significance tests. The `count/of` beside every rate is the small-sample honesty the spec asks for.

## Report (FR7, NFR Reproducibility)
- File stem `YYYYMMDDTHHMMSSZ-<provider_id>-<standard|deep|both>-<split>`. Provider ids are registry ids, already
  validated. Writes are atomic: both `.tmp` files go in the results dir, then `os.replace`, and a `finally` removes
  any leftover `.tmp`.
- JSON is the pydantic model `EvalReport`: `schema_version: 1`, `created_at`, `prev_version`, `tool_commit`
  (`git rev-parse HEAD` in the package's repo, run with an argument list and a 5 s timeout, `None` on any failure),
  `provider`, `model` (the first non-null `VerdictSet.model`), `modes`, `split`, `case_set: public|private` (**never
  a path**, since a custom dir's path can name a private repo), `labels: {status: owner_reviewed|provisional,
  unreviewed_scored}`, `case_ids`, and `notes` (warm-cache note), plus `results[mode]: {counts, skipped, errored,
  overall, by_language, claims[]}`. The claim rows are `{case_id, claim_id, language, gold, diff_only, predicted,
  seconds}`.
- Markdown is a provisional banner first (FR4), then a metadata table and a headline table. With `both`, the headline
  table puts metrics in rows and `standard | deep` in columns (FR6). After that come confusion matrices, a
  per-language table, and the skipped and errored lists. There are no per-claim rows; those are in the JSON only.
- stdout: the two paths, a `PROVISIONAL` line if applicable, and per mode one line: agreement, false reassurance,
  unsupported caught (each `rate (count/of)`), median and max seconds, and scored/skipped/errored counts. Nothing
  else, for public and private alike.

## CLI (FR9)
`prev eval [--cases public|private|DIR] [--split tuning|heldout] [--mode standard|deep|both] [--provider ID]
[--include-unreviewed] [--limit N]`. The defaults are `public`, `tuning` and `standard`, and `--limit` takes a
positive int. Exit codes: 0 when the run completes (even with skipped or errored cases, or zero scored), 2 for bad
input (argparse, `EvalInputError`, provider resolution), 1 for an unexpected failure or a failed report write, and
130 when interrupted. `cli.main` gains the keyword seam `eval_environment: Callable[[Settings], EvalEnvironment]`
(default: `GitHubClient(GhCliTokenProvider())`, `default_providers`, `GitHubArchiveSource`). The command calls
`quiet_http_loggers()`, because httpx logs request URLs, which hold the owner/repo, at INFO.

## Security & Privacy (AC4, NFR)
`boundary.policy(case_set, settings)` is the only place paths are decided:
- **Visibility:** a set is `public` only when its resolved root equals `(evals_dir/public).resolve()`. `private` and
  any other `<dir>` are private. This **fails closed**.
- **Results:** public goes to `evals/public/results/`. Private goes to `evals/private/results/`, even when the cases came
  from an outside dir. The result path is asserted `is_relative_to((evals_dir/private).resolve())` after resolve.
- **Work files:** for private runs, the returned `Settings` has `cache_dir = evals/private/.work/cache` and
  `data_dir = evals/private/.work/data`, so checkouts, evidence packets and deep worktrees stay inside. `command.py`
  sets `tempfile.tempdir` and `TMP`/`TEMP`/`TMPDIR` to `evals/private/.work/tmp` for the process (`cli_env` passes
  these to provider CLIs), so the providers' transient temp dirs stay inside too.
- **Logs:** harness log lines carry mode, status and reason, and `case_id` only when `policy.log_ids` (public). They
  never carry exception text or `exc_info` for case errors. Existing review, checkout and LLM log lines carry codes and
  counts only (checked), and the AC4 test proves it end to end.
- **Echo:** schema errors print `loc` and error `type` (`errors(include_input=False)`). For private sets the file is
  named by index (`case file 3 of 12`), not by name, because the name is the case_id, which holds the repo name.
  Unexpected failures in a private run print `Eval failed (<ExceptionClass>)` with no traceback; public runs use
  `logger.exception` (redacted).
- Untrusted input: strict schema with extra fields refused, `parse_pull_request_url` on `case.url`, and PR content
  only through the existing review path (never executed, citations validated).
- `evals/private/` is already in `.gitignore`. A repo test asserts it stays there.
- **Residual risk:** a provider CLI's own state outside our temp dir (vendor logs) is outside our control, the same as
  any normal review. Sending PR content to the chosen provider is inherent to evaluation. Both are noted in
  `evals/README.md`.

## Stack, deployment, observability
Python only, with no new dependencies (`statistics`, `tempfile`, `subprocess` from the stdlib; `hypothesis` is already
a dev dependency). Deployment target: none (local CLI). Logs: `Eval run started/finished` (counts and modes), and
`Eval case finished` (mode, status, reason, plus `case_id` for public runs only). Docs: a new `evals/README.md`
covering the layout, `split.json`, the commands, the metric definitions and the private rules. It deliberately avoids
`evals/public/README.md`, which #30 owns.

## Testing Strategy
Unit tests use fakes only, with no network: a fake `PullRequestSource`, a fake provider returning `AssessmentOutput`
per claim id, and `tests/checkout/fakes.FakeArchiveSource`.
- AC1: schema parity tests (valid case parses; extra field, bad enum, evidence shape and verification inconsistency
  refused; license policy public-only); case-set load errors; the `.gitignore` assertion.
- AC2: split filtering, mismatch errors, heldout only when asked, `split` recorded in the report and the file name.
- AC3: hand-computed metrics fixture (confusion, `None` denominators, `analysis_failed` handling, per language, even
  median), the hypothesis partition property, runner skip, error and paired rules, `both` side by side, report
  round-trip.
- AC4: a CLI test with sentinel strings in a private case (repo, title, quotes) and the fake PR body, through the real
  `GitHubClient` over `FakeGitHub`'s mock transport. It asserts no sentinel in stdout or stderr (logs included) and no
  sentinel in any file under `tmp_path` outside `evals/private/`. It also asserts that a custom-dir run writes to
  private results only.
- Ctrl-C: a provider raising `KeyboardInterrupt` gives exit 130 and an empty results dir.
- E2E (QA): `web/e2e/eval-harness.spec.ts` runs `prev eval` through a fixture driver with fakes, one test per AC, and
  produces the CLI transcript for the PR demo.

## Risks & Trade-offs
- **Risk:** today every public case has `owner_reviewed: false`, so a default run scores 0 cases. → That's correct by
  policy. stdout says how many were held back and points at `--include-unreviewed`.
- **Risk:** an installed wheel's `evals_dir` default points into site-packages. → `prev eval` is a checkout-only
  dev command, and `--cases DIR` still works. The README says so.
- **Trade-off:** the paired rule throws away one mode's good result when the other errors, in exchange for an honest
  comparison.
- **Trade-off:** the schema is copied, not shared, until #30 merges and imports it. There are two copies for a while.
- **Trade-off:** Ollama has no `--ollama-model` flag in `eval` (YAGNI, not in FR9). It's unavailable unless a later
  change adds one.

## Skills Consulted
system_design, software_architecture, testing, security (the private-data boundary), technical_writing (report).
