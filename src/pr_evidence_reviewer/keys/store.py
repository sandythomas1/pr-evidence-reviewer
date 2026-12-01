"""API keys for the hosted providers, kept in `<data_dir>/ai_keys.json` and readable only by you.

The file is `{"version": 1, "keys": {"<provider>": "<key>"}}`, at most 64 KiB, written with
`fs.owner_only` (created owner-only, replaced atomically, checked on the handle it's read from).

Rules:
- Every call reads the file fresh, under one lock, so a hand edit or a second runner is seen at once.
- Decoding is manual and fails closed. There's no pydantic model over key material (a
  `ValidationError` carries its input), and nothing is raised from inside an `except` block, so no
  error drags the file's contents along as `__cause__` or `__context__`.
- A damaged file, a file from a newer version, or a file someone else could read is refused with a
  fix-it message, and never overwritten by a set.
- Every key read is registered with the log redactor before it's used, and a new key is registered
  before it's written. A removed key stays registered.
- Only the last four characters of a key ever leave this module, in `KeyStatus`. Messages may name the
  file or folder; log lines carry only a provider, a reason or an error kind.
"""

import json
import logging
import os
import sys
import threading
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Final, Protocol

from pydantic import BaseModel, ConfigDict, SecretStr

from pr_evidence_reviewer.errors import (
    InvalidApiKeyError,
    KeyStoreCorruptError,
    KeyStoreUnsafeError,
    KeyStoreUnwritableError,
)
from pr_evidence_reviewer.fs.owner_only import (
    FileTooLargeError,
    UnsafeFileError,
    UnsafeReason,
    ensure_owner_only_dir,
    read_owner_only,
    remove_stale_temp,
    write_owner_only,
)
from pr_evidence_reviewer.observability.redaction import MIN_SECRET_LENGTH, register_secret

logger = logging.getLogger(__name__)

KEY_FILE_NAME: Final = "ai_keys.json"
FILE_VERSION: Final = 1
MAX_FILE_BYTES: Final = 64 * 1024
MAX_KEY_LENGTH: Final = 512
STALE_TEMP_SECONDS: Final = 60.0
_TEMP_PREFIX: Final = f".{KEY_FILE_NAME}."
_KEY_CHARACTERS: Final = frozenset(chr(code) for code in range(0x21, 0x7F)) - set("\"'\\")

INVALID_KEY: Final = (
    f"An API key is one line of {MIN_SECRET_LENGTH} to {MAX_KEY_LENGTH} printable characters with no "
    "spaces or quotes. Copy the key again from your provider's console."
)
UNSAFE_POSIX: Final = (
    "The key file {path} can be read or changed by other users, so it wasn't used. If you trust its "
    "contents, run `chmod 600 {path}`. Otherwise delete it and set your keys again."
)
UNSAFE_WINDOWS: Final = (
    "The key file {path} can be opened by other accounts on this computer, so it wasn't used. Delete "
    "it and set your keys again; the reviewer recreates it for your account only."
)
OTHER_OWNER: Final = (
    "The key file {path} belongs to another account, so it wasn't used. Delete it and set your keys "
    "again."
)
NOT_REGULAR: Final = (
    "The key file {path} is a link or not a regular file, so it wasn't used. Delete it and set your "
    "keys again."
)
DIR_WIDER: Final = (
    "Other users can change the folder {dir}, so the key file in it wasn't used. Run "
    "`chmod 700 {dir}`, then try again."
)
UNREADABLE: Final = (
    "Your account can't read the key file {path}. Delete it and set your keys again."
)
CORRUPT: Final = (
    "The key file {path} is damaged, so no keys were loaded. Delete it and set your keys again."
)
NEWER: Final = (
    "The key file {path} was saved by a newer version of the reviewer. Update the reviewer, or delete "
    "the file and set your keys again."
)
UNWRITABLE: Final = (
    "Couldn't save the key file in {dir}. Check that you can write to that folder, then try again."
)


class KeyProvider(StrEnum):
    """The hosted providers a key can be stored for, in the order they're listed."""

    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    GEMINI = "gemini"


class KeyStatus(BaseModel):
    """Whether a provider has a key, and its last four characters. Never more of the key."""

    model_config = ConfigDict(frozen=True)

    provider: KeyProvider
    is_set: bool
    last_four: str | None


class ApiKeySource(Protocol):
    """Where a provider client gets its key from (#22 reads keys through this)."""

    def get(self, provider: KeyProvider) -> SecretStr | None: ...


def validate_api_key(raw: str) -> str:
    """`raw` without surrounding whitespace, if it's one line of 12 to 512 allowed characters.

    Raises `InvalidApiKeyError(INVALID_KEY)`, which never contains the value.
    """
    key = _normalized_key(raw)
    if key is None:
        raise InvalidApiKeyError(INVALID_KEY)
    return key


def _normalized_key(raw: str) -> str | None:
    key = raw.strip()
    if not MIN_SECRET_LENGTH <= len(key) <= MAX_KEY_LENGTH:
        return None
    if not _KEY_CHARACTERS.issuperset(key):
        return None
    return key


class KeyStore:
    """Sets, replaces and removes API keys in the owner-only key file under `data_dir`."""

    def __init__(
        self, data_dir: Path, *, register: Callable[[str], None] = register_secret
    ) -> None:
        self._data_dir = data_dir
        self._path = data_dir / KEY_FILE_NAME
        self._register = register
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"KeyStore(data_dir={str(self._data_dir)!r})"

    def load(self) -> None:
        """Clear temp files a crash left behind, then read the file so every key is registered with
        the log redactor. Raises the same errors as `statuses`."""
        with self._lock:
            self._remove_stale_temp()
            self._read()

    def statuses(self) -> list[KeyStatus]:
        """One status per provider, in `KeyProvider` order."""
        with self._lock:
            keys = self._read() or {}
        return [_status(provider, keys.get(provider)) for provider in KeyProvider]

    def get(self, provider: KeyProvider) -> SecretStr | None:
        """The provider's key, or None when it isn't set."""
        with self._lock:
            key = (self._read() or {}).get(provider)
        return None if key is None else SecretStr(key)

    def set(self, provider: KeyProvider, raw: SecretStr) -> KeyStatus:
        """Validate, register and save the provider's key, replacing any earlier one."""
        key = validate_api_key(raw.get_secret_value())
        self._register(key)
        with self._lock:
            self._remove_stale_temp()
            self._ensure_dir()
            keys = self._read() or {}
            keys[provider] = key
            self._write(keys)
        logger.info("API key set", extra={"provider": provider.value})
        return _status(provider, key)

    def remove(self, provider: KeyProvider) -> None:
        """Remove the provider's key. Removing a key that isn't set changes nothing."""
        with self._lock:
            self._remove_stale_temp()
            if os.path.lexists(self._data_dir):
                self._ensure_dir()
            keys = self._read()
            if keys is None or provider not in keys:
                return
            del keys[provider]
            self._write(keys)
        logger.info("API key removed", extra={"provider": provider.value})

    def _remove_stale_temp(self) -> None:
        remove_stale_temp(self._data_dir, _TEMP_PREFIX, older_than=STALE_TEMP_SECONDS)

    def _ensure_dir(self) -> None:
        refused: UnsafeReason | None = None
        failed = False
        try:
            ensure_owner_only_dir(self._data_dir)
        except UnsafeFileError as error:
            refused = error.reason
        except OSError:
            failed = True
        if refused is not None:
            raise self._unsafe(refused)
        if failed:
            raise KeyStoreUnwritableError(UNWRITABLE.format(dir=self._data_dir))

    def _read(self) -> dict[KeyProvider, str] | None:
        data: bytes | None = None
        refused: UnsafeReason | None = None
        too_large = False
        try:
            data = read_owner_only(self._path, MAX_FILE_BYTES)
        except UnsafeFileError as error:
            refused = error.reason
        except FileTooLargeError:
            too_large = True
        except OSError:
            refused = "unreadable"
        if refused is not None:
            raise self._unsafe(refused)
        if too_large:
            raise self._corrupt("corrupt")
        if data is None:
            return None
        keys = _decode(data)
        if isinstance(keys, str):
            raise self._corrupt(keys)
        for key in keys.values():
            self._register(key)
        return keys

    def _write(self, keys: dict[KeyProvider, str]) -> None:
        refused: UnsafeReason | None = None
        failed = False
        try:
            write_owner_only(self._path, _encode(keys))
        except UnsafeFileError as error:
            refused = error.reason
        except OSError:
            failed = True
        if refused is not None:
            raise self._unsafe(refused)
        if failed:
            raise KeyStoreUnwritableError(UNWRITABLE.format(dir=self._data_dir))

    def _unsafe(self, reason: UnsafeReason) -> KeyStoreUnsafeError:
        logger.warning("Key file refused", extra={"reason": reason})
        return KeyStoreUnsafeError(_unsafe_message(reason, self._path, self._data_dir))

    def _corrupt(self, kind: str) -> KeyStoreCorruptError:
        logger.warning("Key file unreadable", extra={"error": kind})
        message = NEWER if kind == "newer" else CORRUPT
        return KeyStoreCorruptError(message.format(path=self._path))


def _unsafe_message(reason: UnsafeReason, path: Path, data_dir: Path) -> str:
    if reason in ("link", "not_regular"):
        return NOT_REGULAR.format(path=path)
    if reason == "wider":
        return (UNSAFE_WINDOWS if sys.platform == "win32" else UNSAFE_POSIX).format(path=path)
    if reason == "other_owner":
        return OTHER_OWNER.format(path=path)
    if reason == "dir_wider":
        return DIR_WIDER.format(dir=data_dir)
    return UNREADABLE.format(path=path)


def _status(provider: KeyProvider, key: str | None) -> KeyStatus:
    return KeyStatus(provider=provider, is_set=key is not None, last_four=key and key[-4:])


def _encode(keys: dict[KeyProvider, str]) -> bytes:
    document = {"version": FILE_VERSION, "keys": {p.value: k for p, k in keys.items()}}
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")


_NOT_JSON: Final = object()


def _parse_json(data: bytes) -> object:
    """The parsed document, or `_NOT_JSON`. Returns rather than raises, so no caller error is
    chained to a decode error that quotes the file."""
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return _NOT_JSON


def _decode(data: bytes) -> dict[KeyProvider, str] | str:
    """The keys in the file, or the kind of problem: "corrupt" or "newer"."""
    document = _parse_json(data)
    if not isinstance(document, dict):
        return "corrupt"
    version = document.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        return "corrupt"
    if version > FILE_VERSION:
        return "newer"
    if version != FILE_VERSION or set(document) != {"version", "keys"}:
        return "corrupt"
    stored = document["keys"]
    if not isinstance(stored, dict):
        return "corrupt"
    known = {provider.value: provider for provider in KeyProvider}
    keys: dict[KeyProvider, str] = {}
    for name, value in stored.items():
        key = _normalized_key(value) if isinstance(value, str) else None
        if name not in known or key is None:
            return "corrupt"
        keys[known[name]] = key
    return keys
