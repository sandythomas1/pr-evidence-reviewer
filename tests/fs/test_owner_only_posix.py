"""Exact POSIX modes. These run in the ubuntu and macOS CI jobs, not on the Windows dev box."""

import os
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from pr_evidence_reviewer.fs import owner_only
from pr_evidence_reviewer.fs.owner_only import UnsafeFileError, read_owner_only, write_owner_only

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")

NAME = "keys.json"
CAP = 1024


def mode_of(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


@pytest.fixture
def no_umask() -> Iterator[None]:
    previous = os.umask(0)
    try:
        yield
    finally:
        os.umask(previous)


@pytest.mark.usefixtures("no_umask")
def test_under_an_open_umask_the_file_is_0600_and_the_folder_0700(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    target = folder / NAME

    write_owner_only(target, b"x")

    assert mode_of(target) == 0o600
    assert mode_of(folder) == 0o700


@pytest.mark.usefixtures("no_umask")
def test_an_existing_wide_folder_is_tightened_on_write(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    folder.mkdir()
    folder.chmod(0o777)

    write_owner_only(folder / NAME, b"x")

    assert mode_of(folder) == 0o700


@pytest.mark.usefixtures("no_umask")
def test_the_temp_file_is_0600_before_it_replaces_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []
    real_replace = os.replace

    def spy(source: str | Path, destination: str | Path) -> None:
        seen.append(mode_of(Path(source)))
        real_replace(source, destination)

    monkeypatch.setattr(owner_only.os, "replace", spy)

    write_owner_only(tmp_path / NAME, b"x")

    assert seen == [0o600]


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660])
def test_a_file_readable_by_others_is_refused_as_wider(tmp_path: Path, mode: int) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"x")
    target.chmod(mode)

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(target, CAP)

    assert caught.value.reason == "wider"


def test_a_read_only_owner_file_is_accepted(tmp_path: Path) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"x")
    target.chmod(0o400)

    assert read_owner_only(target, CAP) == b"x"


@pytest.mark.parametrize("mode", [0o770, 0o702, 0o777])
def test_a_folder_others_can_write_is_refused(tmp_path: Path, mode: int) -> None:
    folder = tmp_path / "data"
    write_owner_only(folder / NAME, b"x")
    folder.chmod(mode)

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(folder / NAME, CAP)

    assert caught.value.reason == "dir_wider"


def test_an_unreadable_file_is_reported_as_unreadable(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads any file")
    target = tmp_path / NAME
    write_owner_only(target, b"x")
    target.chmod(0o000)

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(target, CAP)

    assert caught.value.reason == "unreadable"


def test_the_file_is_opened_without_following_links() -> None:
    assert owner_only.NOFOLLOW == os.O_NOFOLLOW
    assert owner_only.NOFOLLOW != 0


@pytest.mark.parametrize("mode", [0o775, 0o770, 0o777])
def test_a_folder_others_can_write_with_no_file_in_it_reads_as_none(
    tmp_path: Path, mode: int
) -> None:
    """Audit F5: a umask-002 data folder (0775) with no key file yet isn't an error."""
    folder = tmp_path / "data"
    folder.mkdir()
    folder.chmod(mode)

    assert read_owner_only(folder / NAME, CAP) is None


@pytest.mark.usefixtures("no_umask")
def test_a_new_working_copy_file_is_exactly_0600_with_no_exec_bit(tmp_path: Path) -> None:
    target = tmp_path / "run.sh"

    owner_only.create_new_owner_only(target, b"#!/bin/sh\necho hi\n")

    assert mode_of(target) == 0o600
    assert os.lstat(target).st_mode & 0o111 == 0
