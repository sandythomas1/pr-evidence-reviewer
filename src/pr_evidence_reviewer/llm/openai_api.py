"""OpenAI's Responses API with the person's own API key (`openai_api`).

What's sent: one `POST https://api.openai.com/v1/responses` with `Authorization: Bearer <key>`, and a
body of exactly `model`, `instructions`, `input`, `text`, `max_output_tokens` and `store`. The system
prompt is `instructions`, the PR material is the one user input, byte for byte, and the JSON Schema is
a strict `json_schema` format in `text.format` (never a tool). `store` is always false: the Responses
API otherwise keeps a copy of the request for 30 days.

What's accepted: `status == "completed"` with exactly one `message` item holding exactly one
`output_text` part. Reasoning items are ignored. A refusal part, or an incomplete reply stopped by
the content filter, is a declined reply; one stopped at `max_output_tokens` is cut off; any other
item (a function or tool call) or shape is unreadable. Nothing partial is used.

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
    FailureKind,
    Text,
    Vendor,
    error_string,
    status_failure,
)
from pr_evidence_reviewer.llm.http_transport import token_count
from pr_evidence_reviewer.llm.schema import strict_json_schema

ORIGIN: Final = httpx.URL("https://api.openai.com")
RESPONSES_PATH: Final = "/v1/responses"
DEFAULT_MODEL: Final = "gpt-5.6"
SCHEMA_NAME: Final = "review_reply"
BODY_KEYS: Final = frozenset(
    {"model", "instructions", "input", "text", "max_output_tokens", "store"}
)
_INCOMPLETE: Final[dict[str, FailureKind]] = {
    "max_output_tokens": "truncated",
    "content_filter": "refused",
}
_INSUFFICIENT_QUOTA: Final = "insufficient_quota"
_CONTEXT_LENGTH_EXCEEDED: Final = "context_length_exceeded"


def build(request: StructuredRequest[Any], model: str) -> tuple[str, dict[str, Any]]:
    return RESPONSES_PATH, {
        "model": model,
        "instructions": request.system_prompt,
        "input": [{"role": "user", "content": request.user_content}],
        "text": {
            "format": {
                "type": "json_schema",
                "name": SCHEMA_NAME,
                "schema": strict_json_schema(request.json_schema()),
                "strict": True,
            }
        },
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "store": False,
    }


def auth_headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def parse(envelope: object) -> Text | Failure:
    if not isinstance(envelope, dict):
        return Failure("unreadable")
    status = envelope.get("status")
    if status == "incomplete":
        details = envelope.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        return Failure(
            _INCOMPLETE.get(reason, "unreadable") if isinstance(reason, str) else "unreadable"
        )
    items = envelope.get("output")
    if status != "completed" or not isinstance(items, list):
        return Failure("unreadable")
    messages = _messages(items)
    if messages is None:
        return Failure("unreadable")
    parts = [part for message in messages for part in message]
    if any(isinstance(part, dict) and part.get("type") == "refusal" for part in parts):
        return Failure("refused")
    if len(messages) != 1 or len(parts) != 1:
        return Failure("unreadable")
    [part] = parts
    text = part.get("text") if isinstance(part, dict) else None
    if not isinstance(part, dict) or part.get("type") != "output_text" or not isinstance(text, str):
        return Failure("unreadable")
    return Text(text=text, usage=_usage(envelope.get("usage")))


def classify(status: int, headers: httpx.Headers, body: object | None) -> Failure:
    """The body's `error.code` and `error.type` are only compared, never quoted."""
    codes = {error_string(body, "code"), error_string(body, "type")}
    if status == 429 and _INSUFFICIENT_QUOTA in codes:
        return Failure("quota")
    if status == 400 and error_string(body, "code") == _CONTEXT_LENGTH_EXCEEDED:
        return Failure("too_large")
    return status_failure(status)


def _messages(items: list[object]) -> list[list[object]] | None:
    """The content parts of each message item, or None if any item is neither a message nor
    reasoning (a function or tool call), or a message's content isn't a list."""
    messages: list[list[object]] = []
    for item in items:
        kind = item.get("type") if isinstance(item, dict) else None
        if kind == "reasoning":
            continue
        content = item.get("content") if isinstance(item, dict) else None
        if kind != "message" or not isinstance(content, list):
            return None
        messages.append(content)
    return messages


def _usage(usage: object) -> Usage:
    if not isinstance(usage, dict):
        return Usage()
    return Usage(
        input_tokens=token_count(usage.get("input_tokens")),
        output_tokens=token_count(usage.get("output_tokens")),
    )


VENDOR: Final = Vendor(
    provider_id="openai_api",
    name="OpenAI API",
    vendor="OpenAI",
    company="OpenAI",
    console="the OpenAI Platform",
    key=KeyProvider.OPENAI,
    origin=ORIGIN,
    path_prefix=RESPONSES_PATH,
    model_flag="--openai-model",
    # ':' is for fine-tuned ids (`ft:...`). The model only ever goes in the body.
    model_pattern=re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}"),
    default_model=DEFAULT_MODEL,
    model_rule="letters, digits, '.', '_', ':' or '-'",
    body_keys=BODY_KEYS,
    build=build,
    auth_headers=auth_headers,
    parse=parse,
    classify=classify,
)
