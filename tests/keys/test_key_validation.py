"""`validate_api_key`: one line of printable ASCII, no spaces or quotes, 12 to 512 characters."""

import pytest

from pr_evidence_reviewer.errors import InvalidApiKeyError
from pr_evidence_reviewer.keys.store import INVALID_KEY, MAX_KEY_LENGTH, validate_api_key
from pr_evidence_reviewer.observability.redaction import MIN_SECRET_LENGTH
from tests.keys.builders import make_canary, make_key


@pytest.mark.parametrize("length", [MIN_SECRET_LENGTH, MAX_KEY_LENGTH])
def test_lengths_at_the_bounds_are_accepted(length: int) -> None:
    key = "k" * length

    assert validate_api_key(key) == key


@pytest.mark.parametrize("length", [0, MIN_SECRET_LENGTH - 1, MAX_KEY_LENGTH + 1])
def test_lengths_outside_the_bounds_are_refused(length: int) -> None:
    with pytest.raises(InvalidApiKeyError) as caught:
        validate_api_key("k" * length)

    assert caught.value.message == INVALID_KEY


def test_the_bounds_are_12_and_512() -> None:
    assert (MIN_SECRET_LENGTH, MAX_KEY_LENGTH) == (12, 512)


@pytest.mark.parametrize(
    "character",
    [
        pytest.param(" ", id="space"),
        pytest.param("\t", id="tab"),
        pytest.param("\n", id="inner newline"),
        pytest.param("\r", id="inner carriage return"),
        pytest.param("é", id="non-ASCII"),
        pytest.param('"', id="double quote"),
        pytest.param("'", id="single quote"),
        pytest.param("\\", id="backslash"),
        pytest.param("\x7f", id="DEL"),
        pytest.param("\x00", id="NUL"),
    ],
)
def test_characters_outside_the_allowed_set_are_refused(character: str) -> None:
    key = make_key()

    with pytest.raises(InvalidApiKeyError):
        validate_api_key(key[:10] + character + key[10:])


def test_every_printable_character_but_quotes_and_backslash_is_accepted() -> None:
    allowed = "".join(chr(code) for code in range(0x21, 0x7F) if chr(code) not in "\"'\\")

    assert validate_api_key(allowed) == allowed


def test_surrounding_whitespace_is_stripped() -> None:
    key = make_key()

    assert validate_api_key(f"  {key}\r\n") == key


def test_a_refused_value_is_never_echoed() -> None:
    canary = make_canary()

    with pytest.raises(InvalidApiKeyError) as caught:
        validate_api_key(f"{canary} {canary}")

    assert canary not in str(caught.value)
    assert canary not in repr(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_the_message_states_the_rule() -> None:
    assert "12 to 512 printable characters" in INVALID_KEY
