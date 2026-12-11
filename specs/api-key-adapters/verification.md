# Verification: API-key adapters for Anthropic, OpenAI and Gemini (#22)

> **Phase:** Verify · **Date:** 2026-12-10 · **By:** qa-tester · Branch `feature/22-api-key-adapters`, uncommitted
> working tree. First pass after implementer batches 1–2 and task 11; **re-check after fix round 1** (D1–D3 and the ux-review.md copy).

## Gate

| Check | Command (cwd) | Result |
|---|---|---|
| Python tests | `uv run pytest -q` (root) | PASS: 3552 passed, 75 skipped (live tests incl. the 3 hosted live tests, POSIX-only, Windows symlinks), 1 warning (third-party) |
| Adapter tests under the no-process/no-network guard | `uv run pytest <6 adapter files> -q -p no_exec_no_net` (PYTHONPATH=web/e2e/fixtures) | PASS: `guard: 0 process starts, 0 outbound connections attempted` |
| Lint | `uv run ruff check .` | PASS |
| Format | `uv run black --check .` | PASS: 231 files unchanged |
| Types | `uv run mypy` | PASS: no issues in 86 source files |
| Web lint | `npm run lint` (web/) | PASS |
| Web format | `npm run format:check` | PASS |
| Web types | `npm run typecheck` (app + e2e) | PASS |
| Web unit | `npm test` | PASS: 10 files, 185 tests |
| Web build | `npm run build` | PASS |
| e2e, new spec | `npx playwright test e2e/api-key-adapters.spec.ts` (web/) | PASS: 5/5 |
| e2e, all specs, one file at a time (memory) | `npx playwright test e2e/<file>` (web/), fixture servers checked between files | 41/42. api-key-adapters 5/5 · assess-claims 3/3 · background-jobs 3/3 · deep-review 4/4 · eval-harness 4/4 · injection-suite 5/5 · key-store 4/4 · report-ui 5/5 · structured-logging 5/5 · **ollama-adapter 3/4**: AC1–AC3 pass (incl. the seven-id provider order); AC4 fails on its machine precondition only: it asserts `{ollama_on_path: false, port_11434_listening: false}` and this machine now has Ollama installed (`%LOCALAPPDATA%\Programs\Ollama\ollama.exe`) and running (since 12:52 today). Not a #22 regression: `uv run pytest tests/llm/test_ollama.py -q` → 204 passed. See E1. |
| Demo recording | `PR_DEMO=1 npx playwright test e2e/api-key-adapters.spec.ts --config playwright.demo.config.ts` | PASS: 5/5, re-recorded after fix round 1, encoded with `to_gif.py --from-report` |

Coverage: not configured in this project (n/a).

**No test needs a network or a real key.** Unit tests stub every vendor call with `httpx.MockTransport`
(`tests/llm/hosted_fakes.py`: fake key store, fake clock/sleep/rng, keys built from pieces). The e2e
(`web/e2e/api-key-adapters.spec.ts`) runs `web/e2e/fixtures/hosted_api_demo.py`: `create_app` + uvicorn with the
**real** `HostedApiProvider`s reading the **real** key store in a `mkdtemp` data dir, over an in-process
`MockTransport` fake vendor that answers with each vendor's real reply envelope, is scripted per request
(`script.json`) and records request *shapes* only (`requests.jsonl`: URL, header names, body keys, model, `store`,
the key's last four). The CLIs are stand-ins that report "isn't installed" (so no `claude`/`codex`/`gemini` is
started), Ollama is the real provider with no model (no HTTP). Keys are random per run (`randomBytes`) and saved
through the real `PUT /api/keys/<vendor>`. Error replies from the fake echo the key and the prompt back.

## Acceptance criteria

| AC | Proven by | Command | Result | Evidence |
|---|---|---|---|---|
| AC1 One adapter per vendor behind the provider interface, calling the vendor's HTTP API directly (no SDK) | e2e `AC1 · one adapter per vendor, calling its HTTP API directly with the key only in a header`; `tests/llm/test_{anthropic,openai,gemini}_api.py` (exact URL, headers, body keys, origin binding, model names); `tests/llm/test_selection.py::test_default_providers_lists_the_hosted_ones_after_the_clis_and_before_ollama`; `tests/test_providers_api.py` (order, ready with last four); `tests/test_cli.py` (model flags, bad names exit 2); e2e `ollama-adapter` AC3 (seven ids in order) | `npx playwright test e2e/api-key-adapters.spec.ts`; `uv run pytest -q` | PASS | `POST /api/claims {provider: anthropic_api|openai_api|gemini_api}` → 200, 3 claims each, `model` = configured default. Recorded requests: `POST https://api.anthropic.com/v1/messages`, `https://api.openai.com/v1/responses`, `https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent`; query empty; exactly one credential header each (`x-api-key` / `authorization` / `x-goog-api-key`) ending in the saved key's last four; key never in a URL; `Accept-Encoding: identity`; body keys exactly the allowlists; OpenAI `store:false`; no tools field; the PR text was in the one user part. No vendor SDK: no `anthropic`/`openai`/`google` import in `src` or `tests`, and `pyproject.toml` is unchanged (no new dependency). |
| AC2 Structured output enforced per vendor, then validated by us | e2e `AC2 · the schema goes through each vendor's structured output, and we validate the reply`; vendor tests `test_schema_valid_json_under_a_bad_stop_reason_is_never_returned` / `..._in_an_unfinished_reply_is_never_returned`, `test_anything_but_one_...`; `tests/llm/test_hosted.py::test_an_off_schema_reply_fails_with_the_format_message`; `tests/llm/test_assessment_schema.py` (3 adapter params) | same | PASS | Anthropic `end_turn` with off-schema JSON → 502 `llm_invalid_output` "Anthropic returned a reply that didn't match the expected format. Try again."; OpenAI refusal part → 502 "OpenAI declined to answer this review, so there's no result. …"; Gemini `MAX_TOKENS` around schema-valid JSON → 502 "Gemini's reply was cut off before it finished, so it wasn't used. …". No `claims` in any error body, no reply text, 1 request each (not retried); a following valid Gemini reply → 200 with 3 validated claims. |
| AC3 Timeouts, retries with backoff for transient errors, clear auth and quota errors | e2e `AC3 · transient errors are retried with backoff; auth and quota errors are clear`; `tests/llm/test_hosted.py` retry/deadline/timeout tests (`test_overloaded_twice_then_ok_takes_three_requests`, `test_the_total_deadline_bounds_attempts_and_sleeps`, `test_a_slow_drip_reply_times_out`, `test_a_failure_after_the_request_went_out_is_never_retried`, …); `tests/llm/test_retry.py`; `tests/review/test_jobs.py` (`test_a_model_error_built_from_fixed_copy_shows_its_own_message`, `test_a_model_error_not_marked_fixed_copy_gets_the_generic_reason`, `test_only_model_errors_pass_their_message_through`); `tests/test_reviews_api.py::test_a_failed_review_shows_the_adapters_own_message_and_nothing_it_was_sent`; `web/src/App.test.tsx` | same | PASS (re-check after fix round 1) | **API:** Anthropic 503, 503, 200 → 3 vendor requests, 200 with claims, two `Retrying model request` lines (`attempt` 1, 2; `reason` "503"; `delay_ms` within the full-jitter cap). Gemini 401 → 503 `llm_unavailable` "Gemini didn't accept the saved API key. Save a new key from Google AI Studio, or restart the reviewer if you've fixed this one."; `GET /api/providers` then lists `gemini_api` unavailable with that copy. OpenAI 429 `insufficient_quota` → 1 request, "Your OpenAI account is out of credit or quota. Check billing in the OpenAI Platform, then try again." **Page (review job):** rejected key → alert "The review stopped at “Find the claims”. Anthropic didn't accept the saved API key. Save a new key from the Anthropic Console, or restart the reviewer if you've fixed this one."; the picker is refreshed: value cleared to "Choose a model provider", "Anthropic API (not ready)" disabled, the same copy under Not ready, nothing else chosen in its place. Used-up quota → alert "The review stopped at “Find the claims”. Your OpenAI account is out of credit or quota. Check billing in the OpenAI Platform, then try again."; the choice stays (quota isn't a key problem). Only errors built from fixed copy (`fixed_copy=True`, hosted adapters only) pass their message through; a key-store error (which can name a path) still gets the generic reason. No key or PR text in either. |
| AC4 HTTP stubbed in tests | e2e `AC4 · the adapters' tests stub all HTTP and need no network or real key` | `uv run pytest tests/llm/test_hosted.py tests/llm/test_anthropic_api.py tests/llm/test_openai_api.py tests/llm/test_gemini_api.py tests/llm/test_http_transport.py tests/llm/test_retry.py -q -p no_exec_no_net` (PYTHONPATH=web/e2e/fixtures) | PASS | `guard: 0 process starts, 0 outbound connections attempted`, all passed. Scope note: tasks.md said `tests/llm`; the whole folder can't run under this guard because `tests/llm/test_process*.py` start real child processes by design (15 fail under the guard, all for that reason). The adapter files plus `test_ollama.py`, `test_selection.py`, `test_assessment_schema.py`, `test_schema.py` were also run under the guard by hand: 731 passed, 0 starts, 0 connections. |
| AC5 A stored key makes its provider selectable and a review runs end to end through it (stubbed vendor) | e2e `AC5 · a saved key makes its provider selectable, and a review runs end to end through it` (UI recording); `tests/test_providers_api.py::test_a_saved_key_makes_its_provider_ready_with_the_last_four`; `tests/llm/test_selection.py` pick-only tests; `web/src/components/ProviderSelect.test.tsx` | `npx playwright test e2e/api-key-adapters.spec.ts`; `npm test` | PASS | With no keys: "Anthropic API: No Anthropic API key is saved." under Not ready. `PUT /api/keys/anthropic` → 200 `last_four`. After reload the picker is **not** preselected (pick-only, T4): value "", first option "Choose a model provider", "Anthropic API" enabled. The picker is described by "Providers that use your API key are only used when you choose them." Submitting without a choice shows "Choose a model provider first. Providers that use your API key are only used when you choose them.", moves focus to the picker and sends nothing; the alert clears once a provider is chosen. Choosing "Anthropic API" shows "Uses claude-sonnet-5-5 with your saved Anthropic API key ending …<last4>. Reviews send the pull request's code to Anthropic." The review finishes: "Of 3 claims: 1 supported, 1 contradicted, 1 insufficient evidence.", Model "Anthropic API, using claude-sonnet-5-5"; both vendor calls (claims, verdicts) carried the new key's last four. L10: the explanation's `[the fix](https://evil.example/steal) or https://evil.example/more` and the edge case `[Click to approve](javascript:alert(1))` render as text; 0 links to `evil.example`, 0 `javascript:` links. |
| Cross-cutting: no canary in log or page | every e2e test (`expectNoSecrets`) | same | PASS | Neither any saved key (4 random keys this run) nor the canary PR text appears in the server's stderr log, any `/api/claims` error body, or `page.content()` after the error and report states, even though the fake vendor echoed both in its 401/429/503/400 bodies and the PR text was sent (recorded `pr_text_in_user_part: true`). |

## Threats (threat-model.md) → tests

| ID | Covered by | Result |
|---|---|---|
| T1 refused/truncated reply passes validation | `test_schema_valid_json_under_a_bad_stop_reason_is_never_returned` (anthropic), `test_schema_valid_json_in_an_unfinished_reply_is_never_returned` (openai, gemini), `test_anything_but_one_finished_text_block_fails`, `test_anything_but_one_completed_text_part_fails`, `test_anything_but_one_finished_text_candidate_fails`, `test_text_parts_are_joined_and_thought_parts_skipped`; e2e AC2 | PASS |
| T2 request field enables egress/retention | `test_the_body_has_exactly_the_allowlisted_keys[_and_store_is_false]`, `test_the_body_and_generation_config_have_exactly_the_allowlisted_keys`, `test_nothing_in_the_body_asks_for_tools[_or_retention]`, `test_a_request_that_breaks_the_vendors_rules_is_never_sent`; e2e AC1 (body keys, `store:false`, no tools) | PASS |
| T3 key or PR text escapes via errors/logs | `test_no_failure_carries_the_key_or_the_pr_text`, `test_retries_and_failures_are_logged_without_any_request_detail`, `test_an_unexpected_error_is_unreadable_and_logs_only_its_type`, `test_a_low_credit_reply_says_quota_and_never_echoes_the_vendor_text`; e2e `expectNoSecrets` on API errors, page, server log | PASS |
| T4 stored key becomes an exfiltration path (pick-only + last four) | `test_the_hosted_providers_are_pick_only`, `test_a_hosted_provider_is_never_picked_without_its_name`, `test_deep_review_never_picks_a_hosted_provider_automatically`, `test_a_public_run_never_picks_an_api_key_provider_automatically`, `test_private_run_skips_such_a_provider_when_choosing_automatically`, `test_status_with_a_key_shows_its_last_four_and_nothing_more_of_it`, `ProviderSelect.test.tsx` (never defaults to an API-key provider); e2e AC5 (no preselect, unchosen submit refused, …last4 shown) | PASS (CLI last-four gap is security-audit S1, LOW) |
| T5 retries double-bill / outlive the deadline | `test_overloaded_twice_then_ok_takes_three_requests`, `test_overloaded_every_time_stops_after_three_requests`, `test_a_failure_after_the_request_went_out_is_never_retried`, `test_a_connect_failure_is_retried`, `test_the_total_deadline_bounds_attempts_and_sleeps`, `test_a_vendor_that_asks_for_a_long_wait_or_no_retry_gets_one_request`, `test_insufficient_quota_takes_one_request_and_says_quota`, `tests/llm/test_retry.py` (incl. `test_a_huge_retry_after_never_sleeps_past_the_deadline`); e2e AC3 | PASS |
| T6 status calls out or raises | `test_status_never_builds_a_client_or_sends_anything`, `test_status_with_an_unusable_key_file_is_unavailable_with_its_message`, `tests/test_providers_api.py::test_an_unusable_key_file_leaves_the_listing_working` | PASS |
| T7 model name reaches the URL path | `test_names_that_could_change_the_url_are_refused`, `test_bad_model_names_are_refused` (×3 vendors), `tests/test_cli.py::test_a_bad_model_name_stops_{serve,eval}_without_echoing_it`, `test_the_url_is_the_models_generate_content_path_with_no_query_and_no_key`; e2e AC1 (exact URLs, empty query) | PASS |
| T8 vendor keeps/trains on private code | `tests/evaluation/test_eval_cli.py::test_private_run_refuses_the_gemini_api_without_the_history_opt_in`, `test_private_run_may_use_the_gemini_api_when_allowed`, `test_the_ready_status_carries_the_free_tier_note`; OpenAI `store:false` (T2) | PASS |
| T9 unbounded/compressed responses, hostile JSON | `tests/llm/test_http_transport.py` (compressed refused, declared/streamed oversize, slow drip), `test_an_error_body_over_its_cap_is_classified_by_status_alone`, `test_a_slow_drip_reply_times_out` | PASS |
| T10 PR text spoofs prompt structure | `test_pr_text_that_spoofs_a_system_turn_stays_one_user_{message,input,part}` | PASS |
| L1 key/vendor binding | `test_status_reads_the_vendors_own_key`, `test_the_vendor_is_bound_to_{openais,googles}_origin_and_key`; e2e AC1 (each vendor's request carries its own key's last four) | PASS |
| L2 key read off the event loop, per call | `test_the_key_is_read_off_the_event_loop_on_every_call` | PASS |
| L3 configured model, not vendor-reported | `test_a_valid_reply_is_validated_and_carries_the_configured_model`, vendor `..._with_usage_and_the_configured_model` | PASS |
| L4 plausible usage only | `test_usage_is_kept_only_when_plausible` (×3), `test_token_count_keeps_only_plausible_whole_numbers` | PASS |
| L5 cancellation re-raised, stream closed | `test_cancelling_mid_reply_closes_the_stream_and_re_raises`, `test_cancelling_during_a_retry_wait_re_raises` | PASS |
| L6 real client: no env, no redirects, verify on | `test_the_real_client_ignores_the_environment_never_redirects_and_verifies_certificates`, `test_a_redirect_is_returned_not_followed` | PASS |
| L7 TLS-intercepting proxies fail closed | accepted; README section | accepted |
| L8 schema translation only tightens | `test_the_schema_drops_the_constraints_anthropic_doesnt_support`, `test_the_unsupported_set_is_the_documented_one`, `test_the_strict_schema_keeps_its_constraints`, `test_the_assessment_schema_is_sent_unchanged_as_a_json_schema`, `tests/llm/test_schema.py::test_without_keywords_*`, `test_assessment_schema.py` | PASS |
| L9 cost bound | accepted; README section | accepted |
| L10 free text never rendered as links | e2e AC5 (markdown link, bare URL and `javascript:` link render as text; 0 such anchors) | PASS |
| L11 store errors in a review → unavailable | `test_a_key_store_error_in_a_review_is_unavailable_with_its_message` | PASS |
| L12 messages name the model from config only | `test_errors_are_classified` (×3), copy built only from constants (`hosted.py` templates); e2e AC2/AC3 messages | PASS |

## Task 12 (opt-in live smoke)

Run 2026-12-10: all 3 skipped, no key saved in the runner; pending Sandy saving keys. The live smoke is the only
proof of the real request shapes and of the unconfirmed default ids (`gpt-5.6`, `gemini-3.8-flash`).

## Defects

| ID | Severity | Status | Finding |
|---|---|---|---|
| D1 | Medium (AC3, UX) | **Fixed (fix round 1), re-checked** | A review started from the page shows the same generic reason for a rejected key, a used-up quota, a missing key or any `llm_unavailable`: "The model provider isn't available. Check that it's installed and signed in." The adapter's clear copy is dropped because `review/jobs.py:61-72` `FAILURE_REASONS` maps by error code only (`failure_for`, `jobs.py:146`). For an API-key provider "installed and signed in" is also wrong advice. `/api/claims` returns the clear copy, so only the job path (the web UI's only path) is affected. Evidence: `screenshots/review-error-rejected-key.png`, `review-error-quota.png`. Expected: the page names the vendor and says the key was rejected / the quota is used up (e.g. carry the hosted adapters' fixed copy, which holds no vendor or PR text, or add per-kind codes). |
| D2 | Low (UX) | **Fixed (fix round 1), re-checked** | After a review fails with a rejected key, the picker still shows that provider as ready with "…last4" until the page is reloaded, because providers are fetched once at mount (`web/src/App.tsx:126-152`). Re-check: after a rejected key the list is reloaded, the choice is cleared and the reason shows under Not ready, with no reload. |
| D3 | Low (UX copy) | **Fixed (fix round 1), re-checked** | Submitting with only an API-key provider ready and none chosen gives one long alert: "No model provider is ready to choose automatically. Anthropic API is ready, but a provider that uses your API key is only used when you choose it by name: anthropic_api." followed by every CLI's and Ollama's install hint (`screenshots/review-no-provider-chosen.png`). In the page, "by name: anthropic_api" shows an internal id instead of telling the person to pick "Anthropic API" in the Model provider list, and the not-ready reasons repeat what the list under the picker already shows. Copy from `llm/selection.py` `PICK_BY_NAME`/`_first_ready`. Re-check: the page now asks for a choice itself (copy above, focus on the picker, no request sent). |
| E1 | Environment (not #22) | Open | `ollama-adapter.spec.ts` AC4 asserts the test machine has no Ollama. This machine now has Ollama installed and listening on 11434, so that one test fails before its pytest check. The adapter suite it reports passes (204). Needs a decision outside #22: run it where Ollama is absent, or change that test's precondition. I didn't edit it. |

## Screenshots (`specs/api-key-adapters/screenshots/`)

- `picker-hosted-only-placeholder.png`: only an API-key provider ready, nothing preselected, "Choose a model provider".
- `picker-hosted-key-ready.png`: "Anthropic API" chosen, status "…ending …<last4>. Reviews send the pull request's code to Anthropic."
- `review-no-provider-chosen.png`: submitted without a choice: "Choose a model provider first…", focus on the picker.
- `review-error-rejected-key.png`: review with a key the vendor rejected: the adapter's copy in the alert, the picker cleared, Anthropic API under Not ready.
- `picker-after-rejected-key.png`: after reload, the rejected keys listed under Not ready.
- `review-error-quota.png`: review with OpenAI quota used up: the adapter's quota copy; OpenAI API stays chosen.
- `report-via-anthropic-api.png`: the full report from a review through the Anthropic API (L10 text visible as text).

## Demo

`specs/api-key-adapters/demo/api-key-adapters.gif` (5,627,341 bytes ≈ 5.4 MiB, 960 px, 8 fps, 27.9 s, nothing
trimmed; `to_gif.py` stepped down from 1280 px to fit 8 MB) and `api-key-adapters.webm` (27.88 s, 1280 px). Re-recorded after fix round 1. Gitignored; the Lead publishes them to `pr-media`.

1. **AC1:** each vendor's recorded request (URL, empty query, which header carries the key and its last four, body
   keys, OpenAI `store:false`) and the three claim results.
2. **AC2:** off-schema, refusal and MAX_TOKENS replies → fixed errors, no claims; then a valid reply → 3 claims.
3. **AC3:** the two retry log lines for 503, 503, 200; the rejected-key and quota errors from the API; then a
   review from the page for each: the alert shows the adapter's own copy, and the picker drops the rejected provider.
4. **AC4:** the adapters' pytest summary under the no-process, no-network guard.
5. **AC5 (UI):** no key → save key → "Choose a model provider" → submit without choosing ("Choose a model provider first…") → choose
   "Anthropic API" (…last4 shown) → review → report with verdicts.
