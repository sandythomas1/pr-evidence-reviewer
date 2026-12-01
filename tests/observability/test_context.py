import asyncio
import uuid

import pytest

from pr_evidence_reviewer.observability.context import (
    current_review_id,
    is_valid_review_id,
    new_review_id,
    review_context,
)


def test_outside_a_review_there_is_no_review_id() -> None:
    assert current_review_id() is None


def test_review_context_sets_the_id_and_resets_it_after() -> None:
    with review_context("review-1234"):
        assert current_review_id() == "review-1234"

    assert current_review_id() is None


def test_review_context_resets_even_when_the_body_raises() -> None:
    with pytest.raises(RuntimeError), review_context("review-1234"):
        raise RuntimeError("boom")

    assert current_review_id() is None


def test_review_ids_are_isolated_between_concurrent_tasks() -> None:
    async def handle(review_id: str) -> str | None:
        with review_context(review_id):
            await asyncio.sleep(0)
            return current_review_id()

    async def both() -> list[str | None]:
        return list(await asyncio.gather(handle("review-aaaa"), handle("review-bbbb")))

    assert asyncio.run(both()) == ["review-aaaa", "review-bbbb"]


def test_new_review_ids_are_valid_and_unique() -> None:
    first, second = new_review_id(), new_review_id()

    assert first != second
    assert is_valid_review_id(first)
    assert uuid.UUID(hex=first)


@pytest.mark.parametrize("value", ["abcd1234", "A" * 64, str(uuid.uuid4()), "0f1e2d3c-review"])
def test_accepts_8_to_64_letters_digits_and_hyphens(value: str) -> None:
    assert is_valid_review_id(value)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "short7",
        "A" * 65,
        "has space1",
        "abcd1234\n",
        "abcd_1234",
        "abcd1234;drop",
        '"quoted"id',
        "ünïcode-id",
    ],
)
def test_rejects_anything_else(value: str | None) -> None:
    assert not is_valid_review_id(value)
