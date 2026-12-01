"""Windows owner-only files through the Win32 security API (ctypes, stdlib only).

Why not `icacls`: it can only tighten a file that already exists, and while the file is still wider,
another account could open a handle that stays valid afterwards. Here the security descriptor is part
of `CreateFileW`, so the file never exists with wider permissions, and the ACL is read back from the
same handle the bytes are read from (no check-then-use gap).

The descriptor is SDDL `O:<me>D:P(A;;FA;;;<me>)`: the owner is the current user, the DACL is protected
(nothing inherited from the folder), and its one ACE gives the user full control.

The read rule (`windows_is_owner_only`) is strict and fails closed: the owner must be the user, the DACL
must be present (a NULL DACL lets everyone in), and every allow ACE must be for the user. Deny ACEs only
narrow access, so they're fine; any other ACE type is refused. SYSTEM and Administrators are refused
too: each extra SID is one more case to audit, and deleting the file and setting the keys again always
fixes it.

`SecurityFacts` and `windows_is_owner_only` are pure and live outside the win32 guard, so the rule is
tested on every OS. Every ctypes call has explicit `argtypes`/`restype`, uses `use_last_error`, and
frees what Windows allocates (`LocalFree`) in a `finally`.
"""

import sys
from dataclasses import dataclass

ACCESS_ALLOWED_ACE_TYPE = 0
ACCESS_DENIED_ACE_TYPE = 1


@dataclass(frozen=True)
class SecurityFacts:
    """What decides who can open a file: its owner, whether it has a DACL, and each ACE's type and
    SID (`None` for ACE types whose SID isn't read)."""

    owner_sid: str | None
    dacl_present: bool
    aces: tuple[tuple[int, str | None], ...]
    # SE_DACL_PROTECTED: nothing is inherited from the folder. Asserted on the file we create, not on
    # read: only the ACEs that apply decide access.
    dacl_protected: bool = False


def windows_is_owner_only(facts: SecurityFacts, user_sid: str) -> bool:
    """True when only `user_sid` can be granted access to the file."""
    if facts.owner_sid != user_sid or not facts.dacl_present:
        return False
    for ace_type, sid in facts.aces:
        if ace_type == ACCESS_DENIED_ACE_TYPE:
            continue
        if ace_type != ACCESS_ALLOWED_ACE_TYPE or sid != user_sid:
            return False
    return True


if sys.platform == "win32":
    import ctypes
    import msvcrt
    import os
    from collections.abc import Callable
    from ctypes import wintypes
    from functools import cache
    from pathlib import Path
    from typing import Any

    _TOKEN_QUERY = 0x0008
    _TOKEN_USER = 1  # TOKEN_INFORMATION_CLASS.TokenUser
    _GENERIC_WRITE = 0x40000000
    _READ_CONTROL = 0x00020000
    _SE_DACL_PROTECTED = 0x1000
    _CREATE_NEW = 1
    _FILE_ATTRIBUTE_NORMAL = 0x80
    # Never follow a reparse point at the new name: CREATE_NEW then fails on any existing entry.
    _FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    _SDDL_REVISION_1 = 1
    _SE_FILE_OBJECT = 1
    _OWNER_SECURITY_INFORMATION = 0x1
    _DACL_SECURITY_INFORMATION = 0x4
    _ACL_SIZE_INFORMATION = 2  # ACL_INFORMATION_CLASS.AclSizeInformation
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _OWNER_AND_DACL = _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION

    class _SecurityAttributes(ctypes.Structure):
        _fields_ = (
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        )

    class _SidAndAttributes(ctypes.Structure):
        _fields_ = (("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD))

    class _TokenUser(ctypes.Structure):
        _fields_ = (("User", _SidAndAttributes),)

    class _AclSizeInformation(ctypes.Structure):
        _fields_ = (
            ("AceCount", wintypes.DWORD),
            ("AclBytesInUse", wintypes.DWORD),
            ("AclBytesFree", wintypes.DWORD),
        )

    class _AceHeader(ctypes.Structure):
        _fields_ = (
            ("AceType", wintypes.BYTE),
            ("AceFlags", wintypes.BYTE),
            ("AceSize", wintypes.WORD),
        )

    class _AccessAce(ctypes.Structure):
        """ACCESS_ALLOWED_ACE and ACCESS_DENIED_ACE share this layout; the SID starts at SidStart."""

        _fields_ = (
            ("Header", _AceHeader),
            ("Mask", wintypes.DWORD),
            ("SidStart", wintypes.DWORD),
        )

    _SID_OFFSET: int = _AccessAce.SidStart.offset

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    def _bind(
        library: ctypes.WinDLL, name: str, restype: Any, *argtypes: Any
    ) -> Callable[..., Any]:
        function = getattr(library, name)
        function.argtypes = argtypes
        function.restype = restype
        return function  # type: ignore[no-any-return]

    _PVOID = ctypes.c_void_p
    _OUT_PVOID = ctypes.POINTER(ctypes.c_void_p)

    _GetCurrentProcess = _bind(_kernel32, "GetCurrentProcess", wintypes.HANDLE)
    _CloseHandle = _bind(_kernel32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    _LocalFree = _bind(_kernel32, "LocalFree", _PVOID, _PVOID)
    _CreateFileW = _bind(
        _kernel32,
        "CreateFileW",
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_SecurityAttributes),
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    _CreateDirectoryW = _bind(
        _kernel32,
        "CreateDirectoryW",
        wintypes.BOOL,
        wintypes.LPCWSTR,
        ctypes.POINTER(_SecurityAttributes),
    )
    _OpenProcessToken = _bind(
        _advapi32,
        "OpenProcessToken",
        wintypes.BOOL,
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    )
    _GetTokenInformation = _bind(
        _advapi32,
        "GetTokenInformation",
        wintypes.BOOL,
        wintypes.HANDLE,
        ctypes.c_int,
        _PVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    _ConvertSidToStringSidW = _bind(
        _advapi32,
        "ConvertSidToStringSidW",
        wintypes.BOOL,
        _PVOID,
        ctypes.POINTER(wintypes.LPWSTR),
    )
    _ConvertStringSecurityDescriptorToSecurityDescriptorW = _bind(
        _advapi32,
        "ConvertStringSecurityDescriptorToSecurityDescriptorW",
        wintypes.BOOL,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        _OUT_PVOID,
        ctypes.POINTER(wintypes.ULONG),
    )
    _ConvertSecurityDescriptorToStringSecurityDescriptorW = _bind(
        _advapi32,
        "ConvertSecurityDescriptorToStringSecurityDescriptorW",
        wintypes.BOOL,
        _PVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(wintypes.ULONG),
    )
    _GetSecurityInfo = _bind(
        _advapi32,
        "GetSecurityInfo",
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.DWORD,
        _OUT_PVOID,
        _OUT_PVOID,
        _OUT_PVOID,
        _OUT_PVOID,
        _OUT_PVOID,
    )
    _GetNamedSecurityInfoW = _bind(
        _advapi32,
        "GetNamedSecurityInfoW",
        wintypes.DWORD,
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        _OUT_PVOID,
        _OUT_PVOID,
        _OUT_PVOID,
        _OUT_PVOID,
        _OUT_PVOID,
    )
    _GetAclInformation = _bind(
        _advapi32, "GetAclInformation", wintypes.BOOL, _PVOID, _PVOID, wintypes.DWORD, ctypes.c_int
    )
    _GetAce = _bind(_advapi32, "GetAce", wintypes.BOOL, _PVOID, wintypes.DWORD, _OUT_PVOID)
    _GetSecurityDescriptorControl = _bind(
        _advapi32,
        "GetSecurityDescriptorControl",
        wintypes.BOOL,
        _PVOID,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    )

    def _last_error() -> OSError:
        """The calling thread's last Win32 error, as the matching OSError subclass. It carries no
        path, so it's safe to log by type."""
        return ctypes.WinError(ctypes.get_last_error())

    def _free_string(text: Any) -> None:
        _LocalFree(ctypes.cast(text, ctypes.c_void_p))

    def _sid_to_string(sid: int) -> str:
        text = wintypes.LPWSTR()
        if not _ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise _last_error()
        try:
            return str(text.value)
        finally:
            _free_string(text)

    @cache
    def current_user_sid() -> str:
        """The SID of the account this process runs as, e.g. `S-1-5-21-…-1001`."""
        token = wintypes.HANDLE()
        if not _OpenProcessToken(_GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
            raise _last_error()
        try:
            needed = wintypes.DWORD()
            _GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(needed))
            if needed.value == 0:
                raise _last_error()
            buffer = ctypes.create_string_buffer(needed.value)
            if not _GetTokenInformation(token, _TOKEN_USER, buffer, needed, ctypes.byref(needed)):
                raise _last_error()
            user = ctypes.cast(buffer, ctypes.POINTER(_TokenUser)).contents
            return _sid_to_string(user.User.Sid)
        finally:
            _CloseHandle(token)

    def owner_only_sddl(sid: str) -> str:
        """Owner `sid`, a protected DACL (nothing inherited), and one full-control ACE for `sid`."""
        return f"O:{sid}D:P(A;;FA;;;{sid})"

    def owner_only_dir_sddl(sid: str) -> str:
        """`owner_only_sddl` for a folder: the one ACE is inherited by what's made inside it."""
        return f"O:{sid}D:P(A;OICI;FA;;;{sid})"

    def create_owner_only_dir(path: Path) -> None:
        """Create the folder `path`, owner-only from the moment it exists. Raises FileExistsError
        when the name is taken, a link or junction included (CreateDirectoryW never follows one)."""
        descriptor = ctypes.c_void_p()
        if not _ConvertStringSecurityDescriptorToSecurityDescriptorW(
            owner_only_dir_sddl(current_user_sid()),
            _SDDL_REVISION_1,
            ctypes.byref(descriptor),
            None,
        ):
            raise _last_error()
        try:
            attributes = _SecurityAttributes(
                ctypes.sizeof(_SecurityAttributes), descriptor.value, False
            )
            if not _CreateDirectoryW(str(path), ctypes.byref(attributes)):
                raise _last_error()
        finally:
            _LocalFree(descriptor)

    def create_owner_only(path: Path) -> int:
        """Create `path` for writing, owner-only from the moment it exists, and return a CRT fd.

        Share mode 0: nobody else can open the file while it's being written. CREATE_NEW refuses any
        existing name, a planted link included. Raises FileExistsError when the name is taken.
        """
        descriptor = ctypes.c_void_p()
        if not _ConvertStringSecurityDescriptorToSecurityDescriptorW(
            owner_only_sddl(current_user_sid()), _SDDL_REVISION_1, ctypes.byref(descriptor), None
        ):
            raise _last_error()
        try:
            # bInheritHandle FALSE: CLI providers are spawned as child processes (threat T10).
            attributes = _SecurityAttributes(
                ctypes.sizeof(_SecurityAttributes), descriptor.value, False
            )
            # READ_CONTROL so the writer can confirm the descriptor stuck before writing (T3).
            handle = _CreateFileW(
                str(path),
                _GENERIC_WRITE | _READ_CONTROL,
                0,
                ctypes.byref(attributes),
                _CREATE_NEW,
                _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
            if handle is None or handle == _INVALID_HANDLE_VALUE:
                raise _last_error()
        finally:
            _LocalFree(descriptor)
        try:
            return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
        except BaseException:
            _CloseHandle(handle)
            raise

    def _aces(acl: int) -> tuple[tuple[int, str | None], ...]:
        info = _AclSizeInformation()
        if not _GetAclInformation(
            acl, ctypes.byref(info), ctypes.sizeof(info), _ACL_SIZE_INFORMATION
        ):
            raise _last_error()
        aces: list[tuple[int, str | None]] = []
        for index in range(info.AceCount):
            ace = ctypes.c_void_p()
            if not _GetAce(acl, index, ctypes.byref(ace)) or not ace.value:
                raise _last_error()
            ace_type = int(_AceHeader.from_address(ace.value).AceType)
            sid = None
            if ace_type in (ACCESS_ALLOWED_ACE_TYPE, ACCESS_DENIED_ACE_TYPE):
                sid = _sid_to_string(ace.value + _SID_OFFSET)
            aces.append((ace_type, sid))
        return tuple(aces)

    def security_facts(fd: int) -> SecurityFacts:
        """The owner and DACL of the open file `fd`, read from that handle. The handle needs
        READ_CONTROL: GENERIC_READ includes it, and `create_owner_only` asks for it."""
        owner = ctypes.c_void_p()
        dacl = ctypes.c_void_p()
        descriptor = ctypes.c_void_p()
        status = _GetSecurityInfo(
            msvcrt.get_osfhandle(fd),
            _SE_FILE_OBJECT,
            _OWNER_AND_DACL,
            ctypes.byref(owner),
            None,
            ctypes.byref(dacl),
            None,
            ctypes.byref(descriptor),
        )
        if status != 0:
            raise ctypes.WinError(status)
        try:
            control = wintypes.WORD()
            revision = wintypes.DWORD()
            if not _GetSecurityDescriptorControl(
                descriptor, ctypes.byref(control), ctypes.byref(revision)
            ):
                raise _last_error()
            owner_sid = _sid_to_string(owner.value) if owner.value else None
            return SecurityFacts(
                owner_sid=owner_sid,
                dacl_present=bool(dacl.value),
                aces=_aces(dacl.value) if dacl.value else (),
                dacl_protected=bool(control.value & _SE_DACL_PROTECTED),
            )
        finally:
            _LocalFree(descriptor)

    def sddl_of(path: Path) -> str:
        """The owner and DACL of `path` as SDDL. For tests and the demo, not for decisions."""
        descriptor = ctypes.c_void_p()
        status = _GetNamedSecurityInfoW(
            str(path),
            _SE_FILE_OBJECT,
            _OWNER_AND_DACL,
            None,
            None,
            None,
            None,
            ctypes.byref(descriptor),
        )
        if status != 0:
            raise ctypes.WinError(status)
        try:
            text = wintypes.LPWSTR()
            if not _ConvertSecurityDescriptorToStringSecurityDescriptorW(
                descriptor, _SDDL_REVISION_1, _OWNER_AND_DACL, ctypes.byref(text), None
            ):
                raise _last_error()
            try:
                return str(text.value)
            finally:
                _free_string(text)
        finally:
            _LocalFree(descriptor)
