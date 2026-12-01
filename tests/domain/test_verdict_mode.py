"""Every verdict says which review mode produced it (FR7, AC4)."""

import pytest
from pydantic import ValidationError

from pr_evidence_reviewer.domain.verdicts import ClaimVerdict
from pr_evidence_reviewer.errors import DeepReviewUnsupportedError, ReviewerError


def verdict(**overrides: object) -> ClaimVerdict:
    fields: dict[str, object] = {
        "claim_id": "c1",
        "status": "supported",
        "explanation": "",
        "citations": [],
    }
    fields.update(overrides)
    return ClaimVerdict.model_validate(fields)


def test_a_verdict_is_standard_unless_it_says_otherwise() -> None:
    assert verdict().mode == "standard"
    assert verdict(mode="deep").mode == "deep"


@pytest.mark.parametrize("mode", ["fast", "Deep", "", None])
def test_an_unknown_mode_fails_validation(mode: object) -> None:
    with pytest.raises(ValidationError):
        verdict(mode=mode)


def test_the_mode_is_in_the_serialised_verdict() -> None:
    assert verdict().model_dump()["mode"] == "standard"


def test_deep_review_refusal_is_a_422_with_a_stable_code() -> None:
    error = DeepReviewUnsupportedError("Codex can't do a deep review.")

    assert isinstance(error, ReviewerError)
    assert error.http_status == 422
    assert error.code == "deep_review_unsupported"
    assert error.message == "Codex can't do a deep review."
