"""The case schema: the same rules as the public label tests, plus the public-only license policy."""

from typing import Any

import pytest
from pydantic import ValidationError

from pr_evidence_reviewer.evaluation.cases import (
    EvalCase,
    PublicPolicyError,
    SplitFile,
    check_public_policy,
)
from tests.evaluation.builders import case_dict, claim_dict, mutate


def pending_case(**overrides: Any) -> dict[str, Any]:
    return case_dict(owner_reviewed=False, **overrides)


def verified_case(disputes: list[dict[str, Any]]) -> dict[str, Any]:
    data = pending_case()
    data["verification_status"] = "disputed" if disputes else "verified"
    data["verification"] = {
        "verifier": "test-verifier",
        "verified_at": "2026-01-03T00:00:00Z",
        "disputes": disputes,
        "notes": "Checked every claim.",
    }
    return data


def verdict_dispute(**overrides: Any) -> dict[str, Any]:
    dispute = {
        "claim_id": "c1",
        "field": "verdict",
        "labeler_value": "supported",
        "verifier_value": "insufficient_evidence",
        "note": "The cited lines do not show it.",
    }
    return dispute | overrides


def missed_claim_dispute(**overrides: Any) -> dict[str, Any]:
    dispute = {
        "claim_id": None,
        "field": "missed_claim",
        "labeler_value": None,
        "verifier_value": "supported",
        "quote": "Adds a test",
        "note": "A checkable claim the labeler skipped.",
    }
    return dispute | overrides


def test_valid_case_parses() -> None:
    case = EvalCase.model_validate(pending_case())

    assert case.case_id == "py-demo-7"
    assert [claim.id for claim in case.claims] == ["c1", "c2"]


def test_owner_reviewed_case_parses() -> None:
    case = EvalCase.model_validate(case_dict())

    assert case.owner_reviewed is True
    assert case.verification is not None


def test_rejects_an_extra_field() -> None:
    data = pending_case()
    data["surprise"] = 1

    with pytest.raises(ValidationError):
        EvalCase.model_validate(data)


def test_rejects_an_extra_field_on_a_claim() -> None:
    data = pending_case()
    data["claims"][0]["surprise"] = 1

    with pytest.raises(ValidationError):
        EvalCase.model_validate(data)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("claims", 0, "verdict"), "maybe"),
        (("claims", 0, "diff_only_verdict"), "unknown"),
        (("claims", 0, "kind"), "style"),
        (("claims", 0, "confidence"), "certain"),
        (("claims", 0, "evidence", 0, "type"), "comment"),
        (("language",), "rust"),
        (("split",), "test"),
        (("verification_status",), "done"),
    ],
)
def test_rejects_values_outside_the_enums(path: tuple[str | int, ...], value: Any) -> None:
    with pytest.raises(ValidationError):
        EvalCase.model_validate(mutate(pending_case(), path, value))


@pytest.mark.parametrize("verdict", ["supported", "contradicted"])
def test_rejects_decisive_verdict_without_evidence(verdict: str) -> None:
    data = mutate(pending_case(), ("claims", 0, "evidence"), [])
    data["claims"][0]["verdict"] = verdict
    data["claims"][0]["diff_only_verdict"] = "insufficient_evidence"

    with pytest.raises(ValidationError, match="needs evidence"):
        EvalCase.model_validate(data)


def test_rejects_diff_only_verdict_backed_only_by_file_evidence() -> None:
    data = mutate(pending_case(), ("claims", 0, "evidence", 0, "type"), "file")

    with pytest.raises(ValidationError, match="diff or ci evidence"):
        EvalCase.model_validate(data)


@pytest.mark.parametrize(("start", "end"), [(0, 3), (5, 4), (None, 4), (3, None)])
def test_rejects_bad_line_ranges(start: int | None, end: int | None) -> None:
    data = mutate(pending_case(), ("claims", 0, "evidence", 0, "start_line"), start)
    data["claims"][0]["evidence"][0]["end_line"] = end

    with pytest.raises(ValidationError):
        EvalCase.model_validate(data)


def test_rejects_ci_evidence_without_check_name() -> None:
    ci_item = {
        "type": "ci",
        "path": None,
        "start_line": None,
        "end_line": None,
        "sha": "a" * 40,
        "check_name": " ",
        "note": "CI.",
    }

    with pytest.raises(ValidationError, match="check_name"):
        EvalCase.model_validate(mutate(pending_case(), ("claims", 0, "evidence"), [ci_item]))


def test_rejects_ci_evidence_with_a_path() -> None:
    ci_item = {
        "type": "ci",
        "path": "x.py",
        "start_line": None,
        "end_line": None,
        "sha": "a" * 40,
        "check_name": "tests",
        "note": "CI.",
    }

    with pytest.raises(ValidationError, match="must not carry a path"):
        EvalCase.model_validate(mutate(pending_case(), ("claims", 0, "evidence"), [ci_item]))


@pytest.mark.parametrize("quote", ["", "   "])
def test_rejects_empty_quote(quote: str) -> None:
    with pytest.raises(ValidationError):
        EvalCase.model_validate(mutate(pending_case(), ("claims", 0, "quote"), quote))


def test_rejects_duplicate_claim_ids() -> None:
    with pytest.raises(ValidationError, match="not unique"):
        EvalCase.model_validate(mutate(pending_case(), ("claims", 1, "id"), "c1"))


def test_rejects_claim_ids_out_of_order() -> None:
    data = pending_case(claims=[claim_dict("c2"), claim_dict("c1")])

    with pytest.raises(ValidationError, match="in order"):
        EvalCase.model_validate(data)


def test_rejects_a_single_claim() -> None:
    with pytest.raises(ValidationError):
        EvalCase.model_validate(pending_case(claims=[claim_dict("c1")]))


@pytest.mark.parametrize("sha", ["a" * 39, "A" * 40, "g" * 40])
def test_rejects_malformed_evidence_sha(sha: str) -> None:
    with pytest.raises(ValidationError):
        EvalCase.model_validate(mutate(pending_case(), ("claims", 0, "evidence", 0, "sha"), sha))


def test_rejects_owner_review_before_verification() -> None:
    with pytest.raises(ValidationError, match="after verification"):
        EvalCase.model_validate(mutate(pending_case(), ("owner_reviewed",), True))


def test_rejects_url_that_does_not_match_repo() -> None:
    with pytest.raises(ValidationError, match="url"):
        EvalCase.model_validate(
            mutate(pending_case(), ("url",), "https://github.com/other/demo/pull/7")
        )


def test_rejects_case_id_prefix_that_does_not_match_language() -> None:
    with pytest.raises(ValidationError, match="prefix"):
        EvalCase.model_validate(mutate(pending_case(), ("language",), "go"))


def test_rejects_case_id_suffix_that_does_not_match_number() -> None:
    data = pending_case()
    data["case_id"] = "py-demo-8"

    with pytest.raises(ValidationError, match="suffix"):
        EvalCase.model_validate(data)


def test_rejects_equal_base_and_head() -> None:
    with pytest.raises(ValidationError, match="must differ"):
        EvalCase.model_validate(mutate(pending_case(), ("base_sha",), "a" * 40))


def test_verified_case_without_disputes_parses() -> None:
    case = EvalCase.model_validate(verified_case([]))

    assert case.verification is not None
    assert case.verification.disputes == []


def test_disputed_case_parses_and_allows_owner_review() -> None:
    data = verified_case([verdict_dispute(), missed_claim_dispute()])
    data["owner_reviewed"] = True

    assert EvalCase.model_validate(data).verification_status == "disputed"


def test_rejects_verified_status_without_a_record() -> None:
    with pytest.raises(ValidationError, match="needs a verification record"):
        EvalCase.model_validate(mutate(pending_case(), ("verification_status",), "verified"))


def test_rejects_pending_status_with_a_record() -> None:
    data = verified_case([])
    data["verification_status"] = "pending"

    with pytest.raises(ValidationError, match="must not carry"):
        EvalCase.model_validate(data)


@pytest.mark.parametrize(
    ("status", "disputes"),
    [("verified", [verdict_dispute()]), ("disputed", [])],
)
def test_rejects_status_that_disagrees_with_disputes(
    status: str, disputes: list[dict[str, Any]]
) -> None:
    data = verified_case(disputes)
    data["verification_status"] = status

    with pytest.raises(ValidationError, match="exactly when"):
        EvalCase.model_validate(data)


@pytest.mark.parametrize(
    ("dispute", "message"),
    [
        (verdict_dispute(claim_id="c9"), "unknown claim"),
        (verdict_dispute(labeler_value="contradicted"), "must match the label"),
        (verdict_dispute(verifier_value="supported"), "differing values"),
        (verdict_dispute(claim_id=None), "needs claim_id"),
        (missed_claim_dispute(quote=" "), "needs the quote"),
        (missed_claim_dispute(claim_id="c1"), "no claim_id"),
    ],
)
def test_rejects_malformed_disputes(dispute: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        EvalCase.model_validate(verified_case([dispute]))


def test_any_license_passes_the_schema() -> None:
    """Private repositories aren't permissively licensed, so the schema itself takes any license."""
    case = EvalCase.model_validate(pending_case(license_id="Proprietary"))

    assert case.license == "Proprietary"


@pytest.mark.parametrize("license_id", ["MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC"])
def test_public_policy_accepts_permissive_licenses(license_id: str) -> None:
    check_public_policy(EvalCase.model_validate(pending_case(license_id=license_id)))


def test_public_policy_refuses_a_non_permissive_license() -> None:
    case = EvalCase.model_validate(pending_case(license_id="GPL-3.0-only"))

    with pytest.raises(PublicPolicyError, match="permissive"):
        check_public_policy(case)


def test_cases_are_frozen() -> None:
    case = EvalCase.model_validate(pending_case())

    with pytest.raises(ValidationError):
        case.title = "changed"  # type: ignore[misc]


def test_split_file_parses_the_public_shape() -> None:
    split = SplitFile.model_validate(
        {
            "method": "sha256 order within each language",
            "ratio_tuning": 0.6,
            "created_at": "2026-01-01",
            "assignments": {"py-demo-7": "tuning", "go-demo-1": "heldout"},
        }
    )

    assert split.assignments == {"py-demo-7": "tuning", "go-demo-1": "heldout"}


def test_split_file_needs_only_assignments() -> None:
    assert SplitFile.model_validate({"assignments": {}}).assignments == {}


@pytest.mark.parametrize(
    "data",
    [
        {"assignments": {"py-demo-7": "test"}},
        {"assignments": {"not a case id": "tuning"}},
        {"assignments": {}, "extra": 1},
        {},
    ],
)
def test_split_file_rejects_bad_shapes(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SplitFile.model_validate(data)
