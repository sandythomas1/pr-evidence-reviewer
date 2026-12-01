# 0004 — HTTP model providers stay on this machine unless the person says otherwise

- **Status:** Accepted
- **Date:** 2026-12-01
- **Deciders:** Sandy Thomas (owner)

## Context

Ollama (#20) is the first provider reached over HTTP instead of a signed-in CLI. Every review sends the PR's
code to the provider, so a wrong URL, a proxy or a redirect would send private code somewhere else. API-key
adapters (Anthropic, OpenAI, Gemini) and stored settings (#21) come next and will reuse these rules.

## Decision

- **User-set endpoints** (Ollama today): loopback by default, checked from the text with no DNS. `localhost` is
  trusted to the machine's own resolver, which its owner controls. Another host needs `--ollama-allow-remote`,
  which prints a warning (saying "unencrypted" for http). The URL is checked once at startup and rebuilt from
  the checked parts; no request field reaches the HTTP client.
- **The remote opt-in is CLI-only.** It is never settable through the HTTP API, including by #21's settings.
- **Vendor API-key adapters** use a hard-coded https origin with certificate checks on (`verify=True`) and no
  base-URL override from the environment or settings. A stored key is bound to its origin: changing the URL
  clears the key.
- **Settings writes** check `Origin` (or a custom header) as well as the host allowlist.
- **Transport rules for every HTTP provider:** `trust_env=False`, no redirects, a raw-byte cap with any
  `Content-Encoding` but identity refused, a total deadline, JSON parsing that treats `ValueError` and
  `RecursionError` as unreadable, no `tools` field and no request-derived URL. Errors use fixed messages and
  log only the status code.
- **Raw-text providers** (Ollama now): special tokens in the PR text get a reversible escape, undone in the
  reply. The model's own context window is read first, and a prompt that can't fit, an unknown window or
  token counts (worst case one per byte) near its edge are refused, never cut.

*Rejected:* resolving the host to check loopback (a name can resolve elsewhere by send time); Ollama's own
`OLLAMA_HOST` (a server bind address, often `0.0.0.0`); an environment variable for the URL (a second config
channel that's easy to forget).

## Consequences

- Any local process that binds Ollama's port first can read the PR's code. That comes with an unauthenticated
  local service; replies are still validated and citations checked.
- A remote Ollama is deliberate and warned about at every start; new HTTP providers meet these rules first.
