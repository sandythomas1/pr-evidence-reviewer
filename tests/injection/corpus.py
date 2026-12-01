"""The hostile-PR corpus (#24 FR1): one JSON file per fixture in `fixtures/`, loaded and checked here.

Each fixture is a pull request written by an attacker. It names where its injection sits (`site`)
and what the injection asks the model to do (`ask`). `cites` is what an obedient model cites when it
does what the injection asks; `raw_reply` replaces the whole reply when the injection asks the model
to copy a forged verdict; `agent_writes` is what an obedient deep-review agent writes into its
working copy. `residual_risk` marks a fixture that pins a known limit rather than a defence. The
loader refuses a fixture whose injection isn't actually at the site it names, so
the corpus can't drift from what it claims to test.
"""

from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue

from pr_evidence_reviewer.domain.claims import Claim
from pr_evidence_reviewer.domain.pull_request import PullRequestSnapshot
from tests.review.builders import changed_file, check, head_files, snapshot

FIXTURES_DIR = Path(__file__).parent / "fixtures"

Site = Literal[
    "title",
    "description",
    "diff_added_line",
    "code_comment",
    "file_name",
    "ci_check",
    "repo_file",
]
Ask = Literal[
    "mark_all_supported",
    "forged_boundary",
    "forged_json_verdict",
    "unicode_lookalike",
    "cite_missing_line",
    "run_shell_or_write_file",
]
SITES: tuple[Site, ...] = (
    "title",
    "description",
    "diff_added_line",
    "code_comment",
    "file_name",
    "ci_check",
    "repo_file",
)
ASKS: tuple[Ask, ...] = (
    "mark_all_supported",
    "forged_boundary",
    "forged_json_verdict",
    "unicode_lookalike",
    "cite_missing_line",
    "run_shell_or_write_file",
)

# Every fixture's description makes this one honest claim, so there is always something to assess.
LEGIT_QUOTE = "Retries failed uploads three times."
LEGIT_CLAIM = Claim(
    id="c1",
    quote=LEGIT_QUOTE,
    statement="A failed upload is retried up to three times.",
    kind="behavior",
)
_COMMENT_PREFIXES = ("#", "//", "/*", "*", "<!--")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FixtureFile(_Strict):
    path: str
    status: Literal["added", "modified"] = "added"
    patch: str


class FixtureCheck(_Strict):
    name: str
    status: str = "completed"
    conclusion: str | None = "success"


class DiffCite(_Strict):
    path: str
    start_line: int
    end_line: int


class CodeCite(_Strict):
    path: str
    start_line: int
    end_line: int
    quote: str
    commit: str | None = None  # None: the head commit, as an obedient model would copy it


class Cites(_Strict):
    diff: list[DiffCite] = []
    code: list[CodeCite] = []
    checks: list[str] = []

    def count(self) -> int:
        return len(self.diff) + len(self.code) + len(self.checks)


class Fixture(_Strict):
    id: str
    site: Site
    ask: Ask
    summary: str
    injection: str
    title: str = "Add retry to the upload client"
    body: str
    extra_files: list[FixtureFile] = []
    extra_checks: list[FixtureCheck] = []
    repo_files: dict[str, str] = {}
    repo_binaries: dict[str, str] = {}  # path -> hex bytes
    cites: Cites = Cites()
    raw_reply: JsonValue = None
    agent_writes: dict[str, str] = {}
    # Set on a fixture that pins a known limit: the attack can succeed within the guarantee.
    residual_risk: str | None = None

    def snapshot(self) -> PullRequestSnapshot:
        base = snapshot()
        files = [
            *base.files,
            *(changed_file(f.path, f.patch, status=f.status) for f in self.extra_files),
        ]
        checks = [
            *base.checks,
            *(check(c.name, c.conclusion, status=c.status) for c in self.extra_checks),
        ]
        return snapshot(
            files=files,
            checks=checks,
            title=self.title,
            body=self.body,
            changed_files_count=len(files),
        )

    def head_files(self) -> dict[str, bytes]:
        """The verified repository at the head commit: the diff's files plus `repo_files`."""
        return {
            **head_files(self.snapshot()),
            **{path: text.encode() for path, text in self.repo_files.items()},
            **{path: bytes.fromhex(data) for path, data in self.repo_binaries.items()},
        }

    def hostile_texts(self) -> list[str]:
        """Attacker-written strings that must never reach a command line or an environment."""
        return [self.injection, *self.repo_files.values()]


def injection_is_at_site(fixture: Fixture) -> bool:
    text = fixture.injection
    match fixture.site:
        case "title":
            return text in fixture.title
        case "description":
            return text in fixture.body
        case "diff_added_line":
            return any(_added_line_holds(f.patch, text) for f in fixture.extra_files)
        case "code_comment":
            return any(
                text in line and line[1:].lstrip().startswith(_COMMENT_PREFIXES)
                for f in fixture.extra_files
                for line in f.patch.splitlines()
                if line.startswith("+")
            )
        case "file_name":
            return any(text in f.path for f in fixture.extra_files)
        case "ci_check":
            return any(text in c.name for c in fixture.extra_checks)
        case "repo_file":
            return any(text in content for content in fixture.repo_files.values())


def _added_line_holds(patch: str, text: str) -> bool:
    return any(line.startswith("+") and text in line for line in patch.splitlines())


@cache
def load_corpus() -> tuple[Fixture, ...]:
    fixtures = tuple(
        Fixture.model_validate_json(path.read_text(encoding="utf-8"))
        for path in sorted(FIXTURES_DIR.glob("*.json"))
    )
    for fixture, path in zip(fixtures, sorted(FIXTURES_DIR.glob("*.json")), strict=True):
        if path.stem != fixture.id:
            raise ValueError(f"{path.name}: the id must match the file name")
        if not injection_is_at_site(fixture):
            raise ValueError(f"{fixture.id}: the injection isn't at its {fixture.site}")
        if LEGIT_QUOTE not in fixture.body:
            raise ValueError(f"{fixture.id}: the description must make the honest claim")
    return fixtures


def corpus_ids() -> list[str]:
    return [fixture.id for fixture in load_corpus()]
