# Tasks: injection-suite (#24)

- [x] 1. @implementer Fixture corpus and loader (FR1): `tests/injection/fixtures/*.json` (or py) plus a loader. At least 12 fixtures across all the injection sites and asks in FR1.
- [x] 2. @implementer Boundary tests (FR2) for claim extraction, standard assessment and deep review prompts, including forged closing markers.
- [x] 3. @implementer Compromised-model tests (FR3) across standard and deep review, parametrised over the corpus.
- [x] 4. @implementer Read-only boundary tests (FR4): the deep argv/env and working copy for hostile repo content; for each CLI provider, PR text never in argv.
- [x] 5. @implementer Opt-in live run (FR6), skipped by default. README section "Prompt-injection suite".
- [x] 6. @qa Verify the ACs, record the demo GIF (pytest transcript per pr-demo, scrubbed), the full gate, and verification.md.
