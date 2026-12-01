"""The read-only child environment: PATHEXT is never inherited, and Windows gets its own default."""

import pytest

from pr_evidence_reviewer.checkout import working_tree
from pr_evidence_reviewer.llm.cli_env import WIN32_DEFAULT_PATHEXT, read_only_environment

SYSTEM32 = r"C:\Windows\System32"


@pytest.mark.parametrize("name", ["PATHEXT", "PathExt", "pathext"])
def test_inherited_pathext_with_py_is_replaced_by_the_windows_default(name: str) -> None:
    environ = {"Path": SYSTEM32, name: f"{WIN32_DEFAULT_PATHEXT};.PY;.PYW"}

    env = read_only_environment(environ, (), "win32")

    assert env == {
        "Path": SYSTEM32,
        "PATHEXT": WIN32_DEFAULT_PATHEXT,
        "NoDefaultCurrentDirectoryInExePath": "1",
    }
    assert ".PY" not in env["PATHEXT"].split(";")


def test_windows_gets_the_default_pathext_even_when_none_is_inherited() -> None:
    assert read_only_environment({}, (), "win32")["PATHEXT"] == WIN32_DEFAULT_PATHEXT


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_posix_never_inherits_pathext(platform: str) -> None:
    env = read_only_environment({"PATH": "/usr/bin", "PATHEXT": ".PY"}, (), platform)

    assert env == {"PATH": "/usr/bin"}


def test_pinned_pathext_matches_what_the_working_tree_skips() -> None:
    """The working tree skips the default PATHEXT's extensions because the agent gets exactly it."""
    assert WIN32_DEFAULT_PATHEXT == working_tree.WIN32_DEFAULT_PATHEXT
