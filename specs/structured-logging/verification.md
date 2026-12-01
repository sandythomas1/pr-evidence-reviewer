# Verification: Structured logging with secret redaction (#9)

> **Phase:** Verify · **Date:** 2026-11-30 · QA agent (overnight run) · Branch `feature/9-structured-logging`
> Run on Windows 11 after the implementer's security-fix edits had settled (no source change for 2+ minutes).

## Acceptance criteria

| AC | Test(s) / evidence that prove it | Command | Result | Evidence |
|---|---|---|---|---|
| AC1 Logging is configured once at startup; lines are JSON with level, logger, message and review id | `tests/observability/test_logging.py`: `test_each_record_is_one_json_line_with_the_core_fields`, `test_lines_written_inside_a_review_carry_its_id`, `test_configuring_twice_adds_no_duplicate_handler`, `test_uvicorn_loggers_go_through_the_json_handler[*]`; `tests/test_cli.py` (serve calls `configure_logging`); `tests/observability/test_logging_integration.py::test_a_real_uvicorn_access_log_is_json_and_carries_the_review_id`; e2e `AC1 · logging is configured once…` (real `configure_logging()` called twice → 1 root handler, every stderr line parses as JSON with `ts` (UTC, ms, `Z`), `level`, `logger`, `message`, `review_id`) and e2e AC5 (every line `prev serve` writes, except its plain-text banner, parses as JSON, including `uvicorn.error` startup lines) | `uv run pytest`; `cd web; npx playwright test e2e/structured-logging.spec.ts` | PASS | GIF 0–5 s; transcript shows two real JSON lines, the second with `review_id: demo-review-0001` |
| AC2 Masks GitHub tokens (`gh[pousr]_…`, `github_pat_…`), Anthropic/OpenAI/Gemini keys and `Authorization` headers, including inside exception text | `tests/observability/test_redaction.py` (each key shape, header forms, no fragment survives); `test_logging.py::test_secrets_in_formatted_args_are_masked[*]`, `test_secrets_in_exception_text_are_masked[*]`, `test_secrets_in_extra_fields_are_masked_at_any_depth[*]`, `test_secrets_in_stack_info_are_masked`; new `test_logging_integration.py::test_an_exception_carrying_a_fine_grained_token_and_an_auth_header_is_masked`; e2e `AC2 · token and key shapes…` (real process logs a fake `ghp_` token in args, Anthropic/OpenAI/Gemini keys in extras, a Bearer header dict, and `logger.exception` whose message carries a `github_pat_` token and `Authorization: token …`; asserts none of the 6 fake secrets nor their shared body reach stderr and the exact `[REDACTED:<kind>]` markers are present) | as above | PASS | GIF 5–10 s |
| AC3 Known secrets registered at runtime are masked by value | `test_redaction.py::test_a_registered_secret_is_masked_by_value`, `…_overlaps`, `test_the_longer_registered_secret_wins…`, `test_short_secrets_are_refused[*]`, `test_registration_is_safe_from_many_threads`; `test_logging.py::test_a_registered_secret_is_masked`; `tests/github/test_token.py` (gh token provider registers its token); e2e `AC3 · a secret registered at runtime…` (random opaque value registered, logged, absent from stderr, shown as `[REDACTED:secret]`; a 3-char value is refused) | as above | PASS | GIF 10–15 s |
| AC4 Tests prove each pattern is masked and normal text is untouched | Full `tests/observability/` suite (279 tests at verification time incl. `test_ordinary_text_is_untouched[*]`, `test_redaction_is_idempotent`, `test_masking_never_introduces_quotes_or_backslashes`); e2e `AC4 · tests prove…` (PR URL, 40-char SHA, paths, `task-`/`risk-`/`sky-` words logged through the real handler come out byte-for-byte unchanged; runs `uv run pytest tests/observability` and asserts it passes) | as above | PASS | GIF 15–20 s; transcript shows `279 passed` |
| AC5 Every log line written while handling an API request carries that request's review id, and the response returns it in `X-Review-Id` | `tests/test_review_context_api.py` (new id when absent, valid id kept, invalid id replaced and never logged, route log lines in sync and async routes, 4xx/404/500 carry the id, id reset after request, non-HTTP scopes); new `test_logging_integration.py::test_a_real_uvicorn_access_log_is_json_and_carries_the_review_id` (real uvicorn with `log_config=None`); e2e `AC5 · every log line for a request…` (starts real `uv run prev serve --port <free>`, sends `X-Review-Id: demo-review-0005` → echoed in the response and on the `uvicorn.access` JSON line; an invalid id is replaced by a fresh one that appears on its access line, and the raw invalid value never reaches stderr) | as above | PASS | GIF 20–27 s |

**5/5 acceptance criteria proven.**

## Gate (final run)

| Check | Command | Result |
|---|---|---|
| Python tests | `uv run pytest` | 1260 passed, 4 skipped (POSIX-only / admin-only on Windows), 1 pre-existing Starlette `httpx` deprecation warning |
| Lint | `uv run ruff check .` | pass |
| Format | `uv run black --check .` | pass (130 files) |
| Types | `uv run mypy` | pass (56 source files) |
| Web lint | `cd web; npm run lint` | pass |
| Web format | `npm run format:check` | pass |
| Web typecheck | `npm run typecheck` (app + `e2e/`) | pass |
| Web unit tests | `npm test` | 85 passed (7 files); vitest excludes `e2e/` |
| Web build | `npm run build` | pass |
| e2e | `npx playwright test e2e/structured-logging.spec.ts` | 5 passed |
| Demo recording | `PR_DEMO=1 npx playwright test … --config playwright.demo.config.ts` | 5 passed |

Coverage: n/a (the project has no coverage tool configured).

## Demo

`specs/structured-logging/demo/structured-logging.gif` (27 s, 3.6 MB, 1280 px, 10 fps) and the full-quality
`structured-logging.webm`. Not published (the Lead publishes at PR time). Frames checked: AC2 (masked markers,
traceback last line), AC3 (registered value masked, short value refused), AC5 (response header and the
`uvicorn.access` JSON lines carrying `demo-review-0005` and the fresh id). Only fake, runtime-built secrets
appear; none is shown unmasked.

Display note: the pr-demo overlay applies its own redaction, so in the GIF the `Authorization` values read
`[redacted]` rather than the app's `[REDACTED:authorization]`. The transcript states this, and the e2e
assertions check the app's raw output, not the overlay.

## Findings (not fixed; production code is out of QA scope)

- **Low — closing punctuation swallowed after an Authorization credential.**
  `src/pr_evidence_reviewer/observability/redaction.py:78`: the credential class `[^\s"'\\,;{}\[\]]+` does not
  exclude `)`, so `(Authorization: token abc)` becomes `(Authorization: token [REDACTED:authorization]` and the
  closing parenthesis is lost. It errs on the safe side (over-masking, no leak) and only affects readability.
- **Info — `npm audit`** reports 1 critical (`cross-spawn` via `eslint`) and 7 moderate (`minimatch` via
  `typescript-eslint`) advisories. All predate this branch; `@playwright/test@1.65.1` adds none.
