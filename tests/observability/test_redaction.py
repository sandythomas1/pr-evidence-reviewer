"""Secret redaction: every token and key shape is masked; ordinary text is left alone.

Fake secrets are assembled from pieces so no complete key shape sits in the source file.
"""

import threading
from typing import Any

import pytest

from pr_evidence_reviewer.observability.redaction import (
    MIN_SECRET_LENGTH,
    SecretRegistry,
    redact,
)

BODY = "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0"

GITHUB_CLASSIC = [prefix + "_" + BODY[:36] for prefix in ("ghp", "gho", "ghu", "ghs", "ghr")]
GITHUB_FINE_GRAINED = "github_pat_" + "11ABCDEFG0" + "_" + BODY + "xyz"
ANTHROPIC = "sk-" + "ant-api03-" + BODY + "-_" + BODY
OPENAI_PROJECT = "sk-" + "proj-" + BODY + "_-" + BODY
OPENAI_LEGACY = "sk-" + BODY[:20] + "T3BlbkFJ" + BODY[:20]
GOOGLE = "AI" + "za" + "Sy" + BODY[:33]

KEY_SHAPES = [
    *GITHUB_CLASSIC,
    GITHUB_FINE_GRAINED,
    ANTHROPIC,
    OPENAI_PROJECT,
    OPENAI_LEGACY,
    GOOGLE,
]


@pytest.mark.parametrize("secret", KEY_SHAPES)
def test_each_key_shape_is_masked_inside_a_sentence(secret: str) -> None:
    text = f"call failed with {secret} while fetching"

    masked = redact(text, SecretRegistry())

    assert secret not in masked
    assert masked.startswith("call failed with [REDACTED")
    assert masked.endswith(" while fetching")


@pytest.mark.parametrize("secret", KEY_SHAPES)
def test_no_fragment_of_a_key_survives(secret: str) -> None:
    masked = redact(f"x={secret}&y=1", SecretRegistry())

    assert BODY[:12] not in masked
    assert BODY[-12:] not in masked


def test_github_token_with_a_shorter_body_is_still_masked() -> None:
    token = "ghp_" + BODY[:22]

    assert token not in redact(token, SecretRegistry())


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Authorization: Bearer abc.def-ghi_jkl", "Authorization: Bearer "),
        ("authorization: token plainvalue123", "authorization: token "),
        ("{'Authorization': 'token plainvalue123'}", "{'Authorization': 'token "),
        ('{"authorization": "Basic dXNlcjpwYXNz=="}', '{"authorization": "Basic '),
        ("AUTHORIZATION=Bearer zzz/yy+xx==", "AUTHORIZATION=Bearer "),
        ("Proxy-Authorization: Basic cHJveHk6cGFzcw==", "Proxy-Authorization: Basic "),
        ("authorization: opaquevalue99", "authorization: "),
    ],
)
def test_authorization_header_values_are_masked(text: str, kept: str) -> None:
    masked = redact(text, SecretRegistry())

    assert masked.startswith(kept + "[REDACTED")
    for secret in ("abc.def", "plainvalue123", "dXNlcjpw", "zzz/yy", "cHJveHk6", "opaquevalue"):
        assert secret not in masked


def test_authorization_masking_keeps_the_surrounding_quotes() -> None:
    masked = redact("{'Authorization': 'token plainvalue123', 'Accept': 'json'}", SecretRegistry())

    assert masked == "{'Authorization': 'token [REDACTED:authorization]', 'Accept': 'json'}"


def test_token_query_parameters_are_masked() -> None:
    url = "https://codeload.github.com/o/r/legacy.tar.gz/abc?token=OPAQUE7f3a9c&x=1"

    masked = redact(url, SecretRegistry())

    assert "OPAQUE7f3a9c" not in masked
    assert masked.endswith("?token=[REDACTED:url_token]&x=1")


@pytest.mark.parametrize(
    "text",
    [
        "Checkout fetched for the pull request in 1234 ms",
        "head commit 0123456789abcdef0123456789abcdef01234567",
        "C:/Users/someone/AppData/Local/pr-evidence-reviewer/cache/checkouts/ab/cd.json",
        "/home/someone/.cache/pr-evidence-reviewer/packets/k/p.json",
        "https://github.com/o/r/pull/1",
        "the token expired, sign in again",
        "token",
        "sk-",
        "sk- is a prefix",
        "a risk-assessmentdocumentationthing here",
        "task-0123456789abcdefghijklmn",
        "authorization failed",
        "Authorization",
        "gh_ghp_",
        "AIza",
        "api key ending in …1234",
        "[REDACTED:github_token]",
        "",
    ],
)
def test_ordinary_text_is_untouched(text: str) -> None:
    assert redact(text, SecretRegistry()) == text


@pytest.mark.parametrize("secret", KEY_SHAPES)
def test_redaction_is_idempotent(secret: str) -> None:
    once = redact(f"Authorization: Bearer {secret} and {secret}", SecretRegistry())

    assert redact(once, SecretRegistry()) == once


def test_masking_never_introduces_quotes_or_backslashes() -> None:
    text = '"Authorization": "Bearer abc\\"def"'

    masked = redact(text, SecretRegistry())

    assert masked.count('"') == text.count('"')
    assert masked.count("\\") == text.count("\\")


def test_a_registered_secret_is_masked_by_value() -> None:
    registry = SecretRegistry()
    registry.register("plain-opaque-secret-value")

    masked = redact("loaded plain-opaque-secret-value from disk", registry)

    assert masked == "loaded [REDACTED:secret] from disk"


def test_registered_secrets_mask_every_occurrence_including_overlaps() -> None:
    registry = SecretRegistry()
    registry.register("AAAABBBBCCCC")
    registry.register("BBBBCCCCDDDD")

    masked = redact("x AAAABBBBCCCCDDDD y AAAABBBBCCCC", registry)

    assert masked == "x [REDACTED:secret] y [REDACTED:secret]"


def test_the_longer_registered_secret_wins_when_one_contains_another() -> None:
    registry = SecretRegistry()
    registry.register("short-secret")
    registry.register("short-secret-with-tail")

    assert redact("v=short-secret-with-tail;", registry) == "v=[REDACTED:secret];"


@pytest.mark.parametrize("value", ["", "a", "abc", "x" * (MIN_SECRET_LENGTH - 1)])
def test_short_secrets_are_refused(value: str) -> None:
    registry = SecretRegistry()

    with pytest.raises(ValueError, match="too short"):
        registry.register(value)

    assert redact("a" * 30, registry) == "a" * 30


def test_registering_the_same_secret_twice_is_harmless() -> None:
    registry = SecretRegistry()
    registry.register("same-secret-value")
    registry.register("same-secret-value")

    assert redact("same-secret-value", registry) == "[REDACTED:secret]"


def test_registration_is_safe_from_many_threads() -> None:
    registry = SecretRegistry()
    secrets = [f"concurrent-secret-{n:04d}" for n in range(200)]

    threads = [threading.Thread(target=registry.register, args=(s,)) for s in secrets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    text = " ".join(secrets)
    assert "concurrent-secret" not in redact(text, registry)


def test_the_default_registry_is_used_when_none_is_given() -> None:
    from pr_evidence_reviewer.observability.redaction import register_secret

    register_secret("default-registry-secret-41b2")

    assert "default-registry-secret-41b2" not in redact("v default-registry-secret-41b2")


# Security audit round 1: escapes and encodings in front of a key must not hide it.
ESCAPED_PREFIXES = [
    ("repr newline", lambda key: repr("x\n" + key)),
    ("repr tab", lambda key: repr("x\t" + key)),
    ("repr carriage return", lambda key: repr("x\r" + key)),
    ("bytes repr", lambda key: repr(("x\n" + key).encode())),
    ("hex escape", lambda key: repr("x\x0b" + key)),
    ("unicode escape", lambda key: "x\u00e9" + key),
    ("url-encoded equals", lambda key: "q%3D" + key),
    ("url-encoded space", lambda key: "a%20" + key),
]


@pytest.mark.parametrize("secret", KEY_SHAPES)
@pytest.mark.parametrize(("_name", "wrap"), ESCAPED_PREFIXES)
def test_keys_after_an_escape_or_encoding_are_masked(_name: str, wrap: Any, secret: str) -> None:
    masked = redact(wrap(secret), SecretRegistry())

    assert secret not in masked
    assert BODY[:12] not in masked
    assert "[REDACTED:" in masked


@pytest.mark.parametrize(
    "text",
    [
        "disk-0123456789abcdefghijklmn",
        "risk-0123456789abcdefghijklmn",
        "task-0123456789abcdefghijklmn",
        "?code=abcdef123456",
        "the api key is stored in the settings file",
        "x-api-key header missing",
    ],
)
def test_more_ordinary_text_is_untouched(text: str) -> None:
    assert redact(text, SecretRegistry()) == text


@pytest.mark.parametrize(
    ("text", "kept", "hidden"),
    [
        ("(b'authorization', b'Basic dXNlcjpwYXNz')", "(b'authorization', b'Basic ", "dXNlcjpw"),
        ("[('authorization', 'Bearer abc.def')]", "[('authorization', 'Bearer ", "abc.def"),
        ('{"authorization": ["Bearer abc.def"]}', '{"authorization": ["Bearer ', "abc.def"),
        ("Authorization%3A%20Bearer%20abc.def", "Authorization%3A%20Bearer%20", "abc.def"),
        ("x-api-key: opaquevalue123", "x-api-key: ", "opaquevalue123"),
        ("{'X-Api-Key': 'opaquevalue123'}", "{'X-Api-Key': '", "opaquevalue123"),
        ("api-key: opaquevalue123", "api-key: ", "opaquevalue123"),
        ("x-goog-api-key: opaquevalue123", "x-goog-api-key: ", "opaquevalue123"),
        ("(b'x-api-key', b'opaquevalue123')", "(b'x-api-key', b'", "opaquevalue123"),
    ],
)
def test_more_header_forms_are_masked(text: str, kept: str, hidden: str) -> None:
    masked = redact(text, SecretRegistry())

    assert masked.startswith(kept + "[REDACTED:")
    assert hidden not in masked
    assert redact(masked, SecretRegistry()) == masked


DIGEST = 'Digest username="Mufasa", realm="x", nonce="dcd98b7102", response="6629fae49393"'


def test_the_whole_digest_value_is_masked() -> None:
    masked = redact(f"Authorization: {DIGEST}", SecretRegistry())

    assert masked == "Authorization: Digest [REDACTED:authorization]"


def test_a_digest_value_in_a_header_dict_keeps_the_next_header() -> None:
    masked = redact(f"{{'Authorization': '{DIGEST}', 'Accept': 'json'}}", SecretRegistry())

    assert masked == "{'Authorization': 'Digest [REDACTED:authorization]', 'Accept': 'json'}"
    assert redact(masked, SecretRegistry()) == masked


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("https://h/cb#access_token=OPAQUE7f3a9c&x=1", "https://h/cb#access_token="),
        ("https://h/t?client_secret=OPAQUE7f3a9c", "https://h/t?client_secret="),
        ("https://h/t?apikey=OPAQUE7f3a9c", "https://h/t?apikey="),
        ("https://h/f?signature=OPAQUE7f3a9c", "https://h/f?signature="),
        ("https://h/f?a=1&sig=OPAQUE7f3a9c", "https://h/f?a=1&sig="),
    ],
)
def test_more_url_secrets_are_masked(url: str, kept: str) -> None:
    masked = redact(url, SecretRegistry())

    assert masked.startswith(kept + "[REDACTED:url_token]")
    assert "OPAQUE7f3a9c" not in masked


def test_anthropic_key_glued_to_a_word_is_still_masked() -> None:
    key = "sk-" + "ant-api03-" + "Ab1_" * 20
    assert redact("key1" + key) == "key1[REDACTED:anthropic_key]"
