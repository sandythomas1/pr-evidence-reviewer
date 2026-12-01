"""The Windows owner-only descriptor, checked against the real Win32 security API and `icacls`."""

import dataclasses
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows ACLs")

if sys.platform == "win32":
    import msvcrt

    from pr_evidence_reviewer.fs import owner_only, windows_acl
    from pr_evidence_reviewer.fs.owner_only import (
        PermissionsNotKeptError,
        UnsafeFileError,
        read_owner_only,
        write_owner_only,
    )
    from pr_evidence_reviewer.fs.windows_acl import (
        create_owner_only,
        current_user_sid,
        sddl_of,
        security_facts,
        windows_is_owner_only,
    )

EVERYONE = "*S-1-1-0"


def expected_sddl() -> str:
    sid = current_user_sid()
    return f"O:{sid}D:P(A;;FA;;;{sid})"


def icacls(*args: str) -> subprocess.CompletedProcess[str]:
    executable = shutil.which("icacls")
    if executable is None:
        pytest.skip("icacls isn't on PATH")
    return subprocess.run(  # noqa: S603 - fixed executable, test-owned arguments
        [executable, *args], capture_output=True, text=True, check=True
    )


def test_the_current_user_sid_is_a_user_sid() -> None:
    sid = current_user_sid()

    assert sid.startswith("S-1-5-")
    assert sid == current_user_sid()


def test_a_created_file_is_owner_only_before_any_byte_is_written(tmp_path: Path) -> None:
    path = tmp_path / "new.tmp"

    fd = create_owner_only(path)
    try:
        assert path.stat().st_size == 0
        assert sddl_of(path) == expected_sddl()
    finally:
        os.close(fd)


def test_the_created_handle_is_not_inherited_by_child_processes(tmp_path: Path) -> None:
    fd = create_owner_only(tmp_path / "private.tmp")
    try:
        assert os.get_handle_inheritable(msvcrt.get_osfhandle(fd)) is False
    finally:
        os.close(fd)


def test_the_created_file_reports_a_protected_dacl(tmp_path: Path) -> None:
    fd = create_owner_only(tmp_path / "private.tmp")
    try:
        assert security_facts(fd).dacl_protected
    finally:
        os.close(fd)


def test_create_refuses_an_existing_name(tmp_path: Path) -> None:
    path = tmp_path / "taken.tmp"
    path.write_bytes(b"already here")

    with pytest.raises(FileExistsError):
        create_owner_only(path)

    assert path.read_bytes() == b"already here"


def test_the_created_handle_is_writable(tmp_path: Path) -> None:
    path = tmp_path / "written.tmp"

    fd = create_owner_only(path)
    with os.fdopen(fd, "wb") as file:
        file.write(b"payload")

    assert sddl_of(path) == expected_sddl()
    fd = os.open(path, os.O_RDONLY | os.O_BINARY)
    try:
        assert os.read(fd, 100) == b"payload"
    finally:
        os.close(fd)


def test_security_facts_of_a_created_file_pass_the_owner_only_rule(tmp_path: Path) -> None:
    path = tmp_path / "facts.tmp"
    os.close(create_owner_only(path))
    fd = os.open(path, os.O_RDONLY | os.O_BINARY)
    try:
        facts = security_facts(fd)
    finally:
        os.close(fd)

    assert facts.owner_sid == current_user_sid()
    assert facts.dacl_present
    assert facts.aces == ((windows_acl.ACCESS_ALLOWED_ACE_TYPE, current_user_sid()),)
    assert windows_is_owner_only(facts, current_user_sid())


def test_security_facts_of_an_ordinary_file_show_its_inherited_aces(tmp_path: Path) -> None:
    path = tmp_path / "ordinary.txt"
    path.write_bytes(b"x")
    fd = os.open(path, os.O_RDONLY | os.O_BINARY)
    try:
        facts = security_facts(fd)
    finally:
        os.close(fd)

    assert len(facts.aces) > 1
    assert not windows_is_owner_only(facts, current_user_sid())


def test_icacls_sees_one_ace_and_nothing_inherited(tmp_path: Path) -> None:
    path = tmp_path / "checked.tmp"
    os.close(create_owner_only(path))

    output = icacls(str(path)).stdout
    entries = [line for line in output.splitlines() if ":(" in line]

    assert len(entries) == 1
    assert "(I)" not in output


# --- write_owner_only on Windows -----------------------------------------------------------------


def test_write_creates_its_temp_file_through_create_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[tuple[Path, str]] = []
    real_create = windows_acl.create_owner_only

    def spy(path: Path) -> int:
        fd = real_create(path)
        created.append((path, sddl_of(path)))
        return fd

    monkeypatch.setattr(windows_acl, "create_owner_only", spy)
    target = tmp_path / "keys.json"

    write_owner_only(target, b"{}")

    assert len(created) == 1
    temp_path, temp_sddl = created[0]
    assert temp_path.parent == tmp_path
    assert temp_path.name.startswith(".keys.json.")
    assert temp_path.name.endswith(".tmp")
    assert temp_sddl == expected_sddl()


def test_the_descriptor_is_exact_after_a_write_and_after_a_replace(tmp_path: Path) -> None:
    target = tmp_path / "keys.json"

    write_owner_only(target, b"first")
    assert sddl_of(target) == expected_sddl()

    write_owner_only(target, b"second")
    assert sddl_of(target) == expected_sddl()
    assert read_owner_only(target, 100) == b"second"


def test_a_file_granted_to_everyone_is_refused_as_wider(tmp_path: Path) -> None:
    target = tmp_path / "keys.json"
    write_owner_only(target, b"secret-ish")
    icacls(str(target), "/grant", f"{EVERYONE}:(R)")

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(target, 100)

    assert caught.value.reason == "wider"


def test_a_file_with_inheritance_turned_back_on_is_refused_as_wider(tmp_path: Path) -> None:
    target = tmp_path / "keys.json"
    write_owner_only(target, b"secret-ish")
    icacls(str(target), "/inheritance:e")

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(target, 100)

    assert caught.value.reason == "wider"


def test_an_ordinary_file_is_refused_as_wider(tmp_path: Path) -> None:
    target = tmp_path / "keys.json"
    target.write_bytes(b"made by an editor")

    with pytest.raises(UnsafeFileError) as caught:
        read_owner_only(target, 100)

    assert caught.value.reason == "wider"


def test_a_replace_blocked_by_another_handle_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "keys.json"
    write_owner_only(target, b"old")
    real_replace = os.replace
    attempts: list[int] = []

    def flaky_replace(source: str | Path, destination: str | Path) -> None:
        attempts.append(1)
        if len(attempts) < 3:
            raise PermissionError("held by the indexer")
        real_replace(source, destination)

    monkeypatch.setattr(owner_only.os, "replace", flaky_replace)
    sleeps: list[float] = []

    write_owner_only(target, b"new", sleep=sleeps.append)

    assert len(attempts) == 3
    assert sleeps == [owner_only.REPLACE_RETRY_DELAY] * 2
    assert read_owner_only(target, 100) == b"new"


def test_a_replace_that_stays_blocked_gives_up_and_leaves_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "keys.json"
    write_owner_only(target, b"old")

    def blocked(source: str | Path, destination: str | Path) -> None:
        raise PermissionError("held")

    monkeypatch.setattr(owner_only.os, "replace", blocked)
    sleeps: list[float] = []

    with pytest.raises(PermissionError):
        write_owner_only(target, b"new", sleep=sleeps.append)

    assert len(sleeps) == owner_only.REPLACE_RETRIES
    assert sorted(path.name for path in tmp_path.iterdir()) == ["keys.json"]
    assert read_owner_only(target, 100) == b"old"


def test_a_write_is_refused_when_the_new_file_inherits_its_acl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "keys.json"
    write_owner_only(target, b"old")
    real_facts = windows_acl.security_facts

    def unprotected(fd: int) -> windows_acl.SecurityFacts:
        return dataclasses.replace(real_facts(fd), dacl_protected=False)

    monkeypatch.setattr(windows_acl, "security_facts", unprotected)

    with pytest.raises(PermissionsNotKeptError):
        write_owner_only(target, b"new")

    monkeypatch.undo()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["keys.json"]
    assert read_owner_only(target, 100) == b"old"


def test_a_new_working_copy_file_carries_the_one_ace_descriptor(tmp_path: Path) -> None:
    path = tmp_path / "src.py"

    owner_only.create_new_owner_only(path, b"print('x')\n")

    assert sddl_of(path) == expected_sddl()
    assert path.read_bytes() == b"print('x')\n"
