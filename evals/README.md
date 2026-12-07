# Evaluation

`prev eval` runs the reviewer over labeled pull requests and reports how often its verdicts agree with
the labels. It answers four questions:

- How often does a verdict match the human-checked label?
- How often does the tool call a claim supported when it isn't? This is **false reassurance**, the
  failure that matters most.
- How many unsupported claims does it catch?
- How long does a review take, and does deep review beat standard review?

`prev eval` is a command for a source checkout. Its case folders default to `<repo>/evals/`. From an
installed copy, pass `--cases DIR`.

## Layout

| Path | What it is | Committed |
|---|---|---|
| `public/cases/<case_id>.json` | One labeled PR from a public, permissively licensed repository. | yes |
| `public/split.json` | The tuning or heldout split of every public case. | yes |
| `public/results/` | Reports from public runs. | only on purpose |
| `private/cases/<case_id>.json` | Labeled PRs from private repositories. | **never** (gitignored) |
| `private/split.json` | The split of every private case. | **never** |
| `private/results/` | Reports from every private run, and from any `--cases DIR` run. | **never** |
| `private/.work/` | A private run's repository copies, evidence packets and temp files. | **never** |

The case schema is `pr_evidence_reviewer.evaluation.cases.EvalCase`. It's strict: an unknown field is
an error. A case's file name must be `<case_id>.json`. Public cases must also have a permissive license
(MIT, BSD-2-Clause, BSD-3-Clause, Apache-2.0 or ISC).

`split.json` looks like this:

```json
{
  "method": "How the split was made.",
  "ratio_tuning": 0.6,
  "created_at": "2026-11-14",
  "assignments": {"py-example-12": "tuning", "go-example-3": "heldout"}
}
```

Only `assignments` is required. Every case file must appear in it, and every entry must have a case
file. Each case's own `split` must match its entry. Any mismatch stops the run before GitHub is called.

## Commands

```sh
prev eval                                  # public set, tuning split, standard review
prev eval --mode both                      # standard and deep review side by side
prev eval --split heldout                  # the held-out cases; only when you mean it
prev eval --cases private --provider codex
prev eval --include-unreviewed --limit 3   # provisional labels, first three cases
```

| Option | Default | Meaning |
|---|---|---|
| `--cases public\|private\|DIR` | `public` | Which case set. Any folder other than `evals/public` counts as private. |
| `--split tuning\|heldout` | `tuning` | Which cases to run. Tune on `tuning` and report on `heldout`. |
| `--mode standard\|deep\|both` | `standard` | The review to measure. `both` runs the same cases in both modes. |
| `--provider ID` | first ready | `claude_code`, `codex`, `gemini` or `ollama`. With `both`, the first provider that offers deep review is chosen and used for both columns. |
| `--include-unreviewed` | off | Also score cases that aren't owner reviewed yet. The report is then marked **provisional**. |
| `--limit N` | all | Run at most N cases, in case id order. |
| `--allow-provider-history` | off | Let a private run use a provider that keeps its own session history outside `evals/private/` (Gemini). |

Exit codes: `0` when the run completes, even if cases were skipped or errored. `2` for bad input: a case
set that doesn't check out, a bad option, or a provider that can't be used. `1` when something
unexpected fails or the report can't be written. `130` when interrupted with Ctrl-C. Nothing is
written then.

## What a run does

1. It checks every case in the set, whichever split was asked for.
2. It keeps the asked-for split. Unless `--include-unreviewed` is given, it holds back cases whose
   `owner_reviewed` is `false`, and reports them as skipped (`not_owner_reviewed`).
3. Cases run one at a time. For each case, the run:
   - fetches the pull request;
   - skips the case (`head_sha_mismatch`) if its head commit isn't the labeled `head_sha`;
   - sends the case's labeled claims (quote, statement, kind) to the chosen provider through the
     app's own review path. Claim extraction isn't run.
4. If a case fails, only that case is marked errored. The report gives a reason class, such as
   `github_not_found`, `timeout`, `all_claims_failed` or `unexpected_error`, never the error's text.
   With `--mode both`, a case counts only when both modes scored it. Otherwise it's errored in both,
   and the mode that didn't fail is marked `paired_mode_errored`.
5. It writes `<UTC time>-<provider>-<standard|deep|both>-<split>.md` and `.json`. Then it prints the two
   paths and one line of headline numbers per mode.

## Metrics

Metrics are computed for each mode, over the scored claims S. Call a claim's predicted status P, its
gold `verdict` G and its `diff_only_verdict` D. F is the claims whose P is `analysis_failed`. A is S
without F. N is the claims whose gold verdict isn't `supported`.

| Metric | Definition |
|---|---|
| Agreement | share of A where P = G |
| Diff-only agreement | share of A where P = D. Shows whether answers track the full-evidence label or the diff-only one. |
| Analysis failed | share of S where P = `analysis_failed` |
| Confusion matrix | counts over A, gold by predicted (3×3) |
| **False reassurance** | share of N predicted `supported`. Lower is better. |
| Unsupported caught | share of N predicted `contradicted` or `insufficient_evidence`. A failed claim isn't caught. |
| Review time | seconds of review per scored case, as median, max and total. The time to fetch the PR isn't included. |

Every rate is shown with its count and denominator, such as `25.0% (1/4)`. A rate with nothing to
divide by is `n/a`, never 0. The sets are small, so read the counts, not just the percentages. Each
metric is also given per language.

With `--mode both`, deep review runs second on each case. It reuses the repository copy that standard
review downloaded, so its times leave out that download. The report says so.

## Private cases

- Labeled PRs from private repositories live only in `evals/private/`, which is gitignored. Never copy
  their code, PR text or repository names into committed files, tests, fixtures or issues.
- A private run, meaning `--cases private` or any folder other than `evals/public`, writes everything
  under `evals/private/`. That covers its report, repository copies, evidence packets, deep-review
  working copies, and the temp folder the provider CLIs get.
- What a private run prints is limited to the report paths and aggregate numbers. Its log lines never
  name a case. An error names a bad case file by its position, such as `case file 3 of 12`, and a bad
  field by its location and error type, never by its value. A split.json key is shown as `<key>`,
  because the key is a case id.
- The Gemini CLI keeps a history of every session in your home folder (`~/.gemini`), outside
  `evals/private/`, and it can't be turned off. A private run therefore refuses `--provider gemini`
  and skips Gemini when it picks a provider automatically. Add `--allow-provider-history` to accept
  that the history is kept.
- Two things are outside the harness's control:
  - Evaluating sends each PR's content to the chosen model provider, just as a normal review does.
  - Another provider CLI may keep its own logs outside the temp folder.

  Choose the provider for a private run with both in mind.
- Provider CLIs run from a temp folder under `evals/private/.work/`, which is inside this repository.
  Some CLIs look for instruction files such as `CLAUDE.md` in parent folders, so they might see this
  repository's instructions during a private run. This hasn't been checked with a live CLI yet.
- A private run leaves its repository copies and evidence packets in `evals/private/.work/` until a
  later run's cleanup removes them (after 7 days unused). To remove them now, delete the folder
  after the run, for example `rm -rf evals/private/.work` (PowerShell:
  `Remove-Item -Recurse -Force evals/private/.work`). Reports in `evals/private/results/` aren't
  affected.
- Move a case to `evals/public/` only when its source repository is public and permissively licensed.
