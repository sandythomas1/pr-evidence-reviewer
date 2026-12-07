"""check_owner_only: read_owner_only's checks, without reading the file."""

import os
import sys
from pathlib import Path

import pytest

from pr_evidence_reviewer.fs import owner_only
from pr_evidence_reviewer.fs.owner_only import (
    UnsafeFileError,
    check_owner_only,
    read_owner_only,
    write_owner_only,
)
from tests.fs.test_owner_only import make_file_symlink

NAME = "history.sqlite3"


def test_a_missing_file_or_folder_is_reported_as_absent(tmp_path: Path) -> None:
    assert check_owner_only(tmp_path / NAME) is False
    assert check_owner_only(tmp_path / "not-yet" / NAME) is False


def test_an_owner_only_file_passes_and_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"database bytes")

    def no_reads(*_: object) -> bytes:
        raise AssertionError("check_owner_only read the file")

    monkeypatch.setattr(owner_only, "_read_at_most", no_reads)
    monkeypatch.setattr(owner_only.os, "read", no_reads)

    assert check_owner_only(target) is True


def test_reading_still_works_the_same_after_the_check_was_factored_out(tmp_path: Path) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"x" * 10)

    assert read_owner_only(target, 10) == b"x" * 10
    with pytest.raises(owner_only.FileTooLargeError):
        read_owner_only(target, 9)


def test_a_link_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real.sqlite3"
    write_owner_only(real, b"")
    link = tmp_path / NAME
    make_file_symlink(link, real)

    with pytest.raises(UnsafeFileError) as refused:
        check_owner_only(link)

    assert refused.value.reason == "link"


def test_a_file_with_a_second_name_is_refused(tmp_path: Path) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"")
    os.link(target, tmp_path / "second-name")

    with pytest.raises(UnsafeFileError) as refused:
        check_owner_only(target)

    assert refused.value.reason == "not_regular"


def test_a_folder_is_refused(tmp_path: Path) -> None:
    (tmp_path / NAME).mkdir()

    with pytest.raises(UnsafeFileError) as refused:
        check_owner_only(tmp_path / NAME)

    assert refused.value.reason == "not_regular"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_a_file_others_can_read_is_refused(tmp_path: Path) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"")
    os.chmod(target, 0o644)

    with pytest.raises(UnsafeFileError) as refused:
        check_owner_only(target)

    assert refused.value.reason == "wider"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACLs")
def test_a_file_with_the_folders_inherited_acl_is_refused(tmp_path: Path) -> None:
    target = tmp_path / NAME
    target.write_bytes(b"")  # Inherits the temp folder's ACL: more than the user's one ACE.

    with pytest.raises(UnsafeFileError) as refused:
        check_owner_only(target)

    assert refused.value.reason == "wider"
