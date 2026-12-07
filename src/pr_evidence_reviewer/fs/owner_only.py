"""Owner-only files: created private, replaced atomically, and checked on the handle they're read from.

Write (`write_owner_only`):
1. The folder is made (0700 on POSIX) and refused if it's a link or junction.
2. A temp file `.<name>.<random>.tmp` is created in the same folder, owner-only from the moment it
   exists: `O_CREAT|O_EXCL|O_NOFOLLOW` at 0600 on POSIX, and on Windows `CreateFileW(CREATE_NEW)` with
   a protected one-ACE descriptor (see `windows_acl`). No byte is ever written under wider permissions.
3. The bytes are written and fsynced, then `os.replace` moves the file over the target. A same-volume
   rename keeps the file's own permissions. On Windows a `PermissionError` (antivirus or the indexer
   holding the file) is retried a few times; on POSIX the folder is fsynced afterwards.
4. On any failure the temp file is removed and the error re-raised.

Create (`create_new_owner_only`): a throwaway file that must not exist yet (deep review's working
copy). The same owner-only create and confirmation as above, then the bytes, with no fsync and no
replace. A taken name, or a link at it, raises `FileExistsError` and is never followed.

Read (`read_owner_only`):
1. The parent folder must not be a link, and on POSIX must be the user's and not writable by others
   (checked once a file is there: a missing file in a wider folder still reads as None).
2. `lstat`: missing → None; a link, anything but a regular file, or a file with more than one name is
   refused.
3. The file is opened without following links, and the open handle must be the file `lstat` saw.
4. Permissions are checked on that same handle: POSIX `uid == euid` and no group or other bits;
   Windows owner is the user and every allow ACE is for the user (`windows_is_owner_only`).
5. At most `max_bytes + 1` bytes are read; more than `max_bytes` raises `FileTooLargeError`.

Check (`check_owner_only`): steps 1-4 of the read, and no byte read. For a file another library
opens by name itself (the review history database).

A refusal raises `UnsafeFileError` with a fixed `reason` and nothing else: no path, no contents.
"""

import contextlib
import errno
import os
import secrets
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal, get_args

from pr_evidence_reviewer.fs import windows_acl

NOFOLLOW: int = getattr(os, "O_NOFOLLOW", 0)
_BINARY: int = getattr(os, "O_BINARY", 0)
_CLOEXEC: int = getattr(os, "O_CLOEXEC", 0)

UnsafeReason = Literal["link", "not_regular", "wider", "other_owner", "dir_wider", "unreadable"]
UNSAFE_REASONS: frozenset[str] = frozenset(get_args(UnsafeReason))

_GROUP_OR_OTHER_BITS = 0o077
_GROUP_OR_OTHER_WRITE = 0o022
REPLACE_RETRIES = 5
REPLACE_RETRY_DELAY = 0.02
TEMP_SUFFIX = ".tmp"


class UnsafeFileError(OSError):
    """An owner-only file or its folder can't be trusted. `reason` is one of `UNSAFE_REASONS`."""

    def __init__(self, reason: UnsafeReason) -> None:
        if reason not in UNSAFE_REASONS:
            raise ValueError(f"Unknown unsafe-file reason: {reason!r}")
        super().__init__(f"owner-only file refused: {reason}")
        self.reason: UnsafeReason = reason


class FileTooLargeError(ValueError):
    """The file holds more bytes than the reader's cap."""


class PermissionsNotKeptError(OSError):
    """A new file didn't come out owner-only: the volume ignores permissions (FAT, exFAT, some
    network and vfat/drvfs mounts). Nothing was written to it, and it has been removed."""


def is_link(path: Path) -> bool:
    """A symlink, or on Windows a junction. Either could point somewhere else."""
    return path.is_symlink() or path.is_junction()


def posix_file_is_owner_only(mode: int, uid: int, euid: int) -> bool:
    """The file belongs to this user and grants nothing to group or others."""
    return uid == euid and mode & _GROUP_OR_OTHER_BITS == 0


def posix_dir_is_private(mode: int, uid: int, euid: int) -> bool:
    """The folder belongs to this user and nobody else can add, remove or swap files in it. A
    readable folder exposes nothing that's 0600, so read and search bits are allowed."""
    return uid == euid and mode & _GROUP_OR_OTHER_WRITE == 0


def ensure_owner_only_dir(directory: Path) -> None:
    """Create `directory` (and its parents) if needed. On POSIX it ends up 0700 and the user's.
    A link or junction is refused before and after, so the file can't be sent somewhere else.
    On Windows the folder keeps its inherited ACL; the file carries its own protected one."""
    if is_link(directory):
        raise UnsafeFileError("link")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if is_link(directory):
        raise UnsafeFileError("link")
    if sys.platform != "win32":
        _tighten_posix_dir(directory)


def write_owner_only(
    path: Path, data: bytes, *, sleep: Callable[[float], None] = time.sleep
) -> None:
    """Atomically replace `path` with `data` in a file only the current user can open."""
    ensure_owner_only_dir(path.parent)
    temporary = path.parent / f".{path.name}.{secrets.token_hex(8)}{TEMP_SUFFIX}"
    fd = _create_owner_only(temporary)
    try:
        try:
            # Confirm before the first byte (threat T3): a volume can silently drop the descriptor
            # or the mode, and the replace would then put readable bytes where a good file was.
            _confirm_owner_only(fd)
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        _replace(temporary, path, sleep)
    except BaseException:
        _remove_quietly(temporary)
        raise
    if sys.platform != "win32":
        _fsync_dir(path.parent)


def make_owner_only_dir(path: Path) -> None:
    """Create the folder `path` exclusively, owner-only from birth: 0700 on POSIX, and on Windows a
    protected descriptor whose one ACE, the user's, is inherited by what's made inside. Raises
    `FileExistsError` when the name is taken."""
    if sys.platform == "win32":
        windows_acl.create_owner_only_dir(path)
    else:
        os.mkdir(path, 0o700)


def create_new_owner_only(path: Path, data: bytes) -> None:
    """Create `path` exclusively, owner-only from birth, and write `data`. Raises `FileExistsError`
    when the name is taken (a link included) and `PermissionsNotKeptError` before any byte is written
    when the volume drops the permissions. A partial file is removed on any failure."""
    fd = _create_new(path)
    try:
        try:
            _confirm_owner_only(fd)
            _write_all(fd, data)
        finally:
            os.close(fd)
    except BaseException:
        _remove_quietly(path)
        raise


def _create_new(path: Path) -> int:
    """`_create_owner_only`, with a taken name always reported as `FileExistsError`. On Windows,
    CREATE_NEW over an existing folder or junction fails with access denied instead."""
    try:
        return _create_owner_only(path)
    except PermissionError:
        if not os.path.lexists(path):
            raise
    # Raised outside the except block, so the OS error isn't chained.
    raise FileExistsError(errno.EEXIST, "the name is taken")


def read_owner_only(path: Path, max_bytes: int) -> bytes | None:
    """The bytes of `path`, or None when it doesn't exist. Raises `UnsafeFileError` when the file or
    its folder could be read or changed by someone else, and `FileTooLargeError` over `max_bytes`.
    """
    fd = _open_checked(path)
    if fd is None:
        return None
    try:
        data = _read_at_most(fd, max_bytes + 1)
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        raise FileTooLargeError(f"over {max_bytes} bytes")
    return data


def check_owner_only(path: Path) -> bool:
    """Run every check `read_owner_only` runs (steps 1-4) without reading a byte. True when the file
    is there and owner-only, False when it doesn't exist; raises `UnsafeFileError` on a refusal.
    For a file another library opens itself, such as the review history database."""
    fd = _open_checked(path)
    if fd is None:
        return False
    os.close(fd)
    return True


def _open_checked(path: Path) -> int | None:
    """Steps 1-4 of the read: an fd for `path` whose folder, name and handle all checked out, or
    None when the file (or its folder) doesn't exist. The caller closes the fd."""
    parent = _check_parent(path.parent)
    if parent == "missing":
        return None
    try:
        seen = os.lstat(path)
    except FileNotFoundError:
        return None
    if parent == "wider":
        raise UnsafeFileError("dir_wider")
    if stat.S_ISLNK(seen.st_mode) or _is_junction(seen):
        raise UnsafeFileError("link")
    if not stat.S_ISREG(seen.st_mode) or seen.st_nlink != 1:
        raise UnsafeFileError("not_regular")
    fd = _open_for_reading(path)
    if fd is None:
        return None
    try:
        opened = os.fstat(fd)
        if (
            (opened.st_dev, opened.st_ino) != (seen.st_dev, seen.st_ino)
            or not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
        ):
            raise UnsafeFileError("not_regular")
        _check_owner_only(fd, opened)
    except BaseException:
        os.close(fd)
        raise
    return fd


def remove_stale_temp(directory: Path, prefix: str, older_than: float) -> int:
    """Delete regular files named `<prefix>…{TEMP_SUFFIX}` in `directory` that are at least
    `older_than` seconds old: temp files a crash left behind. Links, folders and other names are
    left alone; a linked or missing folder is skipped. Never raises. Returns how many were removed.
    """
    try:
        if is_link(directory) or not directory.is_dir():
            return 0
    except OSError:
        return 0
    now = time.time()
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        if not (entry.name.startswith(prefix) and entry.name.endswith(TEMP_SUFFIX)):
            continue
        try:
            if (
                entry.is_symlink()
                or entry.is_junction()
                or not entry.is_file(follow_symlinks=False)
            ):
                continue
            if now - entry.stat(follow_symlinks=False).st_mtime < older_than:
                continue
            os.unlink(entry.path)
        except OSError:
            continue
        removed += 1
    return removed


def _create_owner_only(path: Path) -> int:
    """A new file at `path` that's owner-only from the moment it exists. Fails if the name is taken."""
    if sys.platform == "win32":
        return windows_acl.create_owner_only(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW | _CLOEXEC, 0o600)
    try:
        # The umask can only narrow 0600, but an exact mode is easier to audit.
        os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        _remove_quietly(path)
        raise
    return fd


def _confirm_owner_only(fd: int) -> None:
    """Raise `PermissionsNotKeptError` unless the new file is exactly owner-only: on Windows the
    user's protected one-ACE descriptor, on POSIX a regular file of ours at 0600."""
    if sys.platform == "win32":
        facts = windows_acl.security_facts(fd)
        user_sid = windows_acl.current_user_sid()
        kept = facts.dacl_protected and windows_acl.windows_is_owner_only(facts, user_sid)
    else:
        seen = os.fstat(fd)
        kept = (
            stat.S_ISREG(seen.st_mode)
            and seen.st_uid == os.geteuid()
            and stat.S_IMODE(seen.st_mode) == 0o600
        )
    if not kept:
        raise PermissionsNotKeptError("the new file isn't owner-only")


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def _replace(source: Path, target: Path, sleep: Callable[[float], None]) -> None:
    """`os.replace`, retried on Windows while antivirus or the indexer briefly holds the target."""
    for attempt in range(REPLACE_RETRIES + 1):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if sys.platform != "win32" or attempt == REPLACE_RETRIES:
                raise
        sleep(REPLACE_RETRY_DELAY)


def _remove_quietly(path: Path) -> None:
    with contextlib.suppress(OSError):
        os.unlink(path)


def _is_junction(seen: os.stat_result) -> bool:
    tag: int = getattr(seen, "st_reparse_tag", 0)
    return tag != 0 and tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)


def _check_parent(directory: Path) -> Literal["missing", "private", "wider"]:
    """Whether the folder is missing, private, or one others could change (they could swap the file).
    A linked folder is refused. A wider folder is only refused once there's a file in it to read, so
    a umask-002 data folder with no key file yet reads as "no keys", not as an error."""
    if is_link(directory):
        raise UnsafeFileError("link")
    try:
        seen = os.lstat(directory)
    except FileNotFoundError:
        return "missing"
    return "private" if _dir_is_private(seen) else "wider"


def _dir_is_private(seen: os.stat_result) -> bool:
    """POSIX: the user's, and not writable by group or others. Windows folders aren't judged here."""
    if sys.platform == "win32":
        return True
    return posix_dir_is_private(seen.st_mode, seen.st_uid, os.geteuid())


def _open_for_reading(path: Path) -> int | None:
    """An fd for `path` that didn't follow a link, or None when the file has just gone away."""
    try:
        return os.open(path, os.O_RDONLY | _BINARY | NOFOLLOW | _CLOEXEC)
    except FileNotFoundError:
        return None
    except PermissionError:
        raise UnsafeFileError("unreadable") from None
    except OSError:
        # ELOOP: a link was planted after lstat.
        raise UnsafeFileError("link") from None


def _check_owner_only(fd: int, opened: os.stat_result) -> None:
    """Judge permissions on the handle the bytes are read from, so nothing can change in between."""
    if sys.platform == "win32":
        try:
            facts = windows_acl.security_facts(fd)
            user_sid = windows_acl.current_user_sid()
        except OSError:
            raise UnsafeFileError("unreadable") from None
        if facts.owner_sid != user_sid:
            raise UnsafeFileError("other_owner")
        if not windows_acl.windows_is_owner_only(facts, user_sid):
            raise UnsafeFileError("wider")
        return
    euid = os.geteuid()
    if opened.st_uid != euid:
        raise UnsafeFileError("other_owner")
    if not posix_file_is_owner_only(opened.st_mode, opened.st_uid, euid):
        raise UnsafeFileError("wider")


def _read_at_most(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    remaining = limit
    while remaining > 0:
        chunk = os.read(fd, min(remaining, 64 * 1024))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


if sys.platform != "win32":

    def _tighten_posix_dir(directory: Path) -> None:
        """chmod 0700 through an fd opened without following links, so a swap can't redirect it."""
        try:
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | NOFOLLOW | _CLOEXEC)
        except OSError:
            if is_link(directory):
                raise UnsafeFileError("link") from None
            raise
        try:
            if os.fstat(fd).st_uid != os.geteuid():
                raise UnsafeFileError("dir_wider")
            os.fchmod(fd, 0o700)
        finally:
            os.close(fd)

    def _fsync_dir(directory: Path) -> None:
        """Make the rename itself durable."""
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | _CLOEXEC)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
