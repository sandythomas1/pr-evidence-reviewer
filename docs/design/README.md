# Design references

| Reference | What it shows | Status |
|---|---|---|
| [`PR_Evidence_Reviewer_Full_Flow.drawio`](PR_Evidence_Reviewer_Full_Flow.drawio) | The original proposal: project flow and architecture (November 2026) | Historical. Where the product differs, the list below says how. |
| [Claude design mockup (#50)](https://claude.ai/artifact/HpCVpUm14Sgbzq1sS3DHkx) | The local-first architecture as built, plus the two screens not built yet: Feedback on verdicts (#28) and Settings and setup checks (#31, #44). Each screen has light, dark and error or empty-state boards. | Current (2026-12-10). The link is private to the owner until shared from the artifact's Share menu. |
| Built UI: Start, Running, Report | The running app, `uv run prev serve` → http://127.0.0.1:8765. Screenshots: [`specs/report-ui/screenshots/`](../../specs/report-ui/screenshots/) | Built (#26). Not redrawn in the mockup. |
| Built UI: Saved reviews | PR #63 (#27) | In review. Not redrawn in the mockup. |

The mockup was trimmed on 2026-12-10 (owner's decision): #26 had already shipped and the 2026-12-07
presentation had passed, so it covers only what is still unbuilt. The spec is in
[`specs/design-mockup/spec.md`](../../specs/design-mockup/spec.md).

## Architecture: what changed from the drawio and ADR 0001

The mockup's first board is the diagram: browser ↔ local runner (`prev serve`, FastAPI on
`127.0.0.1:8765`) ↔ `gh`, the signed-in model CLIs and Ollama ↔ GitHub and the model vendors, with a
"stays on this machine" boundary around everything except GitHub and the vendors.

1. **Where it runs.** The drawio shows a web app with a Python API and a model API. Now one local runner
   serves the UI and does the work on your computer (ADR 0001, decision 1). The hosted site that would pair
   with it comes later and isn't built.
2. **GitHub access.** The drawio says "GitHub API". Now access goes through the user's `gh` sign-in, read-only,
   and no GitHub secret is stored (decision 2). The checkout comes from GitHub's archive at the head commit
   (ADR 0003).
3. **Models.** The drawio says "LLM service / model API". Now it's the CLIs the user is signed into (Claude
   Code, Codex, Gemini CLI), plus Ollama on loopback (ADR 0002, 0004). ADR 0001's API-key adapters are
   still open (#22). The key store they'll use is built (ADR 0005), and the diagram shows that path as planned.
4. **Scope.** The drawio covers Python backend PRs in one repository. Now any repository works, with symbol
   lookup in five languages. Deep review lets Claude Code read the checkout with read-only tools, and Codex
   is refused for deep review (ADR 0006).
5. **Storage.** The drawio has a "lightweight report database". Now saved reviews are kept in SQLite in the
   data folder (#27, PR #63). Feedback (#28) isn't built yet.
6. **Unchanged.** The three verdicts (supported, contradicted, insufficient evidence) and the check of every
   citation against the reviewed commit stay the same. So do these: the PR's code never runs, nothing is
   posted to the PR, and a person makes the approval decision.

## Tokens

The mockup uses the tokens in [`web/src/styles.css`](../../web/src/styles.css), light and dark, with three changes:

| Change | Light | Dark | Why |
|---|---|---|---|
| New `--on-accent` for text on accent fills | `#ffffff` | `#0d1117` | Today dark-mode buttons put white on `#6cb6ff`: **2.15:1**, which fails AA (4.5:1). With `#0d1117` it's 8.81:1. |
| New `--surface` for panels and the feedback box | `#f6f8fa` | `#161b22` | Separates the feedback controls from the verdict. Every text colour still passes on it (see below). |
| Form-control borders use `--muted` instead of `--border` | `#59636e` | `#9198a1` | `--border` is 1.43:1 (light) and 1.92:1 (dark), under the 3:1 that WCAG 1.4.11 needs for a control's boundary. `--muted` gives 6.11:1 and 6.50:1. |

The built UI has the first and third problems today. The fix is #65.

## Accessibility (WCAG AA)

**Contrast** (computed with the WCAG formula from the token hex values):

| Pair | Light | Dark |
|---|---|---|
| Text on background | 15.80 | 16.02 |
| Muted text on background / on surface | 6.11 / 5.74 | 6.50 / 5.94 |
| Links (accent) on background / on surface | 6.67 / 6.27 | 8.81 / 8.05 |
| Text on accent fill (with `--on-accent`) | 6.67 | 8.81 |
| Supported / contradicted / insufficient evidence on background | 5.08 / 5.62 / 5.93 | 8.31 / 7.51 / 9.72 |
| Text on the error and evidence-gap backgrounds | 13.81 / 14.87 | 12.88 / 12.73 |

**Never colour alone.**
- Each verdict badge has an icon and a word: ✓ Supported, ✗ Contradicted, ? Insufficient evidence,
  ! Analysis failed.
- Each setup check does the same: ✓ Ready, ✗ Not signed in, ✗ Not installed, ! Not running, – Couldn't check.
- The chosen Agree or Disagree button is filled and the other is outlined, a lightness difference of 6.67:1
  (light) and 8.81:1 (dark). The buttons carry `aria-pressed`, and pressing the chosen one again clears it,
  as `aria-pressed` promises. The status line says it in words: "Saved: you disagree with this verdict."

**Keyboard focus order, Feedback (#28):**
1. Header: app name, New review, Saved reviews, Settings.
2. The breadcrumb link back to saved reviews (in a `nav` labelled Breadcrumb).
3. Download your feedback.
4. For each claim, in order: its evidence links, then Agree, Disagree, Note, Save feedback.

Save feedback stays in place after a save (`aria-disabled`, not removed), so focus never falls back to
`<body>`, the problem #26's UX review flagged. Until something can be saved, the status line says why:
"Choose Agree or Disagree, then select Save feedback." The result is announced through a `role="status"`
line. A failed save shows only a `role="alert"` message (the status line is left empty, so it isn't read
twice), focus stays on Save feedback, and the choice and note are kept.

**Keyboard focus order, Settings (#31):**
1. Header.
2. Check again.
3. The model provider select. When no provider is ready, or `prev serve` isn't answering, it uses
   `aria-disabled` rather than `disabled`, so it stays in the tab order and its hint says why.
4. Each check's Copy button, only on rows that have a command.
5. The API-key buttons: Replace, Remove, Add key.

Every Copy button is named for its command, for example "Copy the command codex login", and reports
"Copied." (or "Couldn't copy. Select the command and copy it yourself.") in a `role="status"` next to it.
While Check again runs, it is `aria-disabled` and the status reads "Checking GitHub and model providers…".
When the check ends, the status says what it found: "Checked at 10:53. 2 of 5 ready." The
"`prev serve` stopped answering" banner is `role="alert"`.

All buttons and links in both screens are at least 44 px tall.

## Sample data

- Every claim quotes the public PR [pallets/click#3818](https://github.com/pallets/click/pull/3818) at
  commit `fc518e4`, and every citation links to real lines at that commit.
- The verdicts, the feedback and the saved key ending (`7Kq2`) were written for the mockup. They aren't
  output from a real run.
- The mockup shows no tokens, no private repository content and no usernames.

## Notes for the builders of #28 and #31

- **#28:** "Download your feedback" assumes an export that `prev eval` can score. Settle the file shape
  against the eval harness's case format (#29) when building. Agree and Disagree could also be built as a
  radio group under the same legend; either way, keep the keyboard behaviour above.
- **#31:** Remove needs a confirm step, which the mockup doesn't draw: "Remove the Anthropic key ending in
  7Kq2? Reviews that use it will stop working." with the buttons Remove key and Cancel. The API-keys intro
  starts "Keys aren't used for reviews yet." until #22 adds the API-key providers; drop that sentence then. Gemini's "Not signed in"
  row depends on #44. The fix-it wording reuses the runner's existing hints (`gh auth login`,
  `codex login`, `gemini`, `ollama serve`).
