"""`KeyStore`: set, replace and remove keys in an owner-only file that fails closed."""

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

import pytest
from pydantic import SecretStr

from pr_evidence_reviewer.errors import (
    KeyStoreCorruptError,
    KeyStoreUnsafeError,
    KeyStoreUnwritableError,
    ReviewerError,
)
from pr_evidence_reviewer.fs import owner_only
from pr_evidence_reviewer.fs.owner_only import (
    PermissionsNotKeptError,
    UnsafeFileError,
    read_owner_only,
    write_owner_only,
)
from pr_evidence_reviewer.keys import store as store_module
from pr_evidence_reviewer.keys.store import (
    CORRUPT,
    DIR_WIDER,
    KEY_FILE_NAME,
    MAX_FILE_BYTES,
    NEWER,
    NOT_REGULAR,
    OTHER_OWNER,
    UNREADABLE,
    UNSAFE_POSIX,
    UNSAFE_WINDOWS,
    UNWRITABLE,
    ApiKeySource,
    KeyProvider,
    KeyStatus,
    KeyStore,
)
from pr_evidence_reviewer.observability.logging import JsonFormatter
from tests.keys.builders import make_canary, make_key

ANTHROPIC, OPENAI, GEMINI = KeyProvider.ANTHROPIC, KeyProvider.OPENAI, KeyProvider.GEMINI


class Recorder:
    def __init__(self) -> None:
        self.registered: list[str] = []

    def __call__(self, value: str) -> None:
        self.registered.append(value)


def new_store(data_dir: Path) -> tuple[KeyStore, Recorder]:
    recorder = Recorder()
    return KeyStore(data_dir, register=recorder), recorder


def plant(data_dir: Path, content: bytes | str) -> None:
    """Put raw bytes in the key file, owner-only, so only the decoder can object."""
    data = content.encode() if isinstance(content, str) else content
    write_owner_only(data_dir / KEY_FILE_NAME, data)


def file_json(data_dir: Path) -> object:
    data = read_owner_only(data_dir / KEY_FILE_NAME, MAX_FILE_BYTES)
    assert data is not None
    return json.loads(data)


# --- set, replace, remove ------------------------------------------------------------------------


def test_a_new_store_has_no_keys(tmp_path: Path) -> None:
    store, _ = new_store(tmp_path)

    assert store.get(OPENAI) is None
    assert [status.is_set for status in store.statuses()] == [False, False, False]


def test_a_set_key_is_returned_as_a_secret_and_saved(tmp_path: Path) -> None:
    store, _ = new_store(tmp_path)
    key = make_key()

    status = store.set(OPENAI, SecretStr(key))

    assert status == KeyStatus(provider=OPENAI, is_set=True, last_four=key[-4:])
    secret = store.get(OPENAI)
    assert secret is not None
    assert secret.get_secret_value() == key
    assert file_json(tmp_path) == {"version": 1, "keys": {"openai": key}}


def test_a_key_is_saved_stripped(tmp_path: Path) -> None:
    store, _ = new_store(tmp_path)
    key = make_key()

    store.set(OPENAI, SecretStr(f"  {key}\n"))

    assert file_json(tmp_path) == {"version": 1, "keys": {"openai": key}}


def test_a_replaced_key_changes_its_last_four(tmp_path: Path) -> None:
    store, _ = new_store(tmp_path)
    first, second = make_key("a"), make_key("b")
    store.set(OPENAI, SecretStr(first))

    status = store.set(OPENAI, SecretStr(second))

    assert status.last_four == second[-4:]
    assert file_json(tmp_path) == {"version": 1, "keys": {"openai": second}}


def test_remove_leaves_the_other_keys(tmp_path: Path) -> None:
    store, _ = new_store(tmp_path)
    anthropic, openai = make_key("a"), make_key("o")
    store.set(ANTHROPIC, SecretStr(anthropic))
    store.set(OPENAI, SecretStr(openai))

    store.remove(OPENAI)

    assert store.get(OPENAI) is None
    assert file_json(tmp_path) == {"version": 1, "keys": {"anthropic": anthropic}}


def test_removing_the_last_key_keeps_an_empty_file(tmp_path: Path) -> None:
    store, _ = new_store(tmp_path)
    store.set(GEMINI, SecretStr(make_key()))

    store.remove(GEMINI)
    store.remove(GEMINI)

    assert file_json(tmp_path) == {"version": 1, "keys": {}}


def test_removing_when_nothing_is_set_writes_nothing(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    store, _ = new_store(data_dir)

    store.remove(OPENAI)

    assert not data_dir.exists()


def test_statuses_list_every_provider_in_order_with_last_four_only(tmp_path: Path) -> None:
    store, _ = new_store(tmp_path)
    gemini = make_key("g")
    store.set(GEMINI, SecretStr(gemini))

    assert store.statuses() == [
        KeyStatus(provider=ANTHROPIC, is_set=False, last_four=None),
        KeyStatus(provider=OPENAI, is_set=False, last_four=None),
        KeyStatus(provider=GEMINI, is_set=True, last_four=gemini[-4:]),
    ]


def test_the_store_is_an_api_key_source(tmp_path: Path) -> None:
    store, _ = new_store(tmp_path)

    source: ApiKeySource = store

    assert source.get(ANTHROPIC) is None


def test_an_invalid_key_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    store, recorder = new_store(tmp_path)

    with pytest.raises(ReviewerError):
        store.set(OPENAI, SecretStr("too short"))

    assert recorder.registered == []
    assert not (tmp_path / KEY_FILE_NAME).exists()


# --- a damaged or newer file ---------------------------------------------------------------------


def corrupt_variants(canary: str) -> dict[str, bytes]:
    key = make_key()
    return {
        "bad JSON": f'{{"version": 1, "keys": {{"openai": "{canary}'.encode(),
        "deep nesting": ("[" * 10_000 + f'"{canary}"' + "]" * 10_000).encode(),
        "not an object": json.dumps([canary]).encode(),
        "extra field": json.dumps({"version": 1, "keys": {}, "note": canary}).encode(),
        "missing keys": json.dumps({"version": 1, "note": canary}).encode(),
        "bool version": json.dumps({"version": True, "keys": {"openai": canary + key}}).encode(),
        "string version": json.dumps({"version": "1", "keys": {"openai": canary}}).encode(),
        "version zero": json.dumps({"version": 0, "keys": {"openai": canary + key}}).encode(),
        "keys not an object": json.dumps({"version": 1, "keys": [canary]}).encode(),
        "unknown provider": json.dumps({"version": 1, "keys": {"mistral": canary + key}}).encode(),
        "invalid key": json.dumps({"version": 1, "keys": {"openai": canary + " x"}}).encode(),
        "non-string key": json.dumps({"version": 1, "keys": {"openai": 12345678901234}}).encode()
        + canary.encode(),
        "not UTF-8": b'{"version": 1, "keys": {"openai": "' + canary.encode() + b'\xff\xfe"}}',
        "over 64 KiB": b" " * MAX_FILE_BYTES + canary.encode(),
    }


@pytest.mark.parametrize("variant", sorted(corrupt_variants("x")))
def test_a_damaged_file_is_refused_without_quoting_it(tmp_path: Path, variant: str) -> None:
    canary = make_canary()
    plant(tmp_path, corrupt_variants(canary)[variant])
    store, recorder = new_store(tmp_path)

    with pytest.raises(KeyStoreCorruptError) as caught:
        store.statuses()

    error = caught.value
    assert error.message == CORRUPT.format(path=tmp_path / KEY_FILE_NAME)
    assert canary not in str(error)
    assert error.__cause__ is None
    assert error.__context__ is None
    assert recorder.registered == []


def test_a_file_from_a_newer_version_is_refused(tmp_path: Path) -> None:
    canary = make_canary()
    plant(tmp_path, json.dumps({"version": 2, "keys": {}, "origins": canary}))
    store, _ = new_store(tmp_path)

    with pytest.raises(KeyStoreCorruptError) as caught:
        store.get(OPENAI)

    assert caught.value.message == NEWER.format(path=tmp_path / KEY_FILE_NAME)
    assert canary not in str(caught.value)
    assert caught.value.__context__ is None


def test_a_damaged_file_is_not_overwritten_by_a_set(tmp_path: Path) -> None:
    plant(tmp_path, b"{not json")
    store, _ = new_store(tmp_path)

    with pytest.raises(KeyStoreCorruptError):
        store.set(OPENAI, SecretStr(make_key()))

    assert read_owner_only(tmp_path / KEY_FILE_NAME, MAX_FILE_BYTES) == b"{not json"


def test_a_damaged_file_is_logged_by_kind_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    canary = make_canary()
    plant(tmp_path, json.dumps([canary]))
    store, _ = new_store(tmp_path)

    with caplog.at_level(logging.DEBUG), pytest.raises(KeyStoreCorruptError):
        store.statuses()

    assert [(r.getMessage(), getattr(r, "error", None)) for r in caplog.records] == [
        ("Key file unreadable", "corrupt")
    ]
    assert canary not in caplog.text
    assert str(tmp_path) not in caplog.text


# --- refusals from the file system ---------------------------------------------------------------


def expected_unsafe_message(reason: str, data_dir: Path) -> str:
    path = data_dir / KEY_FILE_NAME
    return {
        "link": NOT_REGULAR.format(path=path),
        "not_regular": NOT_REGULAR.format(path=path),
        "wider": (UNSAFE_WINDOWS if sys.platform == "win32" else UNSAFE_POSIX).format(path=path),
        "other_owner": OTHER_OWNER.format(path=path),
        "dir_wider": DIR_WIDER.format(dir=data_dir),
        "unreadable": UNREADABLE.format(path=path),
    }[reason]


@pytest.mark.parametrize(
    "reason", ["link", "not_regular", "wider", "other_owner", "dir_wider", "unreadable"]
)
def test_each_refusal_maps_to_its_fix_it_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    reason: store_module.UnsafeReason,
) -> None:
    def refuse(path: Path, max_bytes: int) -> bytes | None:
        raise UnsafeFileError(reason)

    monkeypatch.setattr(store_module, "read_owner_only", refuse)
    store, _ = new_store(tmp_path)

    with caplog.at_level(logging.WARNING), pytest.raises(KeyStoreUnsafeError) as caught:
        store.statuses()

    assert caught.value.message == expected_unsafe_message(reason, tmp_path)
    assert caught.value.__context__ is None
    assert [(r.getMessage(), getattr(r, "reason", None)) for r in caplog.records] == [
        ("Key file refused", reason)
    ]


def test_an_unexpected_read_error_is_reported_as_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(path: Path, max_bytes: int) -> bytes | None:
        raise OSError("device error")

    monkeypatch.setattr(store_module, "read_owner_only", broken)
    store, _ = new_store(tmp_path)

    with pytest.raises(KeyStoreUnsafeError) as caught:
        store.get(OPENAI)

    assert caught.value.message == UNREADABLE.format(path=tmp_path / KEY_FILE_NAME)
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    "failure",
    [OSError("disk full"), PermissionsNotKeptError("not owner-only")],
    ids=["disk full", "permissions not kept"],
)
def test_a_failed_write_is_unwritable_and_names_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: OSError
) -> None:
    def broken(path: Path, data: bytes) -> None:
        raise failure

    monkeypatch.setattr(store_module, "write_owner_only", broken)
    store, _ = new_store(tmp_path)

    with pytest.raises(KeyStoreUnwritableError) as caught:
        store.set(OPENAI, SecretStr(make_key()))

    assert caught.value.message == UNWRITABLE.format(dir=tmp_path)
    assert caught.value.__context__ is None


def test_a_linked_folder_on_write_is_refused_as_unsafe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def linked(path: Path, data: bytes) -> None:
        raise UnsafeFileError("link")

    monkeypatch.setattr(store_module, "write_owner_only", linked)
    store, _ = new_store(tmp_path)

    with pytest.raises(KeyStoreUnsafeError) as caught:
        store.set(OPENAI, SecretStr(make_key()))

    assert caught.value.message == NOT_REGULAR.format(path=tmp_path / KEY_FILE_NAME)


# --- redaction -----------------------------------------------------------------------------------


def test_load_registers_every_stored_key(tmp_path: Path) -> None:
    writer, _ = new_store(tmp_path)
    keys = {provider: make_key(provider.value[0]) for provider in KeyProvider}
    for provider, key in keys.items():
        writer.set(provider, SecretStr(key))
    store, recorder = new_store(tmp_path)

    store.load()

    assert sorted(recorder.registered) == sorted(keys.values())


def test_get_and_statuses_register_the_keys_they_read(tmp_path: Path) -> None:
    writer, _ = new_store(tmp_path)
    key = make_key()
    writer.set(OPENAI, SecretStr(key))
    store, recorder = new_store(tmp_path)

    store.get(OPENAI)
    store.statuses()

    assert recorder.registered == [key, key]


def test_set_registers_the_key_before_writing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    real_write = store_module.write_owner_only

    def spy_write(path: Path, data: bytes) -> None:
        events.append("write")
        real_write(path, data)

    monkeypatch.setattr(store_module, "write_owner_only", spy_write)
    store = KeyStore(tmp_path, register=lambda value: events.append("register"))

    store.set(OPENAI, SecretStr(make_key()))

    assert events == ["register", "write"]


def test_a_loaded_key_is_masked_in_later_log_lines(tmp_path: Path) -> None:
    key = make_key()
    KeyStore(tmp_path, register=lambda value: None).set(OPENAI, SecretStr(key))
    formatter = JsonFormatter()

    def rendered() -> str:
        record = logging.LogRecord("t", logging.INFO, __file__, 1, "using %s", (key,), None)
        return formatter.format(record)

    assert key in rendered()

    KeyStore(tmp_path).load()

    assert key not in rendered()
    assert "[REDACTED:secret]" in rendered()


def test_set_and_remove_are_logged_by_provider_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store, _ = new_store(tmp_path)
    key = make_key()

    with caplog.at_level(logging.DEBUG):
        store.set(ANTHROPIC, SecretStr(key))
        store.remove(ANTHROPIC)

    assert [(r.getMessage(), getattr(r, "provider", None)) for r in caplog.records] == [
        ("API key set", "anthropic"),
        ("API key removed", "anthropic"),
    ]
    assert key[:-4] not in caplog.text


# --- temp files a crash left behind --------------------------------------------------------------


def stale_temp(data_dir: Path) -> Path:
    path = data_dir / f".{KEY_FILE_NAME}.{'0' * 16}.tmp"
    write_owner_only(path, b"partial")
    then = time.time() - 120
    os.utime(path, (then, then))
    return path


def test_load_removes_stale_temp_files(tmp_path: Path) -> None:
    stale = stale_temp(tmp_path)
    store, _ = new_store(tmp_path)

    store.load()

    assert not stale.exists()


@pytest.mark.parametrize("operation", ["set", "remove"])
def test_set_and_remove_remove_stale_temp_files(tmp_path: Path, operation: str) -> None:
    store, _ = new_store(tmp_path)
    store.set(OPENAI, SecretStr(make_key()))
    stale = stale_temp(tmp_path)

    if operation == "set":
        store.set(GEMINI, SecretStr(make_key()))
    else:
        store.remove(OPENAI)

    assert not stale.exists()


# --- concurrency and hygiene ---------------------------------------------------------------------


def test_twenty_concurrent_writers_lose_nothing_and_the_file_always_parses(
    tmp_path: Path,
) -> None:
    store, _ = new_store(tmp_path)
    providers = list(KeyProvider)
    keys = [make_key(chr(ord("a") + index)) for index in range(20)]
    barrier = threading.Barrier(len(keys))
    errors: list[BaseException] = []

    def work(index: int) -> None:
        try:
            barrier.wait()
            store.set(providers[index % 3], SecretStr(keys[index]))
            store.statuses()
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=work, args=(index,)) for index in range(len(keys))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    saved = file_json(tmp_path)
    assert isinstance(saved, dict)
    assert set(saved["keys"]) == {"anthropic", "openai", "gemini"}
    for name, key in saved["keys"].items():
        assert key in keys[providers.index(KeyProvider(name)) :: 3]
    assert [path.name for path in tmp_path.iterdir()] == [KEY_FILE_NAME]


def test_reprs_hold_no_key(tmp_path: Path) -> None:
    store, _ = new_store(tmp_path)
    key = make_key()
    status = store.set(OPENAI, SecretStr(key))

    for text in (repr(store), repr(status), repr(store.get(OPENAI)), str(store.get(OPENAI))):
        assert key[:-4] not in text


def test_nothing_is_printed_to_stdout_or_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, _ = new_store(tmp_path)
    key = make_key()
    store.set(OPENAI, SecretStr(key))
    store.statuses()

    captured = capsys.readouterr()
    assert key not in captured.out + captured.err


# --- security audit fixes ------------------------------------------------------------------------


def test_load_never_raises_a_bare_os_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit F3: a folder that can't even be checked is reported with a fix-it message."""

    def denied(path: Path) -> bool:
        raise PermissionError("access denied")

    monkeypatch.setattr(owner_only, "is_link", denied)
    store, _ = new_store(tmp_path)

    with pytest.raises(ReviewerError) as caught:
        store.load()

    assert isinstance(caught.value, KeyStoreUnsafeError)
    assert caught.value.message == UNREADABLE.format(path=tmp_path / KEY_FILE_NAME)


def test_a_wider_folder_with_no_key_file_reads_as_no_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Audit F5: a umask-002 data folder isn't an error before any key is set."""
    monkeypatch.setattr(owner_only, "_dir_is_private", lambda seen: False)
    store, _ = new_store(tmp_path)

    store.load()

    assert [status.is_set for status in store.statuses()] == [False, False, False]


def test_a_wider_folder_with_a_key_file_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _ = new_store(tmp_path)
    store.set(OPENAI, SecretStr(make_key()))
    monkeypatch.setattr(owner_only, "_dir_is_private", lambda seen: False)

    with pytest.raises(KeyStoreUnsafeError) as caught:
        store.statuses()

    assert caught.value.message == DIR_WIDER.format(dir=tmp_path)
