# Threat model: ollama-adapter (#20)

> security-reviewer · threat-model · 2026-12-01 (overnight run) · Inputs: spec.md, plan.md, tasks.md, ADR 0001–0003,
> `llm/`, `api/`, `config.py`, `cli.py`, `review/standard.py`, `evidence/`. Static analysis only, plus one offline
> probe that ran `urllib.parse.urlsplit` and `httpx.URL` (0.28.1) on Python 3.12.9 over about 40 URL strings.
> **VERIFIED** means checked in code or by the probe. **SUSPECTED** means it depends on Ollama internals that
> this run couldn't check. CRITICAL and HIGH findings block the ship.

## Assets
- **PR content and private source**: it must not leave the machine unless the person opts in.
- **Verdict integrity**: the PR author is the adversary the tool exists to check.
- **Runner availability**: the event loop, the anyio threadpool (40 tokens), and the asyncio default executor.
- **Local metadata**: installed model names, sizes, and the configured URL. Low value.

## Trust boundaries and entry points
1. **Operator config → endpoint.** `--ollama-url`, `--ollama-model`, `--ollama-allow-remote`. These are trusted, but
   a person can make a mistake or follow a hostile README. The URL check is the main control for confidentiality.
2. **Browser → runner.** The UI is same-origin. A hostile page can send simple GETs, but it can't read responses
   (there's no CORS middleware) and it can't POST JSON (preflight). `TrustedHostMiddleware` blocks DNS rebinding.
3. **Runner → Ollama, and back.** The peer may be the real Ollama, any local process that took port 11434 first,
   an opted-in remote server, or a network attacker on remote `http`. Treat every reply byte as hostile.
4. **PR author → prompt.** The diff, the description and repository text all reach the model. The reply is
   steerable, then schema-validated and citation-checked.
5. **Process environment → httpx.** Proxy variables, `.netrc`, `SSL_CERT_FILE`.

## Verified as sound in the plan (no change needed)
- **SSRF: CLEAR.** Nothing in a request reaches the URL. `provider` only picks among the fixed instances
  (`llm/selection.py`). The models route takes no parameters. The model name goes only in the JSON body, never in a
  URL path.
- **Loopback literals.** The probe confirmed these refusals: `2130706433`, `0x7f.1`, `0177.0.0.1`, `127.1`,
  `0.0.0.0`, `::127.0.0.1`, `localhost..`, `localhost%2e`, the Cyrillic `lоcalhost` (httpx would send
  `xn--lcalhost-nbh`), fullwidth `ｌｏｃａｌｈｏｓｔ`, and `127。0。0。1`, which httpx normalises to 127.0.0.1 (a
  refusal of a loopback address, so it's safe). Raw `@` catches `127.0.0.1\@evil.com`, which httpx would send to
  evil.com. Every differential found goes the safe way. On 3.12.9, `::ffff:127.0.0.1` and `::1%eth0` are already
  `is_loopback`. Keep the explicit `ipv4_mapped` check for older 3.12 patch releases.
- **Proxies and redirects.** `trust_env=False` drops `*_PROXY`, `.netrc` and the SSL environment variables. httpx
  doesn't follow redirects by default, and the plan also sets `follow_redirects=False`.
- **Event loop.** Only `api/claims.py:39` and `api/verdicts.py:87` call `select_provider` from async code (grep).
  `GET /api/providers` is a sync `def`. `resolve_provider` covers both callers.
- **Error text.** Messages are fixed, raised `from None`, never read from the body, and log only `status_code`.

## Threats (ranked by likelihood × impact)

**T1 HIGH (T) · SUSPECTED · PR text forges chat-template turns (bypasses evidence-packet T10)**
- *Scenario:* the PR diff or description contains `<|eot_id|><|start_header_id|>system<|end_header_id|>`,
  `<|im_end|><|im_start|>system`, `[/INST]`, `<end_of_turn><start_of_turn>user` or `<|end|><|start|>`. Ollama renders
  messages through the model's template and tokenizes the result, special tokens included. Those strings become
  real turn boundaries, and the attacker's "system" text tells the model to mark every claim supported. Gutters and
  random boundary markers (`review/verdicts.py:235`) don't help, because the forgery happens below the text level.
  Hosted vendors (Claude Code, Codex) don't parse special tokens in user text, so this risk is new with Ollama.
- *Evidence:* plan §complete_structured sends `user_content` verbatim. There's no neutralisation in `evidence/escape.py`.
- *Required change:* in `llm/ollama.py`, neutralise template-token shapes in `user_content` before sending:
  `<|…|>` and `<｜…｜>` (≤ 64 chars, no newline), `</?s>`, `<(start|end)_of_turn>`, and
  `\[/?(INST|SYSTEM_PROMPT|AVAILABLE_TOOLS|TOOL_RESULTS|TOOL_CALLS)\]`. Break them visibly, for example
  `<|` → `<|` and `[INST]` → `[INST]`, so no tokenizer sees the token. Never alter the system prompt.
  Document the residual: a quote of a neutralised line won't match the checkout, so its citation is dropped and
  shows as a gap.
- *Test:* a request whose user content holds each shape. The body recorded by MockTransport contains none of them,
  and the rest of the text is byte-identical.

**T2 HIGH (T) · SUSPECTED · PR author forces context truncation that drops the system prompt**
- *Scenario:* `num_ctx` comes from `chars // 3` (plan §num_ctx). Punctuation noise, emoji, CJK or base64-like text
  costs close to 1 token per byte, so a 20k-char dense diff in a 30k-char prompt is sized at 16384 tokens but
  needs about 23k. When the input exceeds `num_ctx`, Ollama keeps the first `num_keep` tokens (a handful) and drops
  what follows. That removes the system prompt and the opening boundary, so the model follows the attacker's tail.
  The verdict is still schema-valid. The Budgets allow about 190k chars per prompt (`evidence/builder.py:89`), so this
  is reachable.
- *Required change (all three):*
  (a) Estimate from **UTF-8 bytes**, not characters: `ceil(bytes / 2) + 4096`. Keep the power-of-two rounding and the
  65536 ceiling. Over the ceiling raises `TOO_LONG` (fail closed).
  (b) Set `options.num_keep` to the system prompt's UTF-8 byte count, an upper bound on its tokens, so any
  truncation removes evidence rather than instructions.
  (c) Fail closed after the reply: if `prompt_eval_count + eval_count >= num_ctx - 256`, raise
  `ProviderFailedError(TOO_LONG)`, not a verdict. The counts may leave out cached prefix tokens, which is why (a)
  and (b) are primary.
- *Test:* a 4-byte emoji or CJK prompt sizes larger than the same number of ASCII characters. The body carries
  `num_keep`. A reply with counts at the ceiling becomes `TOO_LONG`.

**T3 MEDIUM (D) · VERIFIED (design) · No total deadline: per-phase timeouts let a slow drip hang the runner**
- *Scenario:* `httpx.Timeout(1.0)` and `Timeout(300, connect=5)` bound each connect and each gap between chunks, not
  the whole exchange. A process squatting on 127.0.0.1:11434 (any unprivileged local user, or a buggy proxy) or an
  opted-in remote sends one byte every 0.9 s. `status()` never returns and `complete_structured` passes 300 s. Every
  `GET /api/providers` poll and every review pins another worker until the threadpool runs out and the UI hangs.
  A hostile page can trigger those GETs cross-origin.
- *Required change:* a monotonic **total** deadline. In the sync raw-read loop, check
  `time.monotonic() > deadline` (1.5 s for tags) on every chunk. Wrap the async exchange in
  `asyncio.timeout(DEFAULT_TIMEOUT_SECONDS)`. Map both to `STATUS_TIMEOUT` / `ProviderTimeoutError`. Inject the
  clock for tests.
- *Test:* a streamed MockTransport body with a fake clock that passes the deadline mid-stream gives a timeout.

**T4 MEDIUM (I) · VERIFIED (differential) · Validated URL ≠ connected URL; `localhost.` reaches DNS**
- *Scenario:* the plan validates with `urlsplit` and then hands the raw string to httpx. The probe found:
  - `" http://127.0.0.1:11434"`: urlsplit sees a loopback host, httpx sees host `''`.
  - A tab or newline inside the URL: urlsplit strips it and sees loopback, while httpx raises `InvalidURL`, which
    the CLI doesn't catch, so startup ends in a traceback.
  - `LOCALHOST.`: accepted, but httpx connects to `localhost.`. That is an absolute DNS name, which some resolvers
    (glibc's files backend) don't match against the hosts file, so a hostile network's DNS could answer it.
  - No off-machine differential exists today. Still, the confidentiality control depends on two parsers agreeing.
- *Required change:* refuse a raw URL with whitespace, control characters, a backslash or non-ASCII. Build the
  connect URL from the validated parts: `httpx.URL(scheme=s, host=normalised_host, port=p)`, where the normalised
  host is lower-case with no trailing dot, so `localhost.` connects to `localhost`. Assert that the result's
  `.host` equals the validated host. Catch `httpx.InvalidURL` in `ollama_endpoint` and raise `BAD_URL`. Refuse port 0.
- *Test:* add the probe cases above. Leading space and tab are refused, `LOCALHOST.` connects to host `localhost`,
  and `:0` is refused.

**T5 MEDIUM (D) · VERIFIED · Deep JSON raises `RecursionError`, which escapes the typed errors**
- *Scenario:* on 3.12.9, `json.loads("[" * 100000)` raises `RecursionError` (a `RuntimeError`), not `ValueError`. The
  plan catches only `ValueError` for the envelope, `message.content` and `/api/tags`. A hostile peer's 2 MiB reply,
  or a model coaxed into deep nesting, then escapes `_PROVIDER_ERRORS` (`review/standard.py:137`). The result is a
  500 and the whole review is lost, where AC2 and FR6 promise a typed failure. For `status()`, `/api/providers`
  returns a 500.
- *Required change:* parse all three through one `_load_json(raw: bytes)` helper that catches
  `(ValueError, RecursionError)` and maps them to `OUTPUT_UNREADABLE` or `MODEL_FORMAT` (`from None`). `status()`
  must catch everything from parsing, not only `ReviewerError`.
- *Test:* a deeply nested envelope, content and tags body each give the typed error, never a 500.

**T6 MEDIUM (I) · ADR 0004 rules are wrong or incomplete for the next HTTP providers**
- *Scenario:* "loopback-only unless opted in" can't apply to the planned Anthropic, OpenAI and Gemini API-key
  adapters, which are remote by design. #21 adds stored settings, and if the URL or the remote opt-in becomes
  writable over the HTTP API, any same-origin script, XSS or future CSRF gap becomes an exfiltration switch. A
  user-set OpenAI-compatible URL combined with a stored key would send the key wherever the URL points.
- *Required change:* ADR 0004 must state:
  1. User-configurable endpoints follow these rules (loopback by default, syntactic check, URL rebuilt from
     validated parts). Vendor adapters use a **hard-coded https origin** with `verify=True` and no base-URL override
     from the environment or settings.
  2. The remote opt-in is **CLI-only**, never writable through the API.
  3. A stored key is bound to its origin, so changing the URL clears the key.
  4. Every settings write checks `Origin` (or a custom header) as well as the host allowlist.
  5. Transport rules: `trust_env=False`, no redirects, a raw-byte cap with `Content-Encoding` refused, a total
     deadline (T3), `(ValueError, RecursionError)` parsing (T5), and never a `tools` field or a request-derived URL.
  6. Template-token neutralisation (T1) for any provider that tokenizes raw text.
- *Test:* none in code. The ADR is reviewed at audit.

## LOW (one line each)
- **L1** Loopback port squatting: any local process can bind 11434 before Ollama, then read PR code and shape replies
  (validated and citation-checked). This is inherent to an unauthenticated local service. Note it in the README and
  the module docstring.
- **L2** Remote `http`: PR code crosses the network in cleartext. When the scheme is http, the opt-in warning should
  say "unencrypted" explicitly.
- **L3** A cross-origin page can trigger (not read) `GET /api/providers/ollama/models`. That gives no oracle beyond
  timing, and T3 bounds the cost. Keep the app free of CORS middleware, and add a test that the route sends no
  `Access-Control-Allow-Origin`.
- **L4** `/api/tags` list: cap the entries (e.g. 1000) and never put a tags-supplied name in `detail`, a message or a
  log. React renders the names as text.
- **L5** `Content-Encoding` check: refuse every value except absent or `identity` (trimmed, case-insensitive), so
  `identity, gzip` is refused. Read with `iter_raw`/`aiter_raw` and parse the buffer, never `.json()`/`.text`.
- **L6** `raise … from None` still sets `__context__` to the httpx exception, which carries the URL. Standard
  logging hides it, but never pass the exception to anything that walks `__context__`. The leak test should
  assert `__suppress_context__`.
- **L7** `localhost` (no dot) is trusted to the OS resolver. That's accepted, because the machine's owner controls
  it. Record it in the ADR.
- **L8** `num_ctx` 65536 can exhaust RAM or VRAM on small machines (a 500 says "try a smaller model"). Accepted.
- **L9** With `--host 0.0.0.0`, the models list and Ollama-backed reviews are reachable from the LAN. That exposure
  already exists and the CLI warns about it.
- **L10** Tests use MockTransport, which skips proxy mounts. Add one test that the real client factory has
  `client.trust_env is False` and `follow_redirects is False` on both the sync and async clients.
- **L11** Usage counts: keep the non-bool `int ≥ 0` check, and cap them (e.g. ≤ 10^9) so a hostile peer can't put
  absurd numbers in the UI.

## Required before ship
T1 neutralisation and test · T2 byte-based sizing, `num_keep` and post-check. Then T3–T5 code with tests and T6 in
ADR 0004, all in this feature. The LOW items are recommended.
