"""Google's Gemini API (`generateContent`) with the person's own API key (`gemini_api`).

Not the Gemini CLI (`llm/gemini.py`), which uses the person's Google sign-in instead of a key.

What's sent: one `POST https://generativelanguage.googleapis.com/v1beta/models/<model>:generateContent`
with an empty query. The key goes only in the `x-goog-api-key` header, never `?key=`. The model name
in the path was checked at startup against a pattern that has no `/ ? # % :` or space (threat T7).
The body is exactly `systemInstruction`, `contents` and `generationConfig`, and `generationConfig` is
exactly `responseMimeType`, `responseJsonSchema` and `maxOutputTokens`. The schema goes in
`responseJsonSchema` (full JSON Schema), never `responseSchema` (an OpenAPI subset) or a tool. The PR
material is the one user part, byte for byte.

What's accepted: no `promptFeedback.blockReason`, exactly one candidate, `finishReason == "STOP"`,
and only text parts. Thought parts are skipped, so JSON that appears only in a thought gives no text.
`MAX_TOKENS` is a cut-off reply; `SAFETY`, `RECITATION`, `PROHIBITED_CONTENT`, `BLOCKLIST` and `SPII`
are declined; anything else, or any non-text part, is unreadable. Nothing partial is used.

On Google's free tier, Google may use prompts and replies to improve its products, and the ready
status says so (threat T8).

Never logged: the key, the URL, a header, the body or the reply (see `llm/hosted.py`).
"""

import re
from typing import Any, Final

import httpx

from pr_evidence_reviewer.keys.store import KeyProvider
from pr_evidence_reviewer.llm.base import StructuredRequest, Usage
from pr_evidence_reviewer.llm.hosted import (
    FREE_TIER_NOTE,
    MAX_OUTPUT_TOKENS,
    Failure,
    FailureKind,
    Text,
    Vendor,
    status_failure,
)
from pr_evidence_reviewer.llm.http_transport import token_count
from pr_evidence_reviewer.llm.schema import strict_json_schema

ORIGIN: Final = httpx.URL("https://generativelanguage.googleapis.com")
MODELS_PATH: Final = "/v1beta/models/"
DEFAULT_MODEL: Final = "gemini-3.8-flash"
BODY_KEYS: Final = frozenset({"systemInstruction", "contents", "generationConfig"})
GENERATION_CONFIG_KEYS: Final = frozenset(
    {"responseMimeType", "responseJsonSchema", "maxOutputTokens"}
)
_FINISH_REASONS: Final[dict[str, FailureKind]] = {
    "MAX_TOKENS": "truncated",
    "SAFETY": "refused",
    "RECITATION": "refused",
    "PROHIBITED_CONTENT": "refused",
    "BLOCKLIST": "refused",
    "SPII": "refused",
}
_ERROR_INFO: Final = "type.googleapis.com/google.rpc.ErrorInfo"
_QUOTA_FAILURE: Final = "type.googleapis.com/google.rpc.QuotaFailure"
_API_KEY_INVALID: Final = "API_KEY_INVALID"
_PER_DAY: Final = "PerDay"


def build(request: StructuredRequest[Any], model: str) -> tuple[str, dict[str, Any]]:
    return f"{MODELS_PATH}{model}:generateContent", {
        "systemInstruction": {"parts": [{"text": request.system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": request.user_content}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": strict_json_schema(request.json_schema()),
            "maxOutputTokens": MAX_OUTPUT_TOKENS,
        },
    }


def auth_headers(key: str) -> dict[str, str]:
    return {"x-goog-api-key": key}


def parse(envelope: object) -> Text | Failure:
    if not isinstance(envelope, dict):
        return Failure("unreadable")
    feedback = envelope.get("promptFeedback")
    if isinstance(feedback, dict) and feedback.get("blockReason") is not None:
        return Failure("refused")
    candidates = envelope.get("candidates")
    if not isinstance(candidates, list) or len(candidates) != 1:
        return Failure("unreadable")
    [candidate] = candidates
    finish = candidate.get("finishReason") if isinstance(candidate, dict) else None
    if finish != "STOP":
        return Failure(
            _FINISH_REASONS.get(finish, "unreadable") if isinstance(finish, str) else "unreadable"
        )
    text = _text(candidate.get("content"))
    if text is None:
        return Failure("unreadable")
    return Text(text=text, usage=_usage(envelope.get("usageMetadata")))


def classify(status: int, headers: httpx.Headers, body: object | None) -> Failure:
    """Google's `error.details` are only compared with fixed values, never quoted."""
    details = _details(body)
    if status == 400 and any(
        detail.get("@type") == _ERROR_INFO and detail.get("reason") == _API_KEY_INVALID
        for detail in details
    ):
        return Failure("key_rejected")
    if status == 429 and any(_PER_DAY in quota_id for quota_id in _quota_ids(details)):
        return Failure("quota")
    return status_failure(status)


def _text(content: object) -> str | None:
    """The joined text of the non-thought parts, or None if any part isn't text or none is left."""
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return None
    texts: list[str] = []
    for part in parts:
        text = part.get("text") if isinstance(part, dict) else None
        thought = part.get("thought", False) if isinstance(part, dict) else None
        if not isinstance(text, str) or not isinstance(thought, bool):
            return None
        if not thought:
            texts.append(text)
    return "".join(texts) if texts else None


def _details(body: object | None) -> list[dict[str, Any]]:
    error = body.get("error") if isinstance(body, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    if not isinstance(details, list):
        return []
    return [detail for detail in details if isinstance(detail, dict)]


def _quota_ids(details: list[dict[str, Any]]) -> list[str]:
    ids: list[str] = []
    for detail in details:
        violations = detail.get("violations") if detail.get("@type") == _QUOTA_FAILURE else None
        if isinstance(violations, list):
            ids += [
                quota_id
                for violation in violations
                if isinstance(violation, dict)
                and isinstance(quota_id := violation.get("quotaId"), str)
            ]
    return ids


def _usage(metadata: object) -> Usage:
    """Output counts the reply and the model's thinking, which are both billed as output."""
    if not isinstance(metadata, dict):
        return Usage()
    reply = token_count(metadata.get("candidatesTokenCount"))
    thoughts = token_count(metadata.get("thoughtsTokenCount", 0))
    output = token_count(reply + thoughts) if reply is not None and thoughts is not None else None
    return Usage(input_tokens=token_count(metadata.get("promptTokenCount")), output_tokens=output)


VENDOR: Final = Vendor(
    provider_id="gemini_api",
    name="Gemini API",
    vendor="Gemini",
    company="Google",
    console="Google AI Studio",
    key=KeyProvider.GEMINI,
    origin=ORIGIN,
    path_prefix=MODELS_PATH,
    model_flag="--gemini-model",
    # The model goes in the URL path: no '/', '?', '#', '%', ':' or whitespace (threat T7).
    model_pattern=re.compile(r"[a-z0-9][a-z0-9.-]{0,99}"),
    default_model=DEFAULT_MODEL,
    model_rule="lowercase letters, digits, '.' or '-'",
    body_keys=BODY_KEYS,
    build=build,
    auth_headers=auth_headers,
    parse=parse,
    classify=classify,
    status_note=FREE_TIER_NOTE,
)
