# Plan: API-key adapters for Anthropic, OpenAI and Gemini (#22)

> **Phase:** Plan · **Status:** draft · **Date:** 2026-12-10 · Architect
> The *how* for `spec.md` (FR1–FR9, AC1–AC5). Plain `httpx`, no SDKs (Sandy, 2026-12-10). Threat IDs (T*, L*)
> refer to `threat-model.md`; its mitigations are folded in below. **T4 waits on Sandy** (see Wiring).

## Summary
`HostedApiProvider` (new `llm/hosted.py`) does everything the three vendors share:
- reads the key through `ApiKeySource.get()` on every call;
- reports a local-only `status()` (key presence and its last four characters, no HTTP);
- runs a bounded retry loop under one total deadline;
- maps every failure to fixed copy, then validates the reply with `validate_output`.

Each vendor is a small `Vendor` value of pure functions in its own module (`llm/{anthropic,openai,gemini}_api.py`):
build the body from a fixed key allowlist, check the terminal state and read the reply, and classify an error.
ADR 0004's transport primitives move out of `ollama.py` into `llm/http_transport.py`; Ollama imports them back
unchanged. Models are fixed at startup by `--anthropic-model/--openai-model/--gemini-model` (`serve` and `eval`).
`default_providers(settings, keys)` lists the three after the CLIs and before Ollama. They are never deep-review
providers.

## Architecture
```
prev serve|eval --*-model ── validate_model() ── bad → fixed stderr message, exit 2
create_app: app.state.keys = KeyStore(data_dir) ─> default_providers(settings, app.state.keys)
  [ClaudeCode, Codex, GeminiCli, Hosted(ANTHROPIC), Hosted(OPENAI), Hosted(GEMINI), Ollama]
GET /api/providers ─> Hosted.status(): keys.get(vendor.key) (local file only; ReviewerError → unavailable)
review ─> Hosted.complete_structured(req)
   key = await to_thread(keys.get, vendor.key)      # L2; store error → ProviderUnavailableError (L11)
   path, body = vendor.build(req, model)            # allowlisted keys, json.dumps only (T2, T10)
   async with asyncio.timeout(total): attempt loop (llm/retry.py), ≤3 attempts
     hardened_client(origin).stream(POST, path, headers=vendor.auth_headers(key))
       200 → read_capped 2 MiB │ else read_capped 64 KiB → vendor.classify → retry? (T5, T9)
   vendor.parse(envelope) → Text | Failure (terminal-state allowlist, T1)
   _validated(load_json(text)) → StructuredResult(provider=id, model=configured)   # L3
   any Exception → fixed Provider*Error, raised outside the except block (T3)
```
| Module | Responsibility |
|---|---|
| `llm/http_transport.py` (new) | Moved from `ollama.py`, bodies unchanged: `IDENTITY_ENCODING`, `read_capped`, `plain_body`, `load_json`, `DeadlinePassedError`, `count_or_none`, `token_count`, `MAX_TOKEN_COUNT`, `Clock`. New: `hardened_client(base_url, transport, timeout)`. |
| `llm/retry.py` (new) | Pure: `RetryPolicy`, `next_delay(...)`, `retry_after_seconds(headers, body)`. |
| `llm/hosted.py` (new) | `Vendor`, `Failure`, `HostedApiProvider`, `validate_model`, `HostedSettingsError`, every user-visible message. |
| `llm/{anthropic,openai,gemini}_api.py` (new) | One `VENDOR` each: origin, path, auth header, `BODY_KEYS`, build/parse/classify. |
| `llm/schema.py` | Add `without_keywords(schema, keywords)`. It walks like `_tighten` and never touches the name maps in `properties`/`$defs`. |
| `llm/ollama.py` | Imports the moved helpers. Keeps its logger, `_log_http_error`, `_run_blocking` and `_status_client`/`_review_client` (now thin wrappers over `hardened_client`). |
| `llm/selection.py`, `config.py`, `cli.py`, `api/app.py`, `evaluation/command.py` | The wiring (see Wiring). |

### Shared transport (decision 1)
The extraction is low risk. The moved functions are pure, or take their collaborators as arguments.
- **What the Ollama tests depend on:** they import public constants and the provider. They patch no moved private
  name. They assert the log record name `…llm.ollama`, so `_log_http_error` stays in Ollama. They call
  `_status_client`/`_review_client`, so those methods stay.
- **Rule:** move, don't rewrite. Bodies are identical; names only drop the underscore. `tests/llm/test_ollama*.py`
  must pass with zero edits (T9 says reuse, don't copy).
- **`hardened_client`:** `trust_env=False` (env proxies and `SSL_CERT_FILE` are ignored, L7), `follow_redirects=False`,
  default `verify` (on), `Accept-Encoding: identity`, and a fixed `base_url`. There's one client per call, as in
  Ollama, so no pool outlives an event loop (`prev eval` runs its own loops). A review makes two calls, so the
  extra handshake is negligible.
- *Rejected:* a base class shared with Ollama. Context windows, token escaping and loopback rules aren't vendor
  concerns.

### Vendor contract
```python
@dataclass(frozen=True)
class Vendor:
    provider_id: str; name: str; vendor: str           # "anthropic_api", "Anthropic API", "Anthropic"
    key: KeyProvider; origin: httpx.URL; model_flag: str; model_pattern: re.Pattern[str]
    body_keys: frozenset[str]                           # exact top-level allowlist (T2)
    build: Callable[[StructuredRequest[Any], str], tuple[str, dict[str, Any]]]
    auth_headers: Callable[[str], dict[str, str]]
    parse: Callable[[object], Text | Failure]           # Text(text, usage)
    classify: Callable[[int, httpx.Headers, object | None], Failure]
```
- **Before every send:** the provider asserts `set(body) == vendor.body_keys`, that the URL scheme and host equal
  the origin, that the path starts with the vendor's fixed prefix, and that the URL has no query (T2, T7). L1: each
  `VENDOR.key` is its own `KeyProvider`, and a test checks the mapping.
- **`Failure.kind`:** one of `key_rejected`, `no_access`, `model_unknown`, `quota`, `rate_limited`, `overloaded`,
  `too_large`, `bad_request`, `vendor_error`, `refused`, `truncated`, `unreadable`. It may carry `retry_after`.

## Per-vendor structured output (decision 2; T1, T2, T10, L8)
**Request rules for all three:**
- The schema is the vendor's native schema field, never `tools`, `tool_choice`, `toolConfig`, `mcp_servers`
  or a forced tool call (ADR 0004, Lead decision).
- Every schema is `strict_json_schema(request.json_schema())`, which only narrows. Our gate stays the full
  pydantic model with `extra="forbid"`, so anything dropped on the vendor side is still enforced by us
  (`line-past-the-cap` in `test_assessment_schema.py` proves it).
- `MAX_OUTPUT_TOKENS = 32768`, a fixed ceiling. It also covers thinking tokens on reasoning models.
- No `temperature`. Reasoning models reject it or ask for the default, and the CLI adapters don't set it.
- No assistant prefill, `n`/`candidateCount`, `truncation` or `previous_response_id`.
- The body is serialised once with `json.dumps(...).encode("ascii")`, as in Ollama. The system prompt goes in the
  vendor's system slot, and `user_content` is one user text part, byte for byte (T10). Ollama's token escaping
  isn't applied.

**Reply rules for all three:**
- The terminal state is checked against an allowlist **before** parsing (T1). Anything else is a fixed failure,
  and nothing partial is returned.
- `refused`, `truncated` and off-schema replies are never retried.

**Anthropic** `POST https://api.anthropic.com/v1/messages`. Headers: `x-api-key`, `anthropic-version: 2023-06-01`.
- **Body keys:** exactly {`model`, `max_tokens`, `system`, `messages`, `output_config`}, where `messages` is
  `[{role:"user", content: user_content}]` and `output_config` is `{format:{type:"json_schema", schema}}`.
- **Schema:** `without_keywords(strict, {minimum, maximum, exclusiveMinimum, exclusiveMaximum, multipleOf,
  minLength, maxLength, minItems, maxItems})`. Anthropic's docs list these constraints as unsupported. `$defs`/`$ref`,
  `enum` and `additionalProperties:false` are supported. Any other keyword passes through unchanged and fails loudly
  as `bad_request`; it is never silently weakened.
- **Terminal state:**
  - `stop_reason == "end_turn"` with exactly one content block of `type:"text"` → OK.
  - `max_tokens` → `truncated`.
  - `refusal` → `refused`.
  - Anything else, or any `tool_use`/`thinking` block or a second block → `unreadable`.
- **Usage:** `usage.input_tokens`/`output_tokens`.

**OpenAI** `POST https://api.openai.com/v1/responses` (Responses API: OpenAI's primary API, and the only one for
some newer models). Header: `Authorization: Bearer <key>`.
- **Body keys:** exactly {`model`, `instructions`, `input`, `text`, `max_output_tokens`, `store`}.
  - `input` is `[{role:"user", content: user_content}]`.
  - `text.format` is `{type:"json_schema", name:"review_reply", schema, strict:true}`.
  - **`store` is `False`.** Responses keeps a 30-day copy by default (T2), so a test asserts this.
- **Terminal state:**
  - `status == "completed"`, with an `output` holding exactly one `message` item and that item holding exactly one
    `output_text` part → OK. `reasoning` items are allowed and ignored.
  - Any `refusal` part → `refused`.
  - Any other item type (`function_call`, `web_search_call`, …) → `unreadable`.
  - `status == "incomplete"`: `max_output_tokens` → `truncated`, `content_filter` → `refused`.
  - Anything else → `unreadable`.
- **Usage:** `usage.input_tokens`/`output_tokens`.

**Gemini** `POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`, with an empty query.
- **Header:** `x-goog-api-key`, never `?key=` (key-store T11).
- **Body keys:** exactly {`systemInstruction`, `contents`, `generationConfig`}. `generationConfig` keys are exactly
  {`responseMimeType`:`application/json`, `responseJsonSchema`: strict, `maxOutputTokens`}. Use
  `responseJsonSchema`, not the OpenAPI-subset `responseSchema` (L8).
- **Terminal state:**
  - Any `promptFeedback.blockReason` → `refused`.
  - Then `candidates` must hold exactly one candidate.
  - `finishReason == "STOP"` → OK. `MAX_TOKENS` → `truncated`. `SAFETY`, `RECITATION`, `PROHIBITED_CONTENT`,
    `BLOCKLIST` and `SPII` → `refused`. Anything else → `unreadable`.
  - Text is the join of the parts that have `text` and no `thought: true`. Any non-text part → `unreadable`, so JSON
    only in a thought part gives no text and fails.
- **Usage:** `promptTokenCount`; output = `candidatesTokenCount` + `thoughtsTokenCount`.
- **Model in the path:** it is validated at startup (T7), see Model configuration.

Usage counts go through `token_count`: non-bool ints in 0..10^9, and no cost is computed (L4, FR9).
`StructuredResult.model` is the configured name, never the vendor-reported one (L3).

## Errors and retries (decisions 3, 7; T3, T5, T9, L5, L11, L12)
**Classification** reads the status, then at most 64 KiB of raw error body (identity only, never `.json()`/`.text`).
It pulls out only enum-like codes and compares them with fixed sets. A body is never logged or quoted.

| Condition | Anthropic | OpenAI | Gemini | Kind | Retry |
|---|---|---|---|---|---|
| bad key | 401 | 401 | 401, or 400 + `ErrorInfo.reason` `API_KEY_INVALID` | `key_rejected` | no |
| no permission | 403 | 403 | 403 | `no_access` | no |
| unknown model | 404 | 404 | 404 | `model_unknown` | no |
| quota or credit gone | 402, `error.type` `billing_error`, or 400 whose `error.message` contains "credit balance" (compared, never echoed) | 429 + `error.code` `insufficient_quota` | 429 + `QuotaFailure` `quotaId` containing `PerDay` | `quota` | no |
| rate limited | 429 | 429 (other) | 429 (other) | `rate_limited` | yes |
| too large | 413 | 413, or 400 + `context_length_exceeded` | 413 | `too_large` | no |
| other 400/422 | ✓ | ✓ | ✓ | `bad_request` | no |
| 500, 502, 503, 504, 529 | ✓ | ✓ | ✓ | `overloaded` | yes |
| anything else (3xx included; redirects aren't followed, L6) | ✓ | ✓ | ✓ | `vendor_error` | no |

**Retry policy** (`llm/retry.py`, T5):
- **Attempts:** at most 3 in all, matching the official SDKs' default.
- **What's retried:** retryable kinds, `ConnectError` and `ConnectTimeout`, because there the vendor provably did no
  work.
- **Never retried:** `ReadTimeout`, `ReadError`, `RemoteProtocolError`, a cut-off or oversized body, or invalid
  output. The vendor may have billed for the work already.
- **Backoff:** full jitter, `rng() * min(8.0, 0.5 * 2**retry_index)`.
- **Vendor-given delay:** read from the `retry-after` header (whole seconds only, digits; an HTTP-date is
  ignored), or Gemini's `RetryInfo.retryDelay` (`^\d{1,6}(\.\d+)?s$`, rounded up). It replaces the computed
  delay. A delay over 60 s, or `x-should-retry: false`, means no retry.
- **One total deadline** (`timeout`, default 300 s like the CLIs):
  - one `asyncio.timeout` wraps every attempt and every sleep;
  - `read_capped` also checks the clock deadline on every chunk;
  - a retry happens only if `now + delay + 10 s <= deadline`, otherwise the last failure is raised with its own
    message, so "rate limited" isn't misreported as a timeout;
  - each attempt's httpx timeout is the time remaining (connect at most 10 s).
- **Injectables:** `clock`, `sleep` and `rng` are constructor arguments.

**Failure boundary (T3, L5, L11).** `complete_structured` maps every failure to a fixed `Provider*Error`:
- the outcome is decided inside `except Exception` and the error is raised **after** the block, so `__cause__` and
  `__context__` are None;
- `CancelledError` (a `BaseException`) passes through and closes the stream;
- an unexpected `Exception` logs only its type and becomes `unreadable`;
- store errors from `get()` become `ProviderUnavailableError` with the store's fix-it message (L11);
- replies are checked with a `_validated()` helper that returns None, never `validate_output(...) from error`;
- nothing ever reprs `request.headers`: httpx masks only `authorization`, not `x-api-key` or `x-goog-api-key`.

**Copy** (decision 7). `{vendor}`, `{model}`, `{flag}`, `{seconds}` and `{status}` come only from constants,
validated settings and the status code (L12).

| Kind | Class | Message |
|---|---|---|
| no key | Unavailable | No {vendor} API key is saved. Add one (see "API keys" in the README), then try again. |
| key_rejected | Unavailable | {vendor} didn't accept the saved API key. Check it in your {vendor} account, save it again, then try again. |
| no_access | Unavailable | Your {vendor} API key can't use {model}. Check the key's permissions, or choose another model with {flag}. |
| model_unknown | Unavailable | {vendor} doesn't offer a model called {model}. Choose another with {flag}. |
| quota | Unavailable | Your {vendor} account is out of credit or quota. Check billing in your {vendor} account, then try again. |
| rate_limited | Failed | {vendor} is limiting how often this key can send requests. Wait a minute, then try again. |
| overloaded, vendor_error | Failed | {vendor} returned an error (HTTP {status}). Try again in a few minutes. |
| too_large | Failed | This review is too large for {model}. Try another provider. |
| bad_request | Failed | {vendor} turned down the request (HTTP {status}). {model} may not support structured replies; choose another with {flag}, or try another provider. |
| refused | InvalidOutput | {vendor} declined to answer this review, so there's no result. Try again, or try another provider. |
| truncated | InvalidOutput | {vendor}'s reply was cut off before it finished, so it wasn't used. Try again, or try another provider. |
| unreadable | InvalidOutput | {vendor} returned a reply that couldn't be read. Try again. |
| off-schema | InvalidOutput | the existing `validate_output` text ("…didn't match the expected format. Try again.") |
| timeout | Timeout | {vendor} didn't finish within {seconds} seconds. Try again. |
| connect | Unavailable | Couldn't reach {vendor}. Check your internet connection, then try again. |
| broke mid-reply | Failed | The connection to {vendor} broke before it answered. Try again. |

## Status (decision 4; T4, T6, T8)
**Local only: no HTTP, and no client is built.** A verifying `GET /models` probe on every listing would send the key
out three times per page load, add seconds of latency and use up rate limits. It still wouldn't prove the model does
structured output.
- **No key:** unavailable, with the no-key copy.
- **The store raises `ReviewerError`** (unsafe or corrupt file): unavailable, with that fixed message. The listing
  stays 200 and the CLIs are unaffected (T6).
- **Key present:** available. "Uses {model} with your saved {vendor} API key ending …{last4}. Reviews send the pull
  request's code to {vendor}."
  - The last four come from `key[-4:]` (T4: a swapped key shows on every listing). Nothing more of the key appears.
  - Gemini adds: " On Google's free tier, Google may use what you send to improve its products." (T8)
- **Rejected key:** after a `key_rejected`, the provider keeps the SHA-256 digest of *that* key in memory, never the
  key itself. While the stored key matches the digest, status shows the key_rejected copy and unavailable. A new key
  or a later success clears it. Without this, automatic selection would pick a dead key ahead of a working Ollama.
  Quota isn't remembered, because it refills.

## Model configuration (decision 5; T7)
| Setting / flag (`serve` and `eval`) | Default | Pattern (fullmatch) |
|---|---|---|
| `anthropic_model` / `--anthropic-model` | `claude-sonnet-5-5` (known good) | `[a-z0-9][a-z0-9.-]{0,99}` |
| `openai_model` / `--openai-model` | `gpt-5.6` **(confirm at live smoke)** | `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}` (`:` for `ft:` ids, body only) |
| `gemini_model` / `--gemini-model` | `gemini-3.8-flash` **(confirm at live smoke)** | `[a-z0-9][a-z0-9.-]{0,99}` (URL path, no `/ ? # % :` or space) |

- **Validation:** `validate_model(vendor, raw)` raises `HostedSettingsError(ValueError)` with fixed copy that names
  the flag and doesn't echo the value. For example: "The Gemini model name isn't valid. Use a model id such as
  gemini-3.8-flash (lowercase letters, digits, '.' or '-')." `cli._serve` and `prev eval` call it before anything
  starts (exit 2), and so does the constructor.
- **Wrong defaults are survivable:** a 404 gives `model_unknown`, which names the flag.
- **Help text:** `--gemini-model` says it is for the Gemini API provider (gemini_api), because the Gemini CLI uses
  its own setting.
- *Rejected:* a `-latest` alias, because the model would change under the evaluation.

## Wiring (decision 6; T4, T8)
- **`default_providers(settings: Settings, keys: ApiKeySource)`** returns `[ClaudeCode, Codex, GeminiCli,
  Hosted×3, Ollama]`. `create_app` passes `app.state.keys`, which is already built before the providers.
- **`prev eval`:** a private run points `policy.settings.data_dir` into `evals/private/work`, so a key store built
  there would be empty. Instead `main()` builds `KeyStore(base.data_dir)` once, and the default factory closes over
  it with `functools.partial`. The `EvalEnvironmentFactory` signature is unchanged.
- **T8 (Lead decided):** `PROVIDERS_WITH_HISTORY` gains `gemini_api`, so a private run refuses it without
  `--allow-provider-history`. `HISTORY_REFUSAL` is reworded to cover the Gemini API's free-tier data use.
- **Never deep review:** none of the three implements `AgentExplorer`, and `DEEP_PROVIDER_IDS` is unchanged. A test
  checks the 422 for each id.
- **`--provider` help:** "claude_code, codex, gemini, anthropic_api, openai_api, gemini_api or ollama".
- **T4 PENDING-SANDY:** option (b) is "API-key providers are never auto-selected; they're used only when chosen by
  id".
  - If chosen: `_first_ready` and the automatic choice in `select_deep_provider`/eval skip ids in a new
    `EXPLICIT_ONLY_IDS` set. A named id still works.
  - Either way, the status detail shows the last four.
  - This is a separate task, so (a) ships without it.
- **README:** "Use an API key (Anthropic, OpenAI or Gemini)", after "API keys". It covers:
  - the flags and their defaults;
  - that every review sends the PR's code to that vendor (OpenAI with `store:false`);
  - the Gemini free-tier training note;
  - how auto-selection treats saved keys (per T4's outcome);
  - what the quota, rate-limit and rejected-key messages mean;
  - L7 (TLS-intercepting proxies fail closed);
  - L9 cost: a review is at most 2 calls × 3 attempts × (bounded packet + 32k output tokens).

## API Contract
No new endpoints. `GET /api/providers` lists three more `ProviderStatus` entries, in order. `provider` on
`/api/claims`, `/api/verdicts` and `/api/reviews` accepts the new ids. Errors use the existing `llm_*` codes.

## Data Model
Nothing is persisted. `Settings` gains three `str` model fields. The only in-memory state is one rejected-key digest
per provider.

## Stack & Dependencies
Python 3.12, `httpx` (existing), pydantic, and stdlib `hashlib`/`random`. **No new dependencies.** Not using vendor
SDKs is Sandy's decision; ADR 0007 records it.

## Deployment Target
- **Cloud/platform:** none (local runner, ADR 0001). **IaC/CI:** existing GitHub Actions. **Guidance skill:** n/a.

## Security & Privacy
Each control is mapped to its threat in the sections above:
- **T1:** terminal-state allowlist.
- **T2:** allowlisted bodies, no tools, `store:false`.
- **T3:** failure boundary.
- **T5:** retry rule.
- **T6:** local status.
- **T7:** constant origins and model patterns.
- **T9:** capped reads.
- **T10:** system slot.

The key lives only in a local for one call and goes only into its auth header. `KeyStore._read` has already registered
it with the redactor, and its charset rules out header injection. L10: the report UI must render `explanation` and
`edge_cases` as text (QA re-checks; no change expected).

## Observability
- **Logger:** `pr_evidence_reviewer.llm.hosted`.
- **Retries:** info `"Retrying model request" {provider, attempt, reason: <status>|"connect", delay_ms}`.
- **Failures:** warning `"Model request failed" {provider, status_code?, kind}`.
- **Never logged:** a URL, header, body, reply or prompt.
- **httpx loggers** stay quieted.

## Testing Strategy
- **Isolation:**
  - All HTTP goes through `httpx.MockTransport`.
  - `clock`, `sleep` and `rng` are fakes.
  - Test keys are built from pieces at runtime.
  - Every test uses `Settings(data_dir=tmp_path/...)`. That includes fixing
    `test_signed_in_cli_providers_then_ollama_are_offered_by_default_in_order`, which today reads the real data
    folder.
- **Coverage:** each threat's test is listed in `tasks.md` next to the task that builds the control. On top of that,
  `test_assessment_schema.py` gets three adapter params.
- **Unchanged:** `tests/llm/test_ollama*.py`.
- **Opt-in live smoke:** `tests/live/test_hosted_live.py`, run with `PREV_LIVE_HOSTED=1`. It needs real keys and
  costs money. It is the only proof of the real request shapes and the default model ids.

## Risks & Trade-offs
- **Risk:** vendor API drift. Examples: Anthropic `output_config`, Gemini `responseJsonSchema` keyword support, and
  the OpenAI/Gemini default ids.
  → **Mitigation:** each shape lives in one pure, golden-tested module; failures surface as `bad_request` or
  `model_unknown` copy that names the flag; the live smoke needs Sandy's keys before merge.
- **Risk (T4):** ADR 0005 R1 plus auto-selection. Another local account can store its own key, and reviews then go
  to its vendor account.
  → **Mitigation:** the last four show on every listing. Option (b) is pending with Sandy.
- **Risk:** retrying a 5xx can double-bill when the vendor did the work anyway.
  → **Mitigation:** at most 2 retries, and nothing is retried once a reply has started.
- **Risk:** the strict "exactly one text block/part" rule could reject a valid reply if a vendor starts splitting
  output. That fails closed as `unreadable`, and the live smoke would show it.
- **Trade-off:** we optimised for no dependencies and full control of transport and logging, and gave up the SDKs'
  maintained shapes and typed errors. We now own API drift.
- **Trade-off:** status can say "ready" for a key the vendor would reject until the first call. In return listings
  are bounded and need no network; the rejected-key digest closes most of the gap.
- **Trade-off:** one deadline covers every attempt, so a slow first attempt leaves no room to retry. That beats
  making the person wait twice as long.

## ADR 0007 (draft; the implementer writes `docs/decisions/0007-hosted-providers-over-plain-httpx.md`)
- **Status:** Accepted (Sandy chose plain httpx, 2026-12-10). **Amends:** ADR 0004 consequences.
- **Context:** the issue asked for official SDKs. But ADR 0004 requires `trust_env=False`, no redirects, raw-byte
  caps, identity encoding and no `tools` field, and ADR 0005 requires that keys never be logged. SDKs bring their own
  transports, retries, environment-driven base URLs, logging, and error types that carry request objects.
- **Decision:**
  1. Plain `httpx` through one hardened transport (`llm/http_transport.py`), shared with Ollama.
  2. The vendor's native structured output: Anthropic `output_config.format`, OpenAI Responses strict
     `json_schema` with `store:false`, Gemini `responseJsonSchema`. Bodies are built from a key allowlist with no
     tools, terminal states are allowlisted, and our pydantic check stays authoritative.
  3. One retry policy: at most 3 attempts, full jitter from 0.5 s to an 8 s cap, whole-second Retry-After up to
     60 s, and retries only when the vendor provably did no work. Everything runs inside one deadline.
  4. Status is local only: key presence and its last four characters.
- **Rejected:** vendor SDKs (Sandy); a `GET /models` probe in status; tool-forcing (ADR 0004); a `-latest` alias.
- **Consequences:** we own API-shape drift (golden tests plus the opt-in live smoke). Default ids need confirming.
  ADR 0004's "key bound to its origin" holds trivially, since origins are constants.

## Skills Consulted
system_design, software_architecture, security, testing. Lessons: 2026-11-09 (identity encoding and `aiter_raw`),
2026-11-17 (retry fakes must follow the server's rule exactly), 2026-11-24 (httpx logs URLs).
