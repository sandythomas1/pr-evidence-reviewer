"""The working copy's name rules, pure, for every platform table on every OS (FR2, AC2)."""

import pytest

from pr_evidence_reviewer.checkout.working_tree import (
    INCOMPLETE_SKIPS,
    WIN32_MAX_DIR_UNITS,
    WIN32_MAX_PATH_UNITS,
    program_extensions,
    skip_reason,
)

WIN_ROOT = "C:\\cache\\worktrees\\deep-0123456789abcdef"
POSIX_ROOT = "/home/u/.cache/worktrees/deep-0123456789abcdef"
PLATFORMS = ("win32", "darwin", "linux")


def reason(path: str, platform: str, seen: dict[str, str] | None = None) -> str | None:
    root = WIN_ROOT if platform == "win32" else POSIX_ROOT
    return skip_reason(path, platform, {} if seen is None else seen, root=root)


def reasons_in_order(paths: list[str], platform: str) -> list[str | None]:
    seen: dict[str, str] = {}
    return [reason(path, platform, seen) for path in paths]


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize(
    "path", ["README.md", "src/app.py", "docs/guide/intro.md", "a/b/c/d.txt", "con-fig.yml"]
)
def test_ordinary_names_are_written_everywhere(platform: str, path: str) -> None:
    assert reason(path, platform) is None


@pytest.mark.parametrize(
    "path",
    [
        "CON",
        "con.txt",
        "src/aux.c",
        "aux/readme.md",
        "PRN.log",
        "nul .txt",
        "NUL",
        "COM1",
        "com9.h",
        "COM\u00b9",
        "lpt\u00b2.txt",
        "LPT0",
        "CONIN$",
        "conout$.txt",
        "CLOCK$",
    ],
)
def test_windows_device_names_are_unsafe_in_any_segment(path: str) -> None:
    assert reason(path, "win32") == "unsafe_name"


@pytest.mark.parametrize("path", ["a.", "b ", "dir./x.txt", "dir /x.txt"])
def test_windows_trailing_dots_and_spaces_are_unsafe(path: str) -> None:
    assert reason(path, "win32") == "unsafe_name"


@pytest.mark.parametrize("char", list('<>"|?*'))
def test_windows_reserved_characters_are_unsafe(char: str) -> None:
    assert reason(f"src/a{char}b.txt", "win32") == "unsafe_name"


@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize("path", ["CON", "src/aux.c", "a.", "b ", "a<b>.txt", "COM\u00b9"])
def test_windows_only_names_are_fine_elsewhere(platform: str, path: str) -> None:
    assert reason(path, platform) is None


@pytest.mark.parametrize("path", ["COM", "LPT", "COM10", "CONSOLE", "nullable.py", "auxiliary"])
def test_names_that_only_start_like_a_device_are_fine_on_windows(path: str) -> None:
    assert reason(path, "win32") is None


def win_name_for_total(total_units: int, unit: str = "a") -> str:
    """A top-level file name that makes `root\\name` exactly `total_units` UTF-16 units long."""
    room = total_units - len(WIN_ROOT) - 1
    width = len(unit.encode("utf-16-le")) // 2
    assert room % width == 0
    return unit * (room // width)


def test_windows_file_paths_stop_at_259_utf16_units() -> None:
    assert WIN32_MAX_PATH_UNITS == 259
    assert reason(win_name_for_total(259), "win32") is None
    assert reason(win_name_for_total(260), "win32") == "too_long"


def test_windows_counts_utf16_units_not_characters() -> None:
    # U+1F600 is one character but two UTF-16 units, and four UTF-8 bytes, so two folders of 54
    # stay under the 255-byte segment cap. root (40) + 1 + 108 + 1 + 108 = 258 units, 152 characters.
    emoji = "\U0001f600" * 54
    base = f"{emoji}/{emoji}"
    assert len(WIN_ROOT) == 40
    assert reason(base + "a", "win32") is None
    assert reason(base + "ab", "win32") == "too_long"


def test_windows_folders_stop_at_247_units_so_mkdir_never_fails() -> None:
    assert WIN32_MAX_DIR_UNITS == 247
    folder_ok = win_name_for_total(247)
    folder_long = win_name_for_total(248)

    assert reason(f"{folder_ok}/x", "win32") is None
    assert reason(f"{folder_long}/x", "win32") == "too_long"


@pytest.mark.parametrize("path", ["x.BAT", "tools/git.exe", "run.cmd", "setup.com", "a/B.Exe"])
def test_windows_program_files_are_never_written(path: str) -> None:
    assert reason(path, "win32") == "program_file"


@pytest.mark.parametrize(
    "path",
    [
        "git.VBS",
        "rg.Js",
        "tools/x.jse",
        "a.wsf",
        "b.WSH",
        "c.msc",
        "d.vbe",
        "share.library-ms",
        "find.searchConnector-ms",
        "home.URL",
        "explorer.scf",
        "link.lnk",
        "desktop.ini",
        "sub/Desktop.INI",
        "dark.theme",
        "pack.ThemePack",
        "pack.deskthemepack",
    ],
)
def test_windows_skips_everything_pathext_runs_and_files_that_leak_the_ntlm_hash(
    path: str,
) -> None:
    """T4: a bare-name lookup follows PATHEXT, and these shell files can reach a UNC path."""
    assert reason(path, "win32") == "program_file"


def test_windows_also_skips_the_extensions_in_the_childs_pathext() -> None:
    extensions = program_extensions(".COM;.EXE;.PS1;.Py;;bogus;.TOOLONGEXTENSIONNAME")

    assert {".ps1", ".py", ".exe", ".js", ".url"} <= extensions
    assert "bogus" not in extensions
    assert reason("x.ps1", "win32") is None
    assert (
        skip_reason("tools/x.PS1", "win32", {}, root=WIN_ROOT, programs=extensions)
        == "program_file"
    )


@pytest.mark.parametrize("path", ["script.json", "a.jsx", "b.urlencoded", "notes.txt", "a.exe.md"])
def test_windows_matches_only_the_final_extension(path: str) -> None:
    assert reason(path, "win32") is None


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_program_extensions_are_only_a_windows_rule(platform: str) -> None:
    assert reason("build.bat", platform) is None
    assert reason("app.js", platform) is None


@pytest.mark.parametrize("platform", ["darwin", "win32"])
@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Readme.md", "README.md"),
        ("Dir/a", "dir/b"),
        ("caf\u00e9.txt", "cafe\u0301.txt"),
        ("docs", "DOCS/a.md"),
    ],
)
def test_case_and_normalisation_collisions_keep_the_first_spelling(
    platform: str, first: str, second: str
) -> None:
    assert reasons_in_order([first, second, first], platform) == [None, "case_collision", None]


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_files_under_the_first_spelling_of_a_folder_are_still_written(platform: str) -> None:
    paths = ["Dir/a", "dir/b", "Dir/c"]

    assert reasons_in_order(paths, platform) == [None, "case_collision", None]


@pytest.mark.parametrize(
    ("first", "second"),
    [("Readme.md", "README.md"), ("Dir/a", "dir/b"), ("caf\u00e9.txt", "cafe\u0301.txt")],
)
def test_linux_keeps_names_that_differ_only_by_case_or_normalisation(
    first: str, second: str
) -> None:
    assert reasons_in_order([first, second], "linux") == [None, None]


def test_a_skipped_name_doesnt_claim_its_spelling() -> None:
    assert reasons_in_order(["DIR./a", "dir./b"], "win32") == ["unsafe_name", "unsafe_name"]
    assert reasons_in_order(["CLAUDE.md", "claude.md"], "darwin") == [
        "agent_config",
        "agent_config",
    ]


def test_linux_paths_stop_at_4095_bytes() -> None:
    root = "/" + "r" * (4095 - 255 - 1 - 1)  # root + "/" + 255-byte name = 4095 bytes

    assert skip_reason("a" * 255, "linux", {}, root=root) is None
    assert skip_reason("a" * 255, "linux", {}, root=root + "r") == "too_long"
    assert skip_reason("é" * 127, "linux", {}, root=root + "r") is None  # 254 bytes


def test_macos_paths_stop_at_1023_bytes() -> None:
    root = "/" + "r" * (1023 - 255 - 1 - 1)  # root + "/" + 255-byte name = 1023 bytes

    assert skip_reason("a" * 255, "darwin", {}, root=root) is None
    assert skip_reason("a" * 255, "darwin", {}, root=root + "r") == "too_long"


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize(
    "path",
    [
        "CLAUDE.md",
        "docs/claude.local.md",
        "pkg/CLAUDE.md",
        ".claude/settings.json",
        "sub/.Claude/commands/x.md",
        ".MCP.json",
        "nested/.mcp.json",
    ],
)
def test_agent_configs_are_never_written(platform: str, path: str) -> None:
    assert reason(path, platform) == "agent_config"


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("path", ["docs/claude.txt", "claude/README.md", "mcp.json", "CLAUDE.mdx"])
def test_names_near_agent_configs_are_written(platform: str, path: str) -> None:
    assert reason(path, platform) is None


def test_only_lossy_skips_mark_the_evidence_incomplete() -> None:
    assert (
        frozenset({"unsafe_name", "too_long", "case_collision", "collision", "size_cap"})
        == INCOMPLETE_SKIPS
    )


def test_an_unknown_platform_gets_the_strictest_posix_limits() -> None:
    root = "/" + "r" * (1023 - 255)

    assert skip_reason("a" * 255, "sunos5", {}, root=root) == "too_long"
