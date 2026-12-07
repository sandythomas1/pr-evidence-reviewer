"""Loading a case set: every check runs before any network call, and errors never echo private text."""

import json
from pathlib import Path
from typing import Any

import pytest

from pr_evidence_reviewer.evaluation.case_sets import (
    CaseSelector,
    EvalInputError,
    load_case_set,
)
from tests.checkout.fakes import make_dir_link
from tests.evaluation.builders import case_dict, claim_dict, mutate, write_case_set

SENTINEL = "zqxsentinel"


def public_root(evals: Path) -> Path:
    return evals / "public"


def private_root(evals: Path) -> Path:
    return evals / "private"


def load(evals: Path, cases: str = "public", **selector: Any) -> Any:
    return load_case_set(CaseSelector(cases=cases, **selector), evals)


def mixed_cases() -> list[dict[str, Any]]:
    return [
        case_dict("alpha", 1, split="tuning"),
        case_dict("beta", 2, split="heldout"),
        case_dict("gamma", 3, split="tuning", language="go"),
        case_dict("delta", 4, split="tuning", owner_reviewed=False),
        case_dict("eps", 5, split="heldout", owner_reviewed=False),
    ]


# --- selection --------------------------------------------------------------------------------


def test_default_selection_is_public_tuning_owner_reviewed(tmp_path: Path) -> None:
    write_case_set(public_root(tmp_path), mixed_cases())

    case_set = load(tmp_path)

    assert case_set.visibility == "public"
    assert case_set.split == "tuning"
    assert [case.case_id for case in case_set.cases] == ["go-gamma-3", "py-alpha-1"]
    assert [case.case_id for case in case_set.held_back] == ["py-delta-4"]


def test_heldout_is_only_loaded_when_asked(tmp_path: Path) -> None:
    write_case_set(public_root(tmp_path), mixed_cases())

    case_set = load(tmp_path, split="heldout")

    assert [case.case_id for case in case_set.cases] == ["py-beta-2"]
    assert [case.case_id for case in case_set.held_back] == ["py-eps-5"]
    assert all(case.split == "heldout" for case in case_set.cases)


def test_include_unreviewed_runs_every_case_in_the_split(tmp_path: Path) -> None:
    write_case_set(public_root(tmp_path), mixed_cases())

    case_set = load(tmp_path, include_unreviewed=True)

    assert [case.case_id for case in case_set.cases] == ["go-gamma-3", "py-alpha-1", "py-delta-4"]
    assert case_set.held_back == ()


def test_limit_takes_the_first_cases_in_case_id_order(tmp_path: Path) -> None:
    write_case_set(public_root(tmp_path), mixed_cases())

    case_set = load(tmp_path, include_unreviewed=True, limit=2)

    assert [case.case_id for case in case_set.cases] == ["go-gamma-3", "py-alpha-1"]


def test_private_set_resolves_under_evals_private(tmp_path: Path) -> None:
    write_case_set(private_root(tmp_path), [case_dict("secret", 9)])

    case_set = load(tmp_path, "private")

    assert case_set.visibility == "private"
    assert [case.case_id for case in case_set.cases] == ["py-secret-9"]


def test_a_custom_dir_is_private(tmp_path: Path) -> None:
    custom = write_case_set(tmp_path / "elsewhere", [case_dict("other", 3)])

    case_set = load(tmp_path / "evals", str(custom))

    assert case_set.visibility == "private"


def test_a_custom_dir_that_is_the_public_set_is_public(tmp_path: Path) -> None:
    write_case_set(public_root(tmp_path), [case_dict()])

    assert load(tmp_path, str(public_root(tmp_path))).visibility == "public"


def test_an_empty_case_set_loads(tmp_path: Path) -> None:
    write_case_set(public_root(tmp_path), [])

    assert load(tmp_path).cases == ()


def test_private_cases_may_use_any_license(tmp_path: Path) -> None:
    write_case_set(private_root(tmp_path), [case_dict(license_id="Proprietary")])

    assert len(load(tmp_path, "private").cases) == 1


def test_files_that_are_not_json_are_ignored(tmp_path: Path) -> None:
    root = write_case_set(public_root(tmp_path), [case_dict()])
    (root / "cases" / "README.md").write_text("notes", encoding="utf-8")

    assert len(load(tmp_path).cases) == 1


# --- load errors ------------------------------------------------------------------------------


def test_missing_root_is_an_input_error(tmp_path: Path) -> None:
    with pytest.raises(EvalInputError, match="wasn't found"):
        load(tmp_path)


def test_missing_cases_folder_is_an_input_error(tmp_path: Path) -> None:
    public_root(tmp_path).mkdir()
    (public_root(tmp_path) / "split.json").write_text('{"assignments": {}}', encoding="utf-8")

    with pytest.raises(EvalInputError, match="cases folder"):
        load(tmp_path)


def test_missing_split_file_is_an_input_error(tmp_path: Path) -> None:
    root = write_case_set(public_root(tmp_path), [case_dict()])
    (root / "split.json").unlink()

    with pytest.raises(EvalInputError, match=r"split\.json"):
        load(tmp_path)


@pytest.mark.parametrize("text", ["not json", '{"assignments": {"py-demo-7": "sideways"}}'])
def test_bad_split_file_is_an_input_error(tmp_path: Path, text: str) -> None:
    root = write_case_set(public_root(tmp_path), [case_dict()])
    (root / "split.json").write_text(text, encoding="utf-8")

    with pytest.raises(EvalInputError, match=r"split\.json"):
        load(tmp_path)


def test_file_name_must_be_the_case_id(tmp_path: Path) -> None:
    write_case_set(
        public_root(tmp_path), [case_dict()], file_names={"py-demo-7": "py-other-7.json"}
    )

    with pytest.raises(EvalInputError, match=r"py-other-7.json"):
        load(tmp_path)


def test_case_missing_from_split_file_is_an_input_error(tmp_path: Path) -> None:
    write_case_set(public_root(tmp_path), [case_dict()], assignments={})

    with pytest.raises(EvalInputError, match=r"isn't listed in split.json"):
        load(tmp_path)


def test_split_entry_without_a_case_file_is_an_input_error(tmp_path: Path) -> None:
    write_case_set(
        public_root(tmp_path),
        [case_dict()],
        assignments={"py-demo-7": "tuning", "py-ghost-1": "heldout"},
    )

    with pytest.raises(EvalInputError, match="py-ghost-1"):
        load(tmp_path)


def test_case_split_that_disagrees_with_split_file_is_an_input_error(tmp_path: Path) -> None:
    write_case_set(public_root(tmp_path), [case_dict()], assignments={"py-demo-7": "heldout"})

    with pytest.raises(EvalInputError, match=r"disagrees with split.json"):
        load(tmp_path)


def test_a_mismatched_heldout_case_fails_even_for_a_tuning_run(tmp_path: Path) -> None:
    """The whole set is checked, not just the selected split, so no mix-up goes unnoticed."""
    cases = [case_dict("alpha", 1), case_dict("beta", 2, split="heldout")]
    write_case_set(
        public_root(tmp_path), cases, assignments={"py-alpha-1": "tuning", "py-beta-2": "tuning"}
    )

    with pytest.raises(EvalInputError, match="disagrees"):
        load(tmp_path)


def test_schema_error_names_the_field_and_error_type(tmp_path: Path) -> None:
    bad = mutate(case_dict(), ("claims", 0, "verdict"), "maybe")
    write_case_set(public_root(tmp_path), [bad])

    with pytest.raises(EvalInputError) as caught:
        load(tmp_path)

    message = str(caught.value)
    assert "py-demo-7.json" in message
    assert "claims.0.verdict" in message
    assert "literal_error" in message


def test_extra_field_is_an_input_error(tmp_path: Path) -> None:
    data = case_dict()
    data["surprise"] = True
    write_case_set(public_root(tmp_path), [data])

    with pytest.raises(EvalInputError, match="extra_forbidden"):
        load(tmp_path)


def test_invalid_json_case_file_is_an_input_error(tmp_path: Path) -> None:
    root = write_case_set(public_root(tmp_path), [case_dict()])
    (root / "cases" / "py-demo-7.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(EvalInputError, match="isn't valid JSON"):
        load(tmp_path)


def test_public_case_needs_a_permissive_license(tmp_path: Path) -> None:
    write_case_set(public_root(tmp_path), [case_dict(license_id="GPL-3.0-only")])

    with pytest.raises(EvalInputError, match="permissive"):
        load(tmp_path)


def test_url_must_be_a_github_pull_request_link(tmp_path: Path) -> None:
    """The schema allows a dot in the owner; GitHub owners don't, so the link is refused."""
    write_case_set(public_root(tmp_path), [case_dict(owner="ac.me")])

    with pytest.raises(EvalInputError, match="url"):
        load(tmp_path)


def test_limit_must_be_positive(tmp_path: Path) -> None:
    write_case_set(public_root(tmp_path), [case_dict()])

    with pytest.raises(EvalInputError, match="limit"):
        load(tmp_path, limit=0)


# --- private error text -----------------------------------------------------------------------


def sentinel_case(**overrides: Any) -> dict[str, Any]:
    return case_dict(
        SENTINEL,
        42,
        owner=SENTINEL,
        title=f"{SENTINEL} title",
        claims=[claim_dict("c1", quote=f"{SENTINEL} one"), claim_dict("c2")],
        **overrides,
    )


def private_error(evals: Path, cases: list[dict[str, Any]], **write: Any) -> str:
    write_case_set(private_root(evals), cases, **write)
    with pytest.raises(EvalInputError) as caught:
        load(evals, "private")
    return str(caught.value)


def test_private_schema_error_never_echoes_the_bad_value_or_the_file_name(tmp_path: Path) -> None:
    bad = mutate(sentinel_case(), ("claims", 0, "verdict"), f"{SENTINEL}-verdict")

    message = private_error(tmp_path, [case_dict("aaa", 1), bad])

    assert SENTINEL not in message.lower()
    assert "case file 2 of 2" in message
    assert "claims.0.verdict" in message


def test_private_model_rule_error_never_echoes_the_case(tmp_path: Path) -> None:
    bad = mutate(sentinel_case(), ("url",), f"https://github.com/{SENTINEL}/x/pull/42")

    message = private_error(tmp_path, [bad])

    assert SENTINEL not in message.lower()
    assert "case file 1 of 1" in message


def test_private_file_name_error_names_the_file_by_index(tmp_path: Path) -> None:
    message = private_error(
        tmp_path,
        [sentinel_case()],
        file_names={f"py-{SENTINEL}-42": f"py-{SENTINEL}-43.json"},
    )

    assert SENTINEL not in message.lower()
    assert "case file 1 of 1" in message


def test_private_split_errors_never_name_cases(tmp_path: Path) -> None:
    unlisted = private_error(tmp_path / "a", [sentinel_case()], assignments={})
    orphan = private_error(
        tmp_path / "b",
        [case_dict("aaa", 1)],
        assignments={"py-aaa-1": "tuning", f"py-{SENTINEL}-42": "tuning"},
    )
    mismatch = private_error(
        tmp_path / "c", [sentinel_case()], assignments={f"py-{SENTINEL}-42": "heldout"}
    )

    for message in (unlisted, orphan, mismatch):
        assert SENTINEL not in message.lower()


def test_private_invalid_json_never_echoes_the_content(tmp_path: Path) -> None:
    root = write_case_set(private_root(tmp_path), [sentinel_case()])
    (root / "cases" / f"py-{SENTINEL}-42.json").write_text(
        json.dumps({"title": SENTINEL})[:-3], encoding="utf-8"
    )

    with pytest.raises(EvalInputError) as caught:
        load(tmp_path, "private")

    assert SENTINEL not in str(caught.value).lower()


def test_private_custom_dir_errors_never_echo_the_path(tmp_path: Path) -> None:
    custom = tmp_path / SENTINEL

    with pytest.raises(EvalInputError) as caught:
        load(tmp_path / "evals", str(custom))

    assert SENTINEL not in str(caught.value).lower()


# --- security fix round 1 ---------------------------------------------------------------------


def write_split(evals: Path, cases: list[dict[str, Any]], split: dict[str, Any]) -> Path:
    root = write_case_set(private_root(evals), cases)
    (root / "split.json").write_text(json.dumps(split), encoding="utf-8")
    return root


def test_private_split_file_with_a_bad_key_never_echoes_it(tmp_path: Path) -> None:
    """F1: pydantic puts dict keys in `loc`; a private case id is a repository name."""
    split = {"assignments": {f"{SENTINEL} Not An Id": "tuning"}}
    write_split(tmp_path, [case_dict()], split)

    with pytest.raises(EvalInputError) as caught:
        load(tmp_path, "private")

    message = str(caught.value)
    assert SENTINEL not in message.lower()
    assert "assignments.<key>" in message


def test_private_split_file_with_a_bad_value_never_echoes_its_key(tmp_path: Path) -> None:
    split = {"assignments": {f"py-{SENTINEL}-42": "sideways"}}
    write_split(tmp_path, [case_dict()], split)

    with pytest.raises(EvalInputError) as caught:
        load(tmp_path, "private")

    message = str(caught.value)
    assert SENTINEL not in message.lower()
    assert "assignments.<key>" in message
    assert "literal_error" in message


def test_private_case_errors_keep_field_names_and_positions(tmp_path: Path) -> None:
    bad = mutate(sentinel_case(), ("claims", 0, "evidence", 0, "type"), "comment")

    message = private_error(tmp_path, [bad])

    assert "claims.0.evidence.0.type" in message


def test_public_split_errors_still_name_the_key(tmp_path: Path) -> None:
    root = write_case_set(public_root(tmp_path), [case_dict()])
    (root / "split.json").write_text(
        json.dumps({"assignments": {"py-demo-7": "sideways"}}), encoding="utf-8"
    )

    with pytest.raises(EvalInputError, match=r"assignments\.py-demo-7"):
        load(tmp_path)


def test_unreadable_private_case_file_never_echoes_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F2: an OSError carries the file name, which is the case id."""
    write_case_set(private_root(tmp_path), [sentinel_case()])
    real_read = Path.read_text

    def locked(self: Path, *args: Any, **kwargs: Any) -> str:
        if SENTINEL in self.name:
            raise PermissionError(13, "Permission denied", str(self))
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)

    with pytest.raises(EvalInputError) as caught:
        load(tmp_path, "private")

    assert SENTINEL not in str(caught.value).lower()
    assert "couldn't be read" in str(caught.value)


def test_deeply_nested_case_file_is_an_input_error(tmp_path: Path) -> None:
    root = write_case_set(private_root(tmp_path), [sentinel_case()])
    (root / "cases" / f"py-{SENTINEL}-42.json").write_text("[" * 200_000, encoding="utf-8")

    with pytest.raises(EvalInputError) as caught:
        load(tmp_path, "private")

    assert SENTINEL not in str(caught.value).lower()


def test_unlistable_cases_folder_is_an_input_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_case_set(private_root(tmp_path), [sentinel_case()])

    def broken(self: Path, pattern: str) -> Any:
        raise OSError(5, "I/O error", str(self / f"py-{SENTINEL}-42.json"))

    monkeypatch.setattr(Path, "glob", broken)

    with pytest.raises(EvalInputError) as caught:
        load(tmp_path, "private")

    assert SENTINEL not in str(caught.value).lower()


@pytest.mark.parametrize("which", ["case", "split"])
def test_files_over_1_mb_are_refused(tmp_path: Path, which: str) -> None:
    """F8: sizes are checked before reading."""
    root = write_case_set(private_root(tmp_path), [sentinel_case()])
    target = root / ("split.json" if which == "split" else f"cases/py-{SENTINEL}-42.json")
    text = target.read_text(encoding="utf-8")
    target.write_text(text + " " * (1024 * 1024), encoding="utf-8")

    with pytest.raises(EvalInputError, match="1 MB") as caught:
        load(tmp_path, "private")

    assert SENTINEL not in str(caught.value).lower()


def test_a_public_cases_folder_that_is_a_link_is_refused(tmp_path: Path) -> None:
    """F4: a link from the public set into the private one must not run as public."""
    write_case_set(private_root(tmp_path), [case_dict()])
    public = public_root(tmp_path)
    public.mkdir(parents=True)
    (public / "split.json").write_text(
        json.dumps({"assignments": {"py-demo-7": "tuning"}}), encoding="utf-8"
    )
    make_dir_link(public / "cases", private_root(tmp_path) / "cases")

    with pytest.raises(EvalInputError, match="link"):
        load(tmp_path)


def test_a_public_case_file_that_is_a_link_is_refused(tmp_path: Path) -> None:
    secret = write_case_set(private_root(tmp_path), [case_dict()]) / "cases" / "py-demo-7.json"
    public = write_case_set(public_root(tmp_path), [])
    (public / "split.json").write_text(
        json.dumps({"assignments": {"py-demo-7": "tuning"}}), encoding="utf-8"
    )
    try:
        (public / "cases" / "py-demo-7.json").symlink_to(secret)
    except OSError:
        pytest.skip("file symlinks need admin on Windows")

    with pytest.raises(EvalInputError, match="link") as refused:
        load(tmp_path)
    # F9: the link's name can be a private case id, so the refusal names it by position only.
    assert "py-demo-7" not in str(refused.value)
    assert "case file 1 of 1" in str(refused.value)


def test_a_public_split_file_that_is_a_link_is_refused(tmp_path: Path) -> None:
    write_case_set(private_root(tmp_path), [case_dict()])
    public = write_case_set(public_root(tmp_path), [])
    (public / "split.json").unlink()
    try:
        (public / "split.json").symlink_to(private_root(tmp_path) / "split.json")
    except OSError:
        pytest.skip("file symlinks need admin on Windows")

    with pytest.raises(EvalInputError, match="link"):
        load(tmp_path)
