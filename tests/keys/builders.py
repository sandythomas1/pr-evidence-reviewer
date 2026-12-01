"""Test keys, built from pieces at runtime so no secret-shaped literal sits in the repository."""

import secrets


def make_key(tag: str = "k") -> str:
    """A valid, unique API key that matches none of the redactor's built-in shapes."""
    return "test-" + tag * 20 + secrets.token_hex(4)


def make_canary() -> str:
    """A unique marker to look for in errors, logs and responses."""
    return "canary-" + secrets.token_hex(8)
