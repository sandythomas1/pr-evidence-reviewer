# Tasks: Evaluation harness and metrics (#29)

> **Phase:** Tasks · **Status:** done · **Date:** 2026-12-07 · Architect (overnight run)
> In each task, write the failing tests first, then the code. Gate per task: `uv run pytest <touched tests> -q`,
> then `uv run ruff check . && uv run black --check . && uv run mypy`. Read the `plan.md` Summary plus the cited
> sections. No real `gh`, `claude`, `codex`, `gemini` or GitHub call in any test: fakes only, and disk tests use
> `tmp_path`. Test cases are synthetic, so don't copy #30's labeled data. Order: 1 → 2 → 3 → 4.

- [x] 1. Case schema, case sets and the private-data boundary.
  - [x] `src/pr_evidence_reviewer/evaluation/__init__.py`, `cases.py`: models from #30's `tests/evals/test_public_labels.py`
        (read-only: `git -C ../internal-pr-tool show feature/30-public-eval-labels:tests/evals/test_public_labels.py`),
        every validator kept, plus `SplitFile`. The license allowlist becomes `check_public_policy`.
  - [x] `evaluation/case_sets.py`: `CaseSelector` → `CaseSet`; the load errors, `EvalInputError`, split filter, owner
        gate and limit; error text uses `loc` and `type` only, and private files are named by index.
        `evaluation/boundary.py`: `OutputPolicy`, visibility (fails closed), results dir with the `is_relative_to`
        assertion, private work `Settings` and temp dir, `log_ids`. `config.py`: `evals_dir`.
  - [x] Tests in `tests/evaluation/test_cases.py`, `test_case_sets.py` and `test_boundary.py`: schema parity, license
        policy for public only, every load error, a sentinel in a private case's invalid field kept out of the error
        text, a custom dir counted as private, private paths under `evals/private/`. Also
        `tests/test_gitignore.py` (`evals/private/` ignored).
  - Done: tests green, gate clean.

  @implementer · FR1, FR2, FR4, FR7 (paths), NFR Security · AC1, AC2, AC4 · plan: Architecture, Security & Privacy

- [x] 2. Runner and metrics. (dep: 1)
  - [x] `evaluation/runner.py`: `EvalEnvironment`, `CaseOutcome`, a sequential runner over `run_review` with gold
        claims. It covers the head-SHA skip, shared snapshot, injected monotonic clock, error reason classes,
        `all_claims_failed`, missing verdict counted as `analysis_failed`, the paired rule, the provider pin for
        `both`, and the stores built as in the app lifespan.
  - [x] `evaluation/metrics.py`: `Ratio`, `Metrics`, `ModeResult` and `summarize`, exactly per the formulas.
  - [x] Tests in `tests/evaluation/test_metrics.py` (a hand-computed fixture, `None` denominators, even median, per
        language, hypothesis partition property) and `tests/evaluation/test_runner.py` (no extraction call, the
        assessor receives the gold quote, statement and kind; mismatch skipped; one case errors and the next is
        scored; paired rule; error text never stored).
  - Done: tests green, gate clean.

  @implementer · FR3, FR5, FR6, FR8 · AC3 · plan: What is run, Metrics

- [x] 3. Report, `prev eval` command and the end-to-end privacy proof. (dep: 2)
  - [x] `evaluation/report.py`: the `EvalReport` model, Markdown renderer, atomic writer, `headline()`, and
        `tool_commit()`. `evaluation/command.py`: orchestration, temp and env redirect for private runs,
        `quiet_http_loggers()`, exit codes, Ctrl-C handling, log lines.
  - [x] `cli.py`: the `eval` subparser with help text and the `eval_environment` seam on `main`. `llm/selection.py`:
        `default_providers` moved from `api/app.py`, which imports it. `evals/README.md` (not `evals/public/README.md`).
  - [x] Tests in `tests/evaluation/test_report.py` (round-trip, file stem, provisional banner, `both` columns, no `.tmp`
        left behind) and `tests/evaluation/test_eval_cli.py`: exit 0, 2 and 130; stdout is paths plus headline only; the
        AC4 sentinel test through `GitHubClient` and `FakeGitHub` with stdout, stderr and a `tmp_path` file scan; a
        custom dir writes private results only. Also `tests/test_cli.py` and the app tests stay green.
  - Done: tests green, gate clean, and `uv run prev eval --help` lists every FR9 flag.

  @implementer · FR4, FR6, FR7, FR8, FR9, NFR Reproducibility · AC3, AC4 · plan: Report, CLI, Security & Privacy

- [x] 4. Verification, e2e and demo. (dep: 3)
  - [x] Full gate: `uv run pytest -q`, ruff, black, mypy, and `npm --prefix web run lint`/`typecheck` if present.
  - [x] `web/e2e/fixtures/eval_harness_demo.py`: writes synthetic `evals/{public,private}` sets into a temp dir and
        calls `cli.main([...], base_settings=Settings(evals_dir=…, cache_dir=…, data_dir=…), eval_environment=…)`
        with `GitHubClient` over `FakeGitHub`, `FakeArchiveSource` and a fake provider with fixed per-claim verdicts
        (the `background_jobs_demo.py` pattern).
  - [x] `web/e2e/eval-harness.spec.ts`, in the style of `background-jobs.spec.ts`. It uses `execFile` with argument arrays
        and one test per AC, each asserting on real output and passing it to `showTranscript`. AC1: a valid run, a
        case with an extra field gives exit 2, and `git check-ignore evals/private/cases/x.json` matches. AC2: the
        default run's report holds tuning ids only, `--split heldout` holds heldout ids only, and a split.json
        mismatch gives exit 2. AC3: `--mode both` writes md and json with agreement, false reassurance, unsupported
        caught, review time and side-by-side columns, matching the fake's expected numbers. AC4: a private run's
        stdout and stderr hold no sentinel, nothing outside `evals/private/` holds it, and public results stay empty.
  - [x] Record the CLI transcript demo per `~/.claude/skills/pr-demo/SKILL.md` ("Non-UI change"). Write
        `specs/eval-harness/verification.md` mapping AC1–AC4 to the passing tests.
  - Done: every AC maps to a green test, and the demo GIF is encoded.

  @qa · AC1, AC2, AC3, AC4 · plan: Testing Strategy, CLI, Security & Privacy

## Verification (maps to spec Acceptance Criteria)
- AC1: T1 schema and case-set tests, `tests/test_gitignore.py`, e2e AC1.
- AC2: T1 split tests, T3 file stem and `split` field, e2e AC2.
- AC3: T2 metrics and runner tests, T3 report tests, e2e AC3.
- AC4: T1 boundary tests, T3 sentinel CLI test, e2e AC4.
