"""Loading a case set: `<root>/cases/<case_id>.json` plus `<root>/split.json`.

Every case in the set is checked, whichever split was asked for, before any network call: file
names, split membership in both directions, each case's own `split` against `split.json`, the
schema, and the pull request link. Only then is the set filtered by split, gated on owner review,
and limited.

Error text is written for a private set: it names a field by its location and the error type only,
never the value, and names a private case file by its position, because the file name is the
case id and the case id holds the repository name. In a private set, any part of a location that
isn't a list index or a schema field name (a `split.json` key is a case id) reads `<key>`. An
unreadable, oversized or too deeply nested file is reported by its label only, since an OS error
carries the path. A public set must be plain files inside `evals/public`: a link (which could point
into `evals/private`) is refused.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from pr_evidence_reviewer.domain.pull_request import parse_pull_request_url
from pr_evidence_reviewer.errors import InvalidPullRequestUrlError
from pr_evidence_reviewer.evaluation.boundary import (
    PRIVATE_DIR,
    PUBLIC_DIR,
    Visibility,
    visibility_of,
)
from pr_evidence_reviewer.evaluation.cases import (
    Dispute,
    EvalCase,
    Evidence,
    LabeledClaim,
    PublicPolicyError,
    Split,
    SplitFile,
    Verification,
    check_public_policy,
)

CASES_DIR = "cases"
SPLIT_FILE = "split.json"
NAMED_SETS = {"public": PUBLIC_DIR, "private": PRIVATE_DIR}
_MAX_LISTED = 5
MAX_FILE_BYTES = 1024 * 1024
HIDDEN_KEY = "<key>"
# Location parts that are safe to print for a private set: the schema's own field names.
_FIELD_NAMES = frozenset(
    name
    for model in (EvalCase, LabeledClaim, Evidence, Dispute, Verification, SplitFile)
    for name in model.model_fields
)


class EvalInputError(Exception):
    """The case set or the options can't be used. Safe to print: never quotes private content."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class CaseSelector:
    """`cases` is `public`, `private` or a folder holding `cases/` and `split.json`."""

    cases: str = "public"
    split: Split = "tuning"
    include_unreviewed: bool = False
    limit: int | None = None


@dataclass(frozen=True)
class CaseSet:
    root: Path
    visibility: Visibility
    split: Split
    cases: tuple[EvalCase, ...]
    held_back: tuple[EvalCase, ...]


@dataclass(frozen=True)
class _CaseFile:
    path: Path
    label: str
    # By position only: used when the file name itself may be private (a link into evals/private).
    position: str


def load_case_set(selector: CaseSelector, evals_dir: Path) -> CaseSet:
    if selector.limit is not None and selector.limit < 1:
        raise EvalInputError("--limit must be a positive whole number.")
    root = _root_for(selector.cases, evals_dir)
    visibility = visibility_of(root, evals_dir)
    cases_dir, split_path = _layout(root)
    if visibility == "public":
        _require_inside(root, cases_dir, "The public case set's cases folder")
        _require_inside(root, split_path, "The public case set's split.json")
    split = _read_split(split_path, visibility)
    files = _case_files(cases_dir, visibility)
    cases = [_read_case(file, root, visibility) for file in files]
    _check_split(files, cases, split, visibility)

    in_split = sorted(
        (case for case in cases if case.split == selector.split), key=lambda c: c.case_id
    )
    if selector.include_unreviewed:
        runnable, held_back = in_split, []
    else:
        runnable = [case for case in in_split if case.owner_reviewed]
        held_back = [case for case in in_split if not case.owner_reviewed]
    if selector.limit is not None:
        runnable = runnable[: selector.limit]
    return CaseSet(
        root=root,
        visibility=visibility,
        split=selector.split,
        cases=tuple(runnable),
        held_back=tuple(held_back),
    )


def _root_for(cases: str, evals_dir: Path) -> Path:
    named = NAMED_SETS.get(cases)
    return evals_dir / named if named is not None else Path(cases)


def _layout(root: Path) -> tuple[Path, Path]:
    # The folder is never echoed: a custom folder's path can name a private repository.
    if not root.is_dir():
        raise EvalInputError("The case set wasn't found: that folder doesn't exist.")
    cases_dir = root / CASES_DIR
    if not cases_dir.is_dir():
        raise EvalInputError("The case set has no cases folder.")
    split_path = root / SPLIT_FILE
    if not split_path.is_file():
        raise EvalInputError("The case set has no split.json.")
    return cases_dir, split_path


def _require_inside(root: Path, path: Path, what: str) -> None:
    """Public sets only: refuse a link, or anything that resolves outside the public folder."""
    if not _is_plain_inside(root, path):
        raise EvalInputError(
            f"{what} is a link or lies outside evals/public, so it wasn't read. Public cases "
            "must be plain files in evals/public."
        )


def _is_plain_inside(root: Path, path: Path) -> bool:
    try:
        if path.is_symlink() or path.is_junction():
            return False
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def _read_split(path: Path, visibility: Visibility) -> SplitFile:
    try:
        return SplitFile.model_validate(_read_json(path))
    except ValueError as error:
        raise EvalInputError(
            f"The case set's split.json can't be used: {_detail(error, visibility)}"
        ) from None


def _case_files(cases_dir: Path, visibility: Visibility) -> list[_CaseFile]:
    try:
        paths = sorted(path for path in cases_dir.glob("*.json") if path.is_file())
    except OSError:
        raise EvalInputError("The case set's cases folder couldn't be read.") from None
    total = len(paths)
    return [
        _CaseFile(
            path,
            f"case file {path.name}" if visibility == "public" else f"case file {n} of {total}",
            f"case file {n} of {total}",
        )
        for n, path in enumerate(paths, start=1)
    ]


def _read_case(file: _CaseFile, root: Path, visibility: Visibility) -> EvalCase:
    if visibility == "public" and not _is_plain_inside(root, file.path):
        # Named by position: a link's name can be a private case id (F9).
        raise EvalInputError(
            f"Can't load the cases: {file.position}: the file is a link or lies outside evals/public."
        )
    try:
        case = EvalCase.model_validate(_read_json(file.path))
        parse_pull_request_url(case.url)
        if visibility == "public":
            check_public_policy(case)
    except InvalidPullRequestUrlError:
        raise _problem(file, "url (invalid_pr_url)") from None
    except PublicPolicyError as error:
        raise _problem(file, f"license ({error})") from None
    except ValueError as error:
        raise _problem(file, _detail(error, visibility)) from None
    if file.path.stem != case.case_id:
        raise _problem(file, "the file name isn't <case_id>.json")
    return case


def _check_split(
    files: Sequence[_CaseFile], cases: Sequence[EvalCase], split: SplitFile, visibility: Visibility
) -> None:
    for file, case in zip(files, cases, strict=True):
        assigned = split.assignments.get(case.case_id)
        if assigned is None:
            raise _problem(file, "the case isn't listed in split.json")
        if assigned != case.split:
            raise _problem(file, "the case's split disagrees with split.json")
    orphans = sorted(set(split.assignments) - {case.case_id for case in cases})
    if not orphans:
        return
    if visibility == "private":
        raise EvalInputError(
            f"Can't load the cases: split.json lists {len(orphans)} case(s) with no case file."
        )
    listed = ", ".join(orphans[:_MAX_LISTED])
    raise EvalInputError(
        f"Can't load the cases: split.json lists cases with no case file: {listed}."
    )


def _read_json(path: Path) -> object:
    """The parsed file. Every failure is a fixed `ValueError`: an OS error's text holds the path."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("the file is larger than 1 MB")
        return json.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise ValueError("isn't UTF-8 text") from None
    except json.JSONDecodeError:
        raise ValueError("isn't valid JSON") from None
    except (OSError, RecursionError):
        raise ValueError("the file couldn't be read") from None


def _problem(file: _CaseFile, detail: str) -> EvalInputError:
    return EvalInputError(f"Can't load the cases: {file.label}: {detail}.")


def _detail(error: ValueError, visibility: Visibility) -> str:
    """Where and what kind of error, never the value: `loc` and `type` only."""
    if not isinstance(error, ValidationError):
        return str(error)
    parts = []
    for item in error.errors(include_input=False, include_url=False, include_context=False):
        loc = ".".join(_loc_part(part, visibility) for part in item["loc"]) or "(case)"
        parts.append(f"{loc} ({item['type']})")
    return "; ".join(parts[:_MAX_LISTED])


def _loc_part(part: int | str, visibility: Visibility) -> str:
    if visibility == "public" or isinstance(part, int) or part in _FIELD_NAMES:
        return str(part)
    return HIDDEN_KEY
