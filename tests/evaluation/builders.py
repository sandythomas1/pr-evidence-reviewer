"""Synthetic eval cases and case sets on disk. Nothing here comes from a real labeled case."""

import copy
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

HEAD_SHA = "a" * 40
BASE_SHA = "b" * 40

_PREFIX = {"python": "py", "typescript": "ts", "go": "go"}


def claim_dict(
    claim_id: str,
    *,
    quote: str | None = None,
    verdict: str = "supported",
    diff_only_verdict: str | None = None,
    kind: str = "behavior",
    sha: str = HEAD_SHA,
) -> dict[str, Any]:
    diff_only = diff_only_verdict if diff_only_verdict is not None else verdict
    needs_evidence = verdict != "insufficient_evidence" or diff_only != "insufficient_evidence"
    evidence = (
        [
            {
                "type": "diff",
                "path": "src/upload.py",
                "start_line": 2,
                "end_line": 3,
                "sha": sha,
                "check_name": None,
                "note": "The change.",
            }
        ]
        if needs_evidence
        else []
    )
    return {
        "id": claim_id,
        "quote": quote if quote is not None else f"Quote for {claim_id}.",
        "statement": f"Statement for {claim_id}.",
        "kind": kind,
        "verdict": verdict,
        "diff_only_verdict": diff_only,
        "rationale": "Synthetic rationale.",
        "evidence": evidence,
        "confidence": "high",
    }


def case_dict(
    name: str = "demo",
    number: int = 7,
    *,
    owner: str = "acme",
    language: str = "python",
    split: str = "tuning",
    owner_reviewed: bool = True,
    head_sha: str = HEAD_SHA,
    claims: list[dict[str, Any]] | None = None,
    title: str = "Fix a thing",
    license_id: str = "MIT",
) -> dict[str, Any]:
    """A valid case. Owner-reviewed cases carry a verification record, as the schema requires."""
    data: dict[str, Any] = {
        "case_id": f"{_PREFIX[language]}-{name}-{number}",
        "repo": f"{owner}/{name}",
        "number": number,
        "url": f"https://github.com/{owner}/{name}/pull/{number}",
        "license": license_id,
        "language": language,
        "title": title,
        "base_sha": BASE_SHA,
        "head_sha": head_sha,
        "merged_at": "2026-01-01T00:00:00Z",
        "split": split,
        "claims": (
            claims
            if claims is not None
            else [
                claim_dict("c1", sha=head_sha),
                claim_dict("c2", verdict="insufficient_evidence", sha=head_sha),
            ]
        ),
        "labeler": "test",
        "labeled_at": "2026-01-02",
        "verification_status": "pending",
        "owner_reviewed": False,
    }
    if owner_reviewed:
        data["verification_status"] = "verified"
        data["owner_reviewed"] = True
        data["verification"] = {
            "verifier": "test-verifier",
            "verified_at": "2026-01-03T00:00:00Z",
            "disputes": [],
            "notes": "Checked every claim.",
        }
    return data


def mutate(data: Mapping[str, Any], path: tuple[str | int, ...], value: Any) -> dict[str, Any]:
    copied: dict[str, Any] = copy.deepcopy(dict(data))
    target: Any = copied
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return copied


def write_case_set(
    root: Path,
    cases: Iterable[Mapping[str, Any]],
    *,
    assignments: Mapping[str, str] | None = None,
    file_names: Mapping[str, str] | None = None,
) -> Path:
    """`root/cases/<case_id>.json` per case and `root/split.json` (from each case's split unless
    `assignments` is given). `file_names` renames a case's file."""
    cases_dir = root / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    split: dict[str, str] = {}
    for case in cases:
        case_id = str(case["case_id"])
        name = (file_names or {}).get(case_id, f"{case_id}.json")
        (cases_dir / name).write_text(json.dumps(case), encoding="utf-8")
        split[case_id] = str(case["split"])
    split_file = {
        "method": "Synthetic test split.",
        "ratio_tuning": 0.6,
        "created_at": "2026-01-01",
        "assignments": dict(assignments) if assignments is not None else split,
    }
    (root / "split.json").write_text(json.dumps(split_file), encoding="utf-8")
    return root
