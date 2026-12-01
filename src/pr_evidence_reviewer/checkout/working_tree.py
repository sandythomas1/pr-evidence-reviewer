"""Deep review's private working copy of the head commit (FR2, ADR 0006).

A read-only agent needs real files to explore, so the head commit's text files are written from the
verified store into `<cache>/worktrees/deep-<random>/`. Every name comes from the repository, so it is
untrusted. On top of `normalize_repo_path` (no `..`, absolute paths, backslashes, colons, controls or
`.git`), `skip_reason` refuses what this OS can't hold safely or what the agent mustn't see:

- *win32:* reserved device names in any segment (`CON`, `nul .txt`, `COM¹`, `CONIN$`, ...), `<>"|?*`,
  a segment ending in a dot or space, and paths too long for the classic Windows limits. Nothing a
  bare-name lookup could run is written (the default PATHEXT, which the agent's environment pins, plus
  any other PATHEXT it's given), since Windows looks in the working folder first; nor are shell files
  that can reach a UNC path and leak the NTLM hash (`.url .lnk .scf .library-ms .searchConnector-ms`,
  the theme files `.theme .themepack .deskthemepack`, and `desktop.ini`) (threat T4).
- *darwin and win32:* names that differ only by case or Unicode normalisation would land on the same
  file. The first spelling in manifest order (sorted) wins.
- *POSIX:* paths over the OS limit (4095 bytes on Linux, 1023 elsewhere).
- *Everywhere:* agent configuration (`.claude/`, `CLAUDE.md`, `CLAUDE.local.md`, `.mcp.json`,
  `AGENTS.md`). Settings can hold hooks that run code, and CLAUDE.md and AGENTS.md are read as
  instructions.

A skipped file is listed in the review, never fatal. Only lossy skips (`INCOMPLETE_SKIPS`) mark the
evidence incomplete; policy skips (agent configs, programs) don't.

`working_tree` writes the copy in a worker thread and removes it on every exit: normal, error or
cancellation (it waits for the writer thread first, so removal never races it). Only text files are
written, each owner-only from birth with no exec bit, in folders that are owner-only from birth too
(0700, or on Windows the files' protected one-ACE descriptor, never the cache folder's ACL); no link is ever made or followed. A name the file
system already holds (an 8.3 alias, a case-insensitive mount, NTFS case folding) is a `collision`, and
a taken folder skips its whole subtree, never reused (T11). The copy is capped at `max_bytes`
(`size_cap`) and refused when the disk is nearly full (T7). Logs carry counts and error classes only,
never a name, a path or the root (T8). `sweep_stale_trees` removes what a hard-killed runner left.
"""

import asyncio
import contextlib
import logging
import os
import re
import secrets
import shutil
import stat
import sys
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pr_evidence_reviewer.checkout.archive import ManifestFile
from pr_evidence_reviewer.checkout.reader import CheckoutReader
from pr_evidence_reviewer.fs.owner_only import (
    create_new_owner_only,
    ensure_owner_only_dir,
    is_link,
    make_owner_only_dir,
)

logger = logging.getLogger(__name__)

WorkingCopySkip = Literal[
    "unsafe_name",
    "too_long",
    "case_collision",
    "collision",
    "program_file",
    "agent_config",
    "size_cap",
]
# Skips that may hide evidence the agent needed. Agent configs and programs are left out on purpose.
INCOMPLETE_SKIPS: frozenset[str] = frozenset(
    {"unsafe_name", "too_long", "case_collision", "collision", "size_cap"}
)
WORKING_TREE_FAILED = (
    "Deep review couldn't make a private working copy of the repository on this computer. "
    "Run a standard review instead."
)
_TREE_NAME = re.compile(r"deep-[0-9a-f]{16}")
# Room left on the disk after the copy, so a deep review never fills the drive (T7).
DISK_RESERVE_BYTES = 256 * 1024 * 1024
MIN_STALE_SECONDS = 3600.0
# At startup no deep review is running yet, so any working copy is a hard kill's leftover.
STARTUP_STALE_SECONDS = 0.0
REMOVE_ATTEMPTS = 5
REMOVE_RETRY_SECONDS = 0.1

# MAX_PATH is 260 UTF-16 units with the terminating NUL. CreateDirectoryW keeps 12 more for an 8.3
# name, so a folder stops at 247. Both hold whether or not long paths are enabled on the machine.
WIN32_MAX_PATH_UNITS = 259
WIN32_MAX_DIR_UNITS = 247
LINUX_MAX_PATH_BYTES = 4095
OTHER_POSIX_MAX_PATH_BYTES = 1023

_WIN32_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CLOCK$"}
    | {f"{port}{n}" for port in ("COM", "LPT") for n in [*"0123456789", "¹", "²", "³"]}
)
_WIN32_RESERVED_CHARS = frozenset('<>"|?*')
# The default PATHEXT, then shell files that can point Explorer or the shell at a UNC path.
WIN32_DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD;.VBS;.VBE;.JS;.JSE;.WSF;.WSH;.MSC"
_WIN32_NTLM_LEAK_EXTENSIONS = frozenset(
    {".url", ".lnk", ".scf", ".library-ms", ".searchconnector-ms"}
    | {".theme", ".themepack", ".deskthemepack"}
)
_WIN32_NTLM_LEAK_FILES = frozenset({"desktop.ini"})
_MAX_EXTENSION_CHARS = 16
_AGENT_CONFIG_DIRS = frozenset({".claude"})
_AGENT_CONFIG_FILES = frozenset({"claude.md", "claude.local.md", ".mcp.json", "agents.md"})
_CASE_INSENSITIVE_PLATFORMS = frozenset({"win32", "darwin"})


def program_extensions(pathext: str | None) -> frozenset[str]:
    """Lower-case extensions never written on Windows: the default PATHEXT, the child's PATHEXT
    (`pathext`, which it inherits from ours), and the NTLM-leaking shell file types."""
    named = f"{WIN32_DEFAULT_PATHEXT};{pathext or ''}".split(";")
    found = {
        item.strip().lower()
        for item in named
        if item.strip().startswith(".") and len(item.strip()) <= _MAX_EXTENSION_CHARS
    }
    return frozenset(found) | _WIN32_NTLM_LEAK_EXTENSIONS


DEFAULT_PROGRAM_EXTENSIONS = program_extensions(None)


def skip_reason(
    path: str,
    platform: str,
    seen: dict[str, str],
    *,
    root: str,
    programs: frozenset[str] = DEFAULT_PROGRAM_EXTENSIONS,
) -> WorkingCopySkip | None:
    """Why `path` can't go into a working copy at `root` on `platform`, or None to write it.

    `path` has already passed `normalize_repo_path`. `seen` maps each case-folded name taken so far to
    its spelling; an accepted path records itself and its folders there. `programs` is the Windows
    extension set from `program_extensions`. No I/O.
    """
    segments = path.split("/")
    reason = _name_reason(segments, platform, programs) or _length_reason(segments, platform, root)
    if reason is None and platform in _CASE_INSENSITIVE_PLATFORMS:
        reason = _claim_spelling(segments, seen)
    return reason


def _name_reason(
    segments: list[str], platform: str, programs: frozenset[str]
) -> WorkingCopySkip | None:
    if platform == "win32" and any(_unsafe_on_windows(segment) for segment in segments):
        return "unsafe_name"
    if _is_agent_config(segments):
        return "agent_config"
    if platform == "win32" and _runs_or_leaks_on_windows(segments[-1], programs):
        return "program_file"
    return None


def _runs_or_leaks_on_windows(name: str, programs: frozenset[str]) -> bool:
    lowered = name.lower()
    extension = lowered[lowered.rfind(".") :] if "." in lowered else ""
    return extension in programs or lowered in _WIN32_NTLM_LEAK_FILES


def _unsafe_on_windows(segment: str) -> bool:
    if segment.endswith((".", " ")) or not _WIN32_RESERVED_CHARS.isdisjoint(segment):
        return True
    stem = segment.split(".", 1)[0].rstrip(" ")
    return stem.upper() in _WIN32_DEVICE_NAMES


def _is_agent_config(segments: list[str]) -> bool:
    folded = [segment.casefold() for segment in segments]
    return (
        not _AGENT_CONFIG_DIRS.isdisjoint(folded[:-1])
        or folded[-1] in _AGENT_CONFIG_FILES
        or folded[-1] in _AGENT_CONFIG_DIRS
    )


def _length_reason(segments: list[str], platform: str, root: str) -> WorkingCopySkip | None:
    if platform == "win32":
        folders = [_utf16_units(root, segments[: depth + 1]) for depth in range(len(segments) - 1)]
        too_long = _utf16_units(root, segments) > WIN32_MAX_PATH_UNITS or any(
            units > WIN32_MAX_DIR_UNITS for units in folders
        )
    else:
        limit = LINUX_MAX_PATH_BYTES if platform == "linux" else OTHER_POSIX_MAX_PATH_BYTES
        too_long = len("/".join([root, *segments]).encode("utf-8")) > limit
    return "too_long" if too_long else None


def _utf16_units(root: str, segments: list[str]) -> int:
    return len("\\".join([root, *segments]).encode("utf-16-le")) // 2


def _claim_spelling(segments: list[str], seen: dict[str, str]) -> WorkingCopySkip | None:
    """Case-insensitive file systems: every folder and the file must keep their first spelling."""
    prefixes = ["/".join(segments[: depth + 1]) for depth in range(len(segments))]
    keys = [unicodedata.normalize("NFC", prefix).casefold() for prefix in prefixes]
    if any(seen.get(key, prefix) != prefix for key, prefix in zip(keys, prefixes, strict=True)):
        return "case_collision"
    for key, prefix in zip(keys, prefixes, strict=True):
        seen.setdefault(key, prefix)
    return None


class WorkingTreeError(Exception):
    """The working copy couldn't be made. The message is fixed: it never carries a name or a path."""

    def __init__(self) -> None:
        super().__init__(WORKING_TREE_FAILED)


@dataclass(frozen=True)
class WorkingCopyReport:
    """What went into the working copy. Paths are repository paths, never absolute ones."""

    files_written: int
    bytes_written: int
    not_text: int
    skipped: tuple[tuple[str, WorkingCopySkip], ...]

    def skip_counts(self) -> dict[str, int]:
        return dict(sorted(Counter(reason for _path, reason in self.skipped).items()))

    @property
    def incomplete(self) -> bool:
        return any(reason in INCOMPLETE_SKIPS for _path, reason in self.skipped)


@dataclass(frozen=True)
class WorkingTree:
    root: Path
    report: WorkingCopyReport


@contextlib.asynccontextmanager
async def working_tree(
    reader: CheckoutReader, base_dir: Path, *, max_bytes: int, pathext: str | None = None
) -> AsyncIterator[WorkingTree]:
    """A private working copy of `reader`'s text files under `base_dir`, removed on every exit.

    `pathext` is the PATHEXT the agent gets, when it isn't `WIN32_DEFAULT_PATHEXT`: its extensions
    are never written on Windows either.

    Raises `WorkingTreeError` when the copy can't be made, and `CheckoutReadError` when the store
    changed while it was being read.
    """
    root = await asyncio.to_thread(_make_root, base_dir)
    stop = threading.Event()
    writer = asyncio.ensure_future(
        asyncio.to_thread(
            _write_tree, reader, root, max_bytes=max_bytes, pathext=pathext, stop=stop
        )
    )
    try:
        await asyncio.wait({writer})  # A cancellation here stops the writer at the next file.
        report = writer.result()
        logger.info(
            "Deep review working copy ready",
            extra={
                "files_written": report.files_written,
                "bytes": report.bytes_written,
                "skipped": report.skip_counts(),
            },
        )
        yield WorkingTree(root, report)
    finally:
        stop.set()
        await _settle(writer)
        if not writer.cancelled():
            writer.exception()  # Mark it retrieved; a failure was already raised above.
        await _settle(asyncio.ensure_future(asyncio.to_thread(remove_tree, root)))


async def _settle(task: "asyncio.Future[Any]") -> None:
    """Wait until `task` is done, even through a cancellation, which is re-raised afterwards."""
    interrupted = False
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            interrupted = True
    if interrupted:
        raise asyncio.CancelledError


def _make_root(base_dir: Path) -> Path:
    error_class: str | None = None
    try:
        ensure_owner_only_dir(base_dir)
        root = base_dir / f"deep-{secrets.token_hex(8)}"
        make_owner_only_dir(root)
    except OSError as error:
        error_class = type(error).__name__
    if error_class is not None:
        # Raised outside the except block: the OS error names the folder.
        logger.warning("Deep review working copy failed", extra={"error": error_class})
        raise WorkingTreeError
    return root


def free_disk_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def _free_bytes(root: Path) -> int:
    error_class: str | None = None
    try:
        return free_disk_bytes(root)
    except OSError as error:
        error_class = type(error).__name__
    # Raised outside the except block: the OS error names the folder (T8).
    logger.warning("Deep review working copy failed", extra={"error": error_class})
    raise WorkingTreeError


def _write_tree(
    reader: CheckoutReader,
    root: Path,
    *,
    max_bytes: int,
    pathext: str | None,
    stop: threading.Event,
) -> WorkingCopyReport:
    entries = reader.files()
    text = [entry for entry in entries if entry.kind == "text"]
    planned = min(sum(entry.size for entry in text), max_bytes)
    if _free_bytes(root) < planned + DISK_RESERVE_BYTES:
        logger.warning("Deep review working copy failed", extra={"error": "disk_full"})
        raise WorkingTreeError
    writer = _TreeWriter(reader, root, max_bytes, pathext)
    for entry in text:
        if stop.is_set():
            break
        writer.add(entry)
    return writer.report(not_text=len(entries) - len(text))


class _TreeWriter:
    """Writes files one at a time, keeping the folders it made and the reasons it skipped."""

    def __init__(
        self, reader: CheckoutReader, root: Path, max_bytes: int, pathext: str | None
    ) -> None:
        self._reader = reader
        self._root = root
        self._room = max_bytes
        self._programs = program_extensions(pathext)
        self._seen: dict[str, str] = {}
        self._folders: set[str] = set()
        self._written = 0
        self._bytes = 0
        self._skipped: list[tuple[str, WorkingCopySkip]] = []

    def add(self, entry: ManifestFile) -> None:
        reason = skip_reason(
            entry.path, sys.platform, self._seen, root=str(self._root), programs=self._programs
        )
        if reason is None and entry.size > self._room:
            reason = "size_cap"
        if reason is None:
            reason = self._place(entry.path, self._reader.verified_bytes(entry))
        if reason is not None:
            self._skipped.append((entry.path, reason))
            return
        self._written += 1
        self._bytes += entry.size
        self._room -= entry.size

    def report(self, *, not_text: int) -> WorkingCopyReport:
        return WorkingCopyReport(
            files_written=self._written,
            bytes_written=self._bytes,
            not_text=not_text,
            skipped=tuple(self._skipped),
        )

    def _place(self, path: str, data: bytes) -> WorkingCopySkip | None:
        error_class: str | None = None
        try:
            if not self._make_folders(path):
                return "collision"
            create_new_owner_only(self._root.joinpath(*path.split("/")), data)
        except FileExistsError:
            return "collision"
        except OSError as error:
            error_class = type(error).__name__
        if error_class is not None:
            # Raised outside the except block: the OS error names the file and the root (T8).
            logger.warning("Deep review working copy failed", extra={"error": error_class})
            raise WorkingTreeError
        return None

    def _make_folders(self, path: str) -> bool:
        """Make each missing folder of `path` one segment at a time. False when a name is taken:
        the folder is never reused, so its whole subtree is skipped (T11)."""
        segments = path.split("/")[:-1]
        for depth in range(1, len(segments) + 1):
            prefix = "/".join(segments[:depth])
            if prefix in self._folders:
                continue
            try:
                make_owner_only_dir(self._root.joinpath(*segments[:depth]))
            except FileExistsError:
                return False
            self._folders.add(prefix)
        return True


def remove_tree(root: Path) -> None:
    """Delete a working copy. Retries briefly on Windows, where antivirus or the indexer can hold a
    file open. A failure is logged by error class only; the sweeps try again later."""
    error_class: str | None = None
    for attempt in range(REMOVE_ATTEMPTS):
        retry = False
        try:
            shutil.rmtree(root)
            return
        except FileNotFoundError:
            return
        except OSError as error:
            error_class = type(error).__name__
            retry = isinstance(error, PermissionError) and sys.platform == "win32"
        if not retry or attempt == REMOVE_ATTEMPTS - 1:
            break
        time.sleep(REMOVE_RETRY_SECONDS)
    logger.warning("Deep review working copy wasn't removed", extra={"error": error_class})


def stale_after(timeout_seconds: float) -> float:
    """How old a working copy must be before a sweep removes it: twice the agent's timeout and at
    least an hour, so a running review's copy is never taken."""
    return max(2 * timeout_seconds, MIN_STALE_SECONDS)


def sweep_stale_trees(base_dir: Path, *, older_than: float) -> int:
    """Remove working copies at least `older_than` seconds old (a hard-killed runner's leftovers).

    Only real folders named `deep-<16 hex>` are touched; links and junctions are never followed
    (T12), and a linked or missing base is skipped. Never raises. Returns how many were removed.
    """
    try:
        if is_link(base_dir) or not base_dir.is_dir():
            return 0
        entries = list(os.scandir(base_dir))
    except OSError:
        return 0
    now = time.time()
    stale = [entry for entry in entries if _is_stale_tree(entry, now, older_than)]
    for entry in stale:
        remove_tree(Path(entry.path))
    return len(stale)


def _is_stale_tree(entry: "os.DirEntry[str]", now: float, older_than: float) -> bool:
    if not _TREE_NAME.fullmatch(entry.name):
        return False
    try:
        if entry.is_symlink() or entry.is_junction():
            return False
        seen = entry.stat(follow_symlinks=False)
    except OSError:
        return False
    return stat.S_ISDIR(seen.st_mode) and now - seen.st_mtime >= older_than
