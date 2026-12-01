"""The review id that ties together every log line written while one review is handled."""

import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_REVIEW_ID = re.compile(r"[A-Za-z0-9-]{8,64}")

_review_id: ContextVar[str | None] = ContextVar("review_id", default=None)


def current_review_id() -> str | None:
    """The id of the review being handled, or None outside one."""
    return _review_id.get()


def new_review_id() -> str:
    return uuid.uuid4().hex


def is_valid_review_id(value: str | None) -> bool:
    """8 to 64 ASCII letters, digits, or hyphens: safe to echo in a header and a log line."""
    return value is not None and _REVIEW_ID.fullmatch(value) is not None


@contextmanager
def review_context(review_id: str) -> Iterator[None]:
    """Attach `review_id` to every log line written inside the block, then restore the previous id."""
    token = _review_id.set(review_id)
    try:
        yield
    finally:
        _review_id.reset(token)
