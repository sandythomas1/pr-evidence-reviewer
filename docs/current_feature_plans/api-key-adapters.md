# API-key adapters for Anthropic, OpenAI and Gemini (#22)
Branch: feature/22-api-key-adapters · Lead run: 2026-12-10 · Status: ready
Intent: a stored API key makes its vendor a review provider. AC: one httpx adapter per vendor (no SDKs, Sandy
2026-12-10); native structured output + our validation; timeouts, backoff retries, clear auth/quota errors;
HTTP stubbed in tests.
Change surfaces: architecture (shared HTTP transport), security/data (keys, PR code sent to vendors), provider
status copy (user-visible in the provider picker).
Likely touch points: src/pr_evidence_reviewer/llm/ (new adapters + shared transport, selection.py), config.py,
cli.py, api/app.py, README, tests/llm/.
Coordination: none. Other plans in this folder are for merged features (stale).
