# UX & language review: api-key-adapters (#22)

Mode: review (read-only). Reviewer: UX & Language Advocate. Date: 2026-12-10.
Verdict: CHANGES_NEEDED.

No domain glossary exists (`docs/domain.md`, project domain-expert agent): vocabulary taken from existing
copy, spec and README. Recommend creating `docs/domain.md`.

## BLOCKING

**B1 (D1) `review/jobs.py:68` and the job-failure path.** A rejected key and a used-up quota both show
"The model provider isn't available. Check that it's installed and signed in." Wrong advice for an API key
(nothing to install or sign in to), and it contradicts the picker, which still says "ready"
(`review-error-rejected-key.png`, `review-error-quota.png`). Pass the adapter's fixed message through:

- Rejected key: "The review stopped at “Find the claims”. Anthropic didn't accept the saved API key. Save
  a new key from the Anthropic Console, or restart the reviewer if you've fixed this one."
- Quota: "The review stopped at “Find the claims”. Your OpenAI account is out of credit or quota. Check
  billing in the OpenAI Platform, then try again."
- Fallback `llm_unavailable` (no specific message): "The model provider isn't ready. Check that it's
  signed in, or that its API key is saved, then try again."

Security reviewer should confirm only fixed-copy `Provider*Error` messages are passed through.

**B2 (D2) `App.tsx` after a failed review.** `review-error-rejected-key.png` shows "Anthropic API" still
selected with "…ending 3d10" as ready, under an alert saying it failed. After a review ends with a model
provider failure, reload the provider list. If the chosen provider is no longer ready, clear the choice
(placeholder "Choose a model provider"); its reason then shows under "Not ready:". Don't switch to another
provider for them. No new copy.

**B3 (D3) `selection.py:53-58,166-172` and `App.tsx` submit.** `review-no-provider-chosen.png`: a
seven-sentence alert with the internal id `anthropic_api` and every not-ready install hint, which the
picker already lists right above it.

- Web: don't send a review with no choice when the list loaded and something is ready. Show, as the
  alert, and move focus to the picker: "Choose a model provider first. Providers that use your API key
  are only used when you choose them."
- Under the picker, while nothing is chosen and something is ready (`ProviderSelect.tsx`, after the
  `<select>`, included in `aria-describedby`): "Providers that use your API key are only used when you
  choose them."
- Server (API and `prev eval` callers, who do use ids). Drop `*details` from the pick-only branch:
  - `NONE_READY_AUTOMATICALLY = "No model provider can be chosen for you."`
  - `PICK_BY_NAME = "{names} {verb} ready, but a provider that uses your API key is only used when you
    name it: {ids}."`
  - Result: "No model provider can be chosen for you. Anthropic API is ready, but a provider that uses
    your API key is only used when you name it: anthropic_api."

## SHOULD

**S1 `hosted.py` KEY_REJECTED.** "save it again" doesn't work: saving the same key keeps it rejected
until a restart (README says so). Add a per-vendor `console` field (Anthropic: "the Anthropic Console";
OpenAI: "the OpenAI Platform"; Gemini: "Google AI Studio"). "Your Gemini account" isn't a real place.
`KEY_REJECTED = "{vendor} didn't accept the saved API key. Save a new key from {console}, or restart the
reviewer if you've fixed this one."`

**S2 `hosted.py` QUOTA.** `"Your {vendor} account is out of credit or quota. Check billing in
{console}, then try again."`

**S3 `hosted.py` READY + FREE_TIER_NOTE (Gemini).** "Reviews send the pull request's code to Gemini. On
Google's free tier, Google may use what you send…": the line names two different companies. Say where the
code goes: "Uses gemini-3.8-flash with your saved Gemini API key ending …ab12. Reviews send the pull
request's code to Google. On Google's free tier, Google may use it to improve its products." This means
READY uses a `{company}` value (Anthropic / OpenAI / Google), and
`FREE_TIER_NOTE = " On Google's free tier, Google may use it to improve its products."`

**S4 `hosted.py` NO_ACCESS / MODEL_UNKNOWN / BAD_REQUEST.** In the web page you can't "choose another
with --anthropic-model". It's a startup flag. Match the Ollama copy ("Start the reviewer with …"):

- NO_ACCESS: "Your {vendor} API key can't use {model}. Check the key's permissions, or start the reviewer
  with {flag} <name> to use another model."
- MODEL_UNKNOWN: "{vendor} doesn't offer a model called {model}. Start the reviewer with {flag} <name> to
  use another."
- BAD_REQUEST: "{vendor} turned down the request (HTTP {status}). {model} may not support structured
  replies. Start the reviewer with {flag} <name> to use another model, or choose another model provider."

**S5 `App.tsx` stale alert.** `picker-hosted-key-ready.png`: after the user picks Anthropic API, the
"No model provider can be chosen…" alert stays below. Clear a start-up error when the choice changes.

**S6 `hosted.py` BAD_MODEL (CLI "Can't start:" / "Can't run the evaluation:").** It mixes "model name"
and "model id". `BAD_MODEL = "The value given to {flag} isn't a valid {vendor} model name. Use one such
as {example}, with only {rule}."`

## NIT

- **N1 `hosted.py` TOO_LARGE:** "This pull request is too large for {model}. Choose another model
  provider."
- **N2 `hosted.py` REFUSED/TRUNCATED/BAD_REQUEST:** "try another provider" → "choose another model
  provider". That's the picker's own label.
- **N3 README "What the messages mean":** after S4, "choose another model with the flag the message
  names" → "start the reviewer with the flag the message names". Add: **"can't use …":** "the key
  doesn't have access to that model. Check its permissions, or start the reviewer with another model."
  The rejected-key bullet already matches S1.
- **N4 `ProviderSelect.tsx:70` placeholders are fine.** Keep "Choose a model provider" and "No model
  provider is ready".

## Checked and fine

- The ready status with the last four characters (…6d15) and "Reviews send the pull request's code to
  Anthropic".
- The "(not ready)" text suffix: not color alone.
- `aria-describedby` on the picker, and `role="alert"` on failures.
- The report's "Model: Anthropic API, using claude-sonnet-5-5" (`report-via-anthropic-api.png`).
- The fixture's injected markdown/javascript links are rendered as inert text.
- CLI `--provider` help and model-flag help, where ids are the right vocabulary.

## Re-check after fix round 1 (2026-12-10)

Verdict: PASS. I re-read hosted.py, selection.py, App.tsx, ProviderSelect.tsx, review/jobs.py and the
README section, and inspected the 7 regenerated screenshots (all timestamped 22:57).

| Finding | Status | Evidence |
|---|---|---|
| B1 (D1) specific job errors | Closed | review-error-rejected-key.png and review-error-quota.png show the adapter copy word for word. `failure_for` passes a message through only when it's `fixed_copy` with an `llm_*` code; otherwise it uses the new `llm_unavailable` fallback. |
| B2 (D2) picker refresh | Closed | review-error-rejected-key.png shows the placeholder, and "Anthropic API" is now under "Not ready:" with its rejected-key reason. The choice is cleared, never switched (`App.tsx` refresh effect); `needsChoice` then makes the user choose again. |
| B3 (D3) no-choice alert | Closed | review-no-provider-chosen.png shows a one-line alert with no id, and focus moves to the picker. The hint is in `aria-describedby`. Server copy matches, with the details dropped from the pick-only branch. |
| S1 KEY_REJECTED | Closed | Per-vendor `console` is in place; picker-after-rejected-key.png shows it. |
| S2 QUOTA | Closed | Matches. Optional NIT (a gap in my own S2 wording): for Gemini it reads "Your Gemini account…". Use `{company}`: "Your {company} account is out of credit or quota. Check billing in {console}, then try again." |
| S3 READY / FREE_TIER_NOTE | Closed in code | `{company}` = Google for gemini_api, and `status_note=FREE_TIER_NOTE`. No screenshot shows the Gemini ready state. |
| S4 NO_ACCESS / MODEL_UNKNOWN / BAD_REQUEST | Closed | Matches. |
| S5 stale alert | Closed | picker-hosted-key-ready.png has no alert; `onChange` clears an `error` state. |
| S6 BAD_MODEL | Closed | Matches. |
| N1 TOO_LARGE, N2 "choose another model provider" | Closed | Matches. |
| N3 README | Closed | The "can't use …" bullet was added, and the flag bullet now says "start the reviewer". |
