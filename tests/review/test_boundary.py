"""fresh_boundary: one shared module, used by both prompt builders (audit F5)."""

import itertools

import pytest

from pr_evidence_reviewer.review import boundary, claim_extraction, verdicts
from pr_evidence_reviewer.review.boundary import MAX_BOUNDARY_DRAWS, fresh_boundary


def test_a_boundary_found_in_the_text_is_drawn_again() -> None:
    draws = iter(["0123456789abcdef", "", "fedcba9876543210"])

    assert fresh_boundary(lambda: next(draws), "x 0123456789abcdef y", "z") == "fedcba9876543210"


def test_a_generator_that_only_repeats_the_text_gives_up_after_the_draw_limit() -> None:
    counter = itertools.count()

    def stuck() -> str:
        next(counter)
        return "abc"

    with pytest.raises(RuntimeError):
        fresh_boundary(stuck, "abc")
    assert next(counter) == MAX_BOUNDARY_DRAWS


def test_both_prompt_builders_use_the_shared_boundary() -> None:
    assert claim_extraction.fresh_boundary is boundary.fresh_boundary
    assert verdicts.fresh_boundary is boundary.fresh_boundary
