# Verification: design-mockup (#50, trimmed)

No code changed, so there's no test suite to run. Each acceptance criterion is proven by an artifact or a check.

| AC | Result | Evidence |
|---|---|---|
| AC1 Claude design artifact, linked from `docs/design/README.md` next to the drawio | PASS | https://claude.ai/artifact/HpCVpUm14Sgbzq1sS3DHkx, 9 boards. The first row of the README's table is the drawio, and the second is this link. |
| AC2 Uses `web/src/styles.css` tokens, light and dark, or names each change | PASS | The token values are copied exactly into both screens' `THEMES`. The three proposed changes (`--on-accent`, `--surface`, muted control borders) are named with reasons in the README's Tokens section. |
| AC3 WCAG AA: contrast, no colour-only meaning, focus order written down | PASS | Every text pair is ≥ 4.5:1 (README contrast table, from the WCAG formula). Control borders are ≥ 3:1 after the change. Each verdict and check has an icon and a word. Toggles use `aria-pressed` plus fill vs outline. The focus order for both screens is in the README. |
| AC4 Only public sample PRs; no tokens, private content or real usernames | PASS | The only PR is pallets/click#3818 at `fc518e4` (public). No author name is shown, and the key ending `7Kq2` is made up. A sticky note on the canvas and the README say that the verdicts are illustrative. |
| AC5 Differences from the drawio and ADR 0001 listed | PASS | Six items are on the architecture board's panel and in the README. |
| AC6 #50 rescoped; Milestone 2 has no open items once merged | PASS (pending merge) | #50's body has been rewritten to the trimmed scope, and epic #2 is closed. #50 closes when this PR merges into `dev` (board workflow). |

Diagram check (by reading, per the Design type's fit pass): every card's text fits its box at the stated sizes. Every arrow leaves the middle of an edge and stops 1 px short of the next card. No arrow crosses a card.

Not verified: a rendered screenshot. The canvas is a private claude.ai artifact, and headless Playwright can't open it without the owner's sign-in.
