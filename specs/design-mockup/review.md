# Review: design-mockup (#50, trimmed)

Reviewer: ux-language-advocate (review mode), on the mockup source and `docs/design/README.md`. First verdict:
CHANGES_NEEDED (1 blocking, 12 should-fix, 10 nits). After the dispositions below, nothing blocking is open.

| # | Severity | Finding | Disposition |
|---|---|---|---|
| 1 | BLOCKING | "Download feedback as evaluation labels" is eval-harness jargon; for PR reviewers, "labels" means PR labels | Fixed: "Download your feedback", with a hint that says what the file is for |
| 2 | SHOULD | "Runner" is an internal name; users start `prev serve` | Fixed in all six places (Feedback error; Settings banner, rows, hint, status) |
| 3 | SHOULD | Count line differs from the built report | Fixed: "Of 3 claims: …" |
| 4 | SHOULD | "You decide" text differs from the built copy | Fixed: reuses the built text |
| 5 | SHOULD | Save feedback is disabled without saying why | Fixed: "Choose Agree or Disagree, then select Save feedback." |
| 6 | SHOULD | `aria-pressed` promises that a second press clears the choice | Fixed: pressing the chosen button clears it. The README notes a radio group as an alternative for #28 |
| 7 | SHOULD | "…again, or … first" reads backwards | Fixed |
| 8 | SHOULD | "start page" vs the "New review" nav label | Fixed |
| 9 | SHOULD | Copy has no result message | Fixed: a "Copied." status per row; the failure text is in the README |
| 10 | SHOULD | Check again has no in-progress state | Fixed: busy state, then "Checked at 10:53. 2 of 5 ready." |
| 11 | SHOULD | Add key suggests keys work before #22 | Fixed: "Keys aren't used for reviews yet." (drop it when #22 ships) |
| 12 | SHOULD | Remove key has no confirm | Deferred to #31, with the confirm copy written in the README's builder notes (not drawn) |
| 13 | SHOULD | Diagram arrows are read before the title | Accepted with reason: the Design type's diagram format paints arrows before cards so cards stay clickable, and every arrow has a name. The same connections are written out in the README and the delta panel |
| 14–20, 23 | NIT | Wording, `aria-current`, breadcrumb `nav`, double announcement, column header, "this computer" | Fixed |
| 21 | NIT | First-run commands in prose | Fixed for `codex login` (now its own command row). URLs stay as plain text in the mockup; #31 should link them |
| 22 | NIT | A `disabled` select leaves the tab order, against the README's focus order | Fixed: `aria-disabled` |

Lead finding (not from the reviewer): the built UI fails AA contrast on dark-mode buttons (2.15:1) and on form-control borders (1.43:1 / 1.92:1). The mockup fixes both. The built UI is filed as #65.
