"""Atomic owner-only writes and checked reads, on every OS."""

import os
import secrets
import sys
import time
from pathlib import Path

import pytest

from pr_evidence_reviewer.fs import owner_only, windows_acl
from pr_evidence_reviewer.fs.owner_only import (
    FileTooLargeError,
    PermissionsNotKeptError,
    UnsafeFileError,
    create_new_owner_only,
    ensure_owner_only_dir,
    read_owner_only,
    remove_stale_temp,
    write_owner_only,
)
from tests.checkout.fakes import make_dir_link

NAME = "keys.json"
PREFIX = f".{NAME}."
CAP = 1024


def make_file_symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("creating symlinks needs Developer Mode or admin on Windows")


def temp_files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir() if path.name.endswith(".tmp"))


def test_a_missing_file_reads_as_none(tmp_path: Path) -> None:
    assert read_owner_only(tmp_path / NAME, CAP) is None


def test_a_missing_folder_reads_as_none(tmp_path: Path) -> None:
    assert read_owner_only(tmp_path / "not-yet" / NAME, CAP) is None


def test_bytes_round_trip(tmp_path: Path) -> None:
    target = tmp_path / NAME

    write_owner_only(target, b'{"version": 1}\n')

    assert read_owner_only(target, CAP) == b'{"version": 1}\n'


def test_the_folder_is_created_when_missing(tmp_path: Path) -> None:
    target = tmp_path / "data" / "nested" / NAME

    write_owner_only(target, b"x")

    assert read_owner_only(target, CAP) == b"x"


def test_a_replace_leaves_exactly_one_file_and_no_temp_file(tmp_path: Path) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"first")

    write_owner_only(target, b"second")

    assert [path.name for path in tmp_path.iterdir()] == [NAME]
    assert read_owner_only(target, CAP) == b"second"


def test_a_failed_replace_keeps_the_old_bytes_and_removes_the_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"old")

    def broken(source: str | Path, destination: str | Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(owner_only.os, "replace", broken)

    with pytest.raises(OSError, match="disk full"):
        write_owner_only(target, b"new")

    monkeypatch.undo()
    assert temp_files(tmp_path) == []
    assert read_owner_only(target, CAP) == b"old"


def test_a_failed_write_removes_the_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / NAME

    def broken(fd: int) -> None:
        raise OSError("io error")

    monkeypatch.setattr(owner_only.os, "fsync", broken)

    with pytest.raises(OSError, match="io error"):
        write_owner_only(target, b"new")

    monkeypatch.undo()
    assert list(tmp_path.iterdir()) == []


def test_a_linked_parent_is_refused_on_read_and_write(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    linked = tmp_path / "linked"
    make_dir_link(linked, elsewhere)

    with pytest.raises(UnsafeFileError) as on_write:
        write_owner_only(linked / NAME, b"x")
    with pytest.raises(UnsafeFileError) as on_read:
        read_owner_only(linked / NAME, CAP)

    assert on_write.value.reason == "link"
    assert on_read.value.reason == "link"
    assert list(elsewhere.iterdir()) == []


def test_ensure_owner_only_dir_refuses_a_link(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    linked = tmp_path / "linked"
    make_dir_link(linked, elsewhere)

    with pytest.raises(UnsafeFileError) as caught:
        ensure_owner_only_dir(linked)

    assert caught.value.reason == "link"


def test_a_file_symlink_is_refused_on_read(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    write_owner_only(real, b"real")
    make_file_symlink(tmp_path / NAME, real)

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(tmp_path / NAME, CAP)

    assert caught.value.reason == "link"


def test_a_write_replaces_a_file_symlink_and_leaves_its_target_alone(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    write_owner_only(real, b"real")
    make_file_symlink(tmp_path / NAME, real)

    write_owner_only(tmp_path / NAME, b"new")

    assert not (tmp_path / NAME).is_symlink()
    assert read_owner_only(tmp_path / NAME, CAP) == b"new"
    assert read_owner_only(real, CAP) == b"real"


def test_a_folder_at_the_path_is_not_regular(tmp_path: Path) -> None:
    (tmp_path / NAME).mkdir()

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(tmp_path / NAME, CAP)

    assert caught.value.reason == "not_regular"


def test_a_file_with_a_second_name_is_not_regular(tmp_path: Path) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"x")
    os.link(target, tmp_path / "second-name.json")

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(target, CAP)

    assert caught.value.reason == "not_regular"


def test_a_file_over_the_cap_is_refused(tmp_path: Path) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"x" * (CAP + 1))

    with pytest.raises(FileTooLargeError):
        read_owner_only(target, CAP)


def test_a_file_at_the_cap_is_read(tmp_path: Path) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"x" * CAP)

    assert read_owner_only(target, CAP) == b"x" * CAP


def test_a_file_swapped_between_lstat_and_open_is_not_regular(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"original")
    planted = tmp_path / "planted.json"
    write_owner_only(planted, b"planted")
    real_open = os.open

    def swap_then_open(path: str | Path, flags: int, mode: int = 0o777) -> int:
        if Path(path) == target:
            os.replace(planted, target)
        return real_open(path, flags, mode)

    monkeypatch.setattr(owner_only.os, "open", swap_then_open)

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(target, CAP)

    assert caught.value.reason == "not_regular"


def test_a_file_removed_between_lstat_and_open_reads_as_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"original")
    real_open = os.open

    def remove_then_open(path: str | Path, flags: int, mode: int = 0o777) -> int:
        if Path(path) == target:
            target.unlink()
        return real_open(path, flags, mode)

    monkeypatch.setattr(owner_only.os, "open", remove_then_open)

    assert read_owner_only(target, CAP) is None


def test_a_second_name_added_between_lstat_and_open_is_not_regular(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Threat T9: the link count is checked on the opened handle too, not only on lstat."""
    target = tmp_path / NAME
    write_owner_only(target, b"original")
    real_open = os.open

    def link_then_open(path: str | Path, flags: int, mode: int = 0o777) -> int:
        if Path(path) == target:
            os.link(target, tmp_path / "second-name.json")
        return real_open(path, flags, mode)

    monkeypatch.setattr(owner_only.os, "open", link_then_open)

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(target, CAP)

    assert caught.value.reason == "not_regular"


def test_unsafe_file_errors_carry_no_path(tmp_path: Path) -> None:
    (tmp_path / NAME).mkdir()

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(tmp_path / NAME, CAP)

    assert str(tmp_path) not in str(caught.value)
    assert caught.value.filename is None


# --- stale temp files ----------------------------------------------------------------------------


def age(path: Path, seconds: float) -> None:
    then = time.time() - seconds
    os.utime(path, (then, then))


def test_the_sweep_removes_old_temp_files_and_keeps_fresh_ones(tmp_path: Path) -> None:
    old = tmp_path / f"{PREFIX}{'a' * 16}.tmp"
    fresh = tmp_path / f"{PREFIX}{'b' * 16}.tmp"
    for path in (old, fresh):
        path.write_bytes(b"partial")
    age(old, 120)

    removed = remove_stale_temp(tmp_path, PREFIX, older_than=60)

    assert removed == 1
    assert temp_files(tmp_path) == [fresh.name]


def test_the_sweep_leaves_links_folders_and_other_names_alone(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_bytes(b"keep")
    make_dir_link(tmp_path / f"{PREFIX}link.tmp", elsewhere)
    (tmp_path / f"{PREFIX}folder.tmp").mkdir()
    (tmp_path / "other.json.abcd.tmp").write_bytes(b"not ours")
    (tmp_path / f"{PREFIX}abcd.json").write_bytes(b"not a temp name")

    removed = remove_stale_temp(tmp_path, PREFIX, older_than=0)

    assert removed == 0
    assert (tmp_path / f"{PREFIX}link.tmp").exists()
    assert (tmp_path / f"{PREFIX}folder.tmp").is_dir()
    assert (tmp_path / "other.json.abcd.tmp").exists()
    assert (tmp_path / f"{PREFIX}abcd.json").exists()
    assert (elsewhere / "keep.txt").read_bytes() == b"keep"


def test_the_sweep_skips_a_missing_or_linked_folder(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    stale = elsewhere / f"{PREFIX}{'a' * 16}.tmp"
    stale.write_bytes(b"partial")
    make_dir_link(tmp_path / "linked", elsewhere)

    assert remove_stale_temp(tmp_path / "missing", PREFIX, older_than=0) == 0
    assert remove_stale_temp(tmp_path / "linked", PREFIX, older_than=0) == 0
    assert stale.exists()


# --- permissions that don't stick (threat T3) ---------------------------------------------------


def make_new_files_open_to_everyone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate a volume that ignores permissions: a NULL DACL on Windows, mode 0777 on POSIX."""
    if sys.platform == "win32":
        user_sid = windows_acl.current_user_sid()
        monkeypatch.setattr(
            windows_acl,
            "security_facts",
            lambda fd: windows_acl.SecurityFacts(owner_sid=user_sid, dacl_present=False, aces=()),
        )
        return
    real_fchmod = os.fchmod

    def ignore_owner_only(fd: int, mode: int) -> None:
        real_fchmod(fd, 0o777 if mode == 0o600 else mode)

    monkeypatch.setattr(owner_only.os, "fchmod", ignore_owner_only)


def test_no_byte_is_written_when_the_new_file_is_not_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / NAME
    write_owner_only(target, b"old")
    payload = ("canary-" + secrets.token_hex(8)).encode()
    real_write = os.write
    carried_payload: list[int] = []

    def spy(fd: int, data: bytes | memoryview) -> int:
        if payload in bytes(data):
            carried_payload.append(fd)
        return real_write(fd, data)

    make_new_files_open_to_everyone(monkeypatch)
    monkeypatch.setattr(owner_only.os, "write", spy)

    with pytest.raises(PermissionsNotKeptError):
        write_owner_only(target, payload)

    monkeypatch.undo()
    assert carried_payload == []
    assert temp_files(tmp_path) == []
    assert read_owner_only(target, CAP) == b"old"


# --- security audit fixes -------------------------------------------------------------------------


def test_the_sweep_never_raises_when_the_folder_cant_be_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Audit F3: `remove_stale_temp` promises never to raise."""

    def denied(path: Path) -> bool:
        raise PermissionError("access denied")

    monkeypatch.setattr(owner_only, "is_link", denied)

    assert remove_stale_temp(tmp_path, PREFIX, older_than=0) == 0


def test_a_wider_folder_is_refused_only_once_a_file_is_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Audit F5, on every OS: the folder verdict is applied only when there's a file to read."""
    target = tmp_path / "data" / NAME
    target.parent.mkdir()
    monkeypatch.setattr(owner_only, "_dir_is_private", lambda seen: False)

    assert read_owner_only(target, CAP) is None

    monkeypatch.undo()
    write_owner_only(target, b"x")
    monkeypatch.setattr(owner_only, "_dir_is_private", lambda seen: False)

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(target, CAP)

    assert caught.value.reason == "dir_wider"


# --- create_new_owner_only (deep review's working copy) -------------------------------------------


def test_a_new_owner_only_file_round_trips(tmp_path: Path) -> None:
    target = tmp_path / "src.py"

    create_new_owner_only(target, b"line one\r\nline two\n")

    assert read_owner_only(target, CAP) == b"line one\r\nline two\n"
    assert [path.name for path in tmp_path.iterdir()] == ["src.py"]


def test_an_empty_new_file_is_created(tmp_path: Path) -> None:
    create_new_owner_only(tmp_path / "empty", b"")

    assert read_owner_only(tmp_path / "empty", CAP) == b""


def test_a_taken_name_raises_file_exists_and_keeps_the_old_bytes(tmp_path: Path) -> None:
    target = tmp_path / "taken.txt"
    write_owner_only(target, b"old")

    with pytest.raises(FileExistsError):
        create_new_owner_only(target, b"new")

    assert read_owner_only(target, CAP) == b"old"


def test_a_link_at_the_new_name_is_never_followed(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    linked = tmp_path / "linked"
    make_dir_link(linked, elsewhere)

    with pytest.raises(FileExistsError):
        create_new_owner_only(linked, b"x")

    assert list(elsewhere.iterdir()) == []


def test_a_file_link_at_the_new_name_is_never_followed(tmp_path: Path) -> None:
    target = tmp_path / "target.txt"
    target.write_bytes(b"untouched")
    make_file_symlink(tmp_path / "link.txt", target)

    with pytest.raises(FileExistsError):
        create_new_owner_only(tmp_path / "link.txt", b"x")

    assert target.read_bytes() == b"untouched"


def test_a_new_file_that_isnt_owner_only_gets_no_bytes_and_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = ("canary-" + secrets.token_hex(8)).encode()
    written: list[bytes] = []
    real_write = os.write

    def refuse(fd: int) -> None:
        raise PermissionsNotKeptError("the new file isn't owner-only")

    def spy(fd: int, data: bytes | memoryview) -> int:
        written.append(bytes(data))
        return real_write(fd, data)

    monkeypatch.setattr(owner_only, "_confirm_owner_only", refuse)
    monkeypatch.setattr(owner_only.os, "write", spy)

    with pytest.raises(PermissionsNotKeptError):
        create_new_owner_only(tmp_path / "new.txt", payload)

    monkeypatch.undo()
    assert written == []
    assert list(tmp_path.iterdir()) == []


def test_a_failed_write_removes_the_partial_new_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(fd: int, data: bytes | memoryview) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(owner_only.os, "write", broken)

    with pytest.raises(OSError, match="disk full"):
        create_new_owner_only(tmp_path / "new.txt", b"data")

    monkeypatch.undo()
    assert list(tmp_path.iterdir()) == []


def test_a_folder_at_the_new_name_is_a_taken_name(tmp_path: Path) -> None:
    (tmp_path / "taken").mkdir()

    with pytest.raises(FileExistsError):
        create_new_owner_only(tmp_path / "taken", b"x")

    assert (tmp_path / "taken").is_dir()
