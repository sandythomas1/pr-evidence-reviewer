"""Anthropic's Messages API with the person's own API key (`anthropic_api`).

What's sent: one `POST https://api.anthropic.com/v1/messages` with the headers `x-api-key` and
`anthropic-version`, and a body of exactly `model`, `max_tokens`, `system`, `messages` and
`output_config`. The system prompt goes in `system`, the PR material is the one user message, byte
for byte, and the JSON Schema goes in `output_config.format` (never a tool). Schema constraints
Anthropic doesn't support are dropped from the copy sent; our own pydantic check still enforces them.

What's accepted: `stop_reason == "end_turn"` with exactly one text block. `max_tokens` is a cut-off
reply, `refusal` a declined one, and anything else (tool use, thinking blocks, a second block) is
unreadable. Nothing partial is used.

Never logged: the key, the URL, a header, the body or the reply (see `llm/hosted.py`).
"""

import re
from typing import Any, Final

import httpx

from pr_evidence_reviewer.keys.store import KeyProvider
from pr_evidence_reviewer.llm.base import StructuredRequest, Usage
from pr_evidence_reviewer.llm.hosted import (
    MAX_OUTPUT_TOKENS,
    Failure,
    Text,
    Vendor,
    error_string,
    status_failure,
)
from pr_evidence_reviewer.llm.http_transport import token_count
from pr_evidence_reviewer.llm.schema import strict_json_schema, without_keywords

ORIGIN: Final = httpx.URL("https://api.anthropic.com")
MESSAGES_PATH: Final = "/v1/messages"
API_VERSION: Final = "2023-06-01"
DEFAULT_MODEL: Final = "claude-sonnet-5-5"
BODY_KEYS: Final = frozenset({"model", "max_tokens", "system", "messages", "output_config"})
# Listed as unsupported in Anthropic's structured-output docs. Any other keyword is sent unchanged,
# so an unsupported one fails loudly (HTTP 400) instead of being weakened silently.
UNSUPPORTED_SCHEMA_KEYWORDS: Final = frozenset(
    {
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
    }
)
_CREDIT_BALANCE: Final = "credit balance"


def build(request: StructuredRequest[Any], model: str) -> tuple[str, dict[str, Any]]:
    schema = without_keywords(
        strict_json_schema(request.json_schema()), UNSUPPORTED_SCHEMA_KEYWORDS
    )
    return MESSAGES_PATH, {
        "model": model,
        "max_tokens": MAX_OUTPUT_TOKENS,
        "system": request.system_prompt,
        "messages": [{"role": "user", "content": request.user_content}],
        "output_config": {"format": {"type": "json_schema", "schema": schema}},
    }


def auth_headers(key: str) -> dict[str, str]:
    return {"x-api-key": key, "anthropic-version": API_VERSION}


def parse(envelope: object) -> Text | Failure:
    if not isinstance(envelope, dict):
        return Failure("unreadable")
    stop_reason = envelope.get("stop_reason")
    if stop_reason == "refusal":
        return Failure("refused")
    if stop_reason == "max_tokens":
        return Failure("truncated")
    blocks = envelope.get("content")
    if stop_reason != "end_turn" or not isinstance(blocks, list) or len(blocks) != 1:
        return Failure("unreadable")
    [block] = blocks
    text = block.get("text") if isinstance(block, dict) else None
    if not isinstance(block, dict) or block.get("type") != "text" or not isinstance(text, str):
        return Failure("unreadable")
    return Text(text=text, usage=_usage(envelope.get("usage")))


def classify(status: int, headers: httpx.Headers, body: object | None) -> Failure:
    """The body's `error.type` and `error.message` are only compared, never quoted."""
    if status == 402 or error_string(body, "type") == "billing_error":
        return Failure("quota")
    message = error_string(body, "message")
    if status == 400 and message is not None and _CREDIT_BALANCE in message.lower():
        return Failure("quota")
    return status_failure(status)


def _usage(usage: object) -> Usage:
    if not isinstance(usage, dict):
        return Usage()
    return Usage(
        input_tokens=token_count(usage.get("input_tokens")),
        output_tokens=token_count(usage.get("output_tokens")),
    )


VENDOR: Final = Vendor(
    provider_id="anthropic_api",
    name="Anthropic API",
    vendor="Anthropic",
    company="Anthropic",
    console="the Anthropic Console",
    key=KeyProvider.ANTHROPIC,
    origin=ORIGIN,
    path_prefix=MESSAGES_PATH,
    model_flag="--anthropic-model",
    model_pattern=re.compile(r"[a-z0-9][a-z0-9.-]{0,99}"),
    default_model=DEFAULT_MODEL,
    model_rule="lowercase letters, digits, '.' or '-'",
    body_keys=BODY_KEYS,
    build=build,
    auth_headers=auth_headers,
    parse=parse,
    classify=classify,
)
