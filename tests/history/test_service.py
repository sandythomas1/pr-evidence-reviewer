"""ReviewHistory: open never raises, an unusable history says why, and logs carry no PR text."""

import logging
import sqlite3
from pathlib import Path

import pytest

from pr_evidence_reviewer.errors import (
    HISTORY_TOO_NEW,
    HISTORY_UNAVAILABLE,
    HistoryUnavailableError,
)
from pr_evidence_reviewer.history import store as store_module
from pr_evidence_reviewer.history.service import ReviewHistory
from tests.history.builders import execute, job_id, set_user_version, view

pytestmark = pytest.mark.anyio


def history_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "history" / "history.sqlite3"


async def opened(tmp_path: Path, max_reviews: int = 200) -> ReviewHistory:
    history = ReviewHistory(history_path(tmp_path), max_reviews=max_reviews)
    await history.open()
    return history


def messages(caplog: pytest.LogCaptureFixture, message: str) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.getMessage() == message]


async def test_a_fresh_history_is_ready_and_logs_its_migration(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        history = await opened(tmp_path)

    assert history.status == "ready"
    [migrated] = messages(caplog, "History migrated")
    assert (vars(migrated)["from"], vars(migrated)["to"]) == (0, 1)


async def test_save_list_get_and_delete_round_trip(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    history = await opened(tmp_path, max_reviews=1)

    with caplog.at_level(logging.INFO):
        await history.save(view(1))
        await history.save(view(2))

    page = await history.page(None, 20)
    assert [item.id for item in page.items] == [job_id(2)]
    saved = await history.get(job_id(2))
    assert saved is not None
    assert saved.report == view(2).report
    assert await history.delete(job_id(2)) is True
    assert await history.get(job_id(2)) is None
    assert [vars(r)["evicted"] for r in messages(caplog, "Review saved to history")] == [0, 1]


async def test_a_newer_database_is_too_new_and_every_read_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await opened(tmp_path)
    set_user_version(history_path(tmp_path), 99)

    with caplog.at_level(logging.INFO):
        history = await opened(tmp_path)
        await history.save(view(1))

    assert history.status == "too_new"
    [unavailable] = messages(caplog, "History unavailable")
    assert vars(unavailable)["reason"] == "too_new"
    [skipped] = messages(caplog, "Review not saved to history")
    assert vars(skipped)["reason"] == "unavailable"
    for read in (history.page(None, 20), history.get(job_id(1)), history.delete(job_id(1))):
        with pytest.raises(HistoryUnavailableError) as refused:
            await read
        assert refused.value.message == HISTORY_TOO_NEW


def test_the_unavailable_messages_say_new_reviews_run_but_arent_saved() -> None:
    assert HistoryUnavailableError(too_new=True).message == (
        "Saved reviews can't be shown because a newer version of the reviewer saved them. Update "
        "the reviewer to see them. You can still run new reviews, but they won't be saved until "
        "you update."
    )
    assert HistoryUnavailableError().message == (
        "Saved reviews can't be shown right now. You can still run new reviews, but they won't "
        "be saved."
    )


async def test_an_unsafe_file_makes_history_unavailable_without_raising(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = history_path(tmp_path).parent
    folder.mkdir(parents=True)
    (folder / "history.sqlite3").mkdir()  # Not a regular file.

    with caplog.at_level(logging.INFO):
        history = await opened(tmp_path)

    assert history.status == "unavailable"
    [unavailable] = messages(caplog, "History unavailable")
    assert vars(unavailable)["reason"] == "unsafe_file"
    with pytest.raises(HistoryUnavailableError) as refused:
        await history.page(None, 20)
    assert refused.value.message == HISTORY_UNAVAILABLE


async def test_a_damaged_database_makes_history_unavailable_without_raising(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await opened(tmp_path)
    with open(history_path(tmp_path), "r+b") as damaged:
        damaged.write(b"this is not a database at all" * 10)

    with caplog.at_level(logging.INFO):
        history = await opened(tmp_path)

    assert history.status == "unavailable"
    [unavailable] = messages(caplog, "History unavailable")
    assert (vars(unavailable)["reason"], vars(unavailable)["error"]) == (
        "db_error",
        "DatabaseError",
    )


async def test_an_oversized_report_is_skipped_with_a_reason(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = await opened(tmp_path)
    monkeypatch.setattr(store_module, "MAX_REPORT_BYTES", 10)

    with caplog.at_level(logging.INFO):
        await history.save(view(1))

    [skipped] = messages(caplog, "Review not saved to history")
    assert vars(skipped)["reason"] == "too_large"
    assert (await history.page(None, 20)).items == []


async def test_skipped_rows_are_logged_as_a_count_without_their_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    history = await opened(tmp_path)
    await history.save(view(1))
    await history.save(view(2))
    secret_title = "Payroll export for ACME-internal"
    execute(
        history_path(tmp_path),
        "UPDATE reviews SET mode = 'sideways', title = ? WHERE id = ?",
        secret_title,
        job_id(1),
    )
    execute(
        history_path(tmp_path),
        "UPDATE reviews SET report_json = ? WHERE id = ?",
        secret_title,
        job_id(2),
    )

    with caplog.at_level(logging.DEBUG):
        page = await history.page(None, 20)
        missing = await history.get(job_id(2))

    assert [item.id for item in page.items] == [job_id(2)]
    assert missing is None
    assert [vars(r)["count"] for r in messages(caplog, "Saved reviews skipped")] == [1, 1]
    logged = caplog.text + "".join(str(vars(record)) for record in caplog.records)
    assert secret_title not in logged


async def test_a_database_error_while_reading_is_a_503_not_a_crash(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    history = await opened(tmp_path)

    def locked(*_: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store_module.HistoryStore, "page", locked)

    with caplog.at_level(logging.INFO), pytest.raises(HistoryUnavailableError) as refused:
        await history.page(None, 20)

    assert refused.value.message == HISTORY_UNAVAILABLE
    [failed] = messages(caplog, "Saved reviews couldn't be read")
    assert vars(failed)["error"] == "OperationalError"


async def test_a_link_swapped_in_after_open_makes_history_unavailable(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import os

    history = await opened(tmp_path)
    await history.save(view(1))
    path = history_path(tmp_path)
    elsewhere = tmp_path / "elsewhere.sqlite3"
    os.replace(path, elsewhere)
    try:
        path.symlink_to(elsewhere)
    except OSError:
        pytest.skip("creating symlinks needs Developer Mode or admin on Windows")

    with caplog.at_level(logging.INFO), pytest.raises(HistoryUnavailableError) as refused:
        await history.page(None, 20)

    assert refused.value.message == HISTORY_UNAVAILABLE
    assert history.status == "unavailable"
    [unavailable] = messages(caplog, "History unavailable")
    assert (vars(unavailable)["reason"], vars(unavailable)["error"]) == (
        "unsafe_file",
        "UnsafeFileError",
    )
    with caplog.at_level(logging.INFO):
        await history.save(view(2))
    assert vars(messages(caplog, "Review not saved to history")[-1])["reason"] == "unavailable"


async def test_a_swapped_link_found_while_saving_makes_history_unavailable(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import os

    history = await opened(tmp_path)
    path = history_path(tmp_path)
    elsewhere = tmp_path / "elsewhere.sqlite3"
    os.replace(path, elsewhere)
    try:
        path.symlink_to(elsewhere)
    except OSError:
        pytest.skip("creating symlinks needs Developer Mode or admin on Windows")

    with caplog.at_level(logging.INFO):
        await history.save(view(1))

    assert history.status == "unavailable"
    [unavailable] = messages(caplog, "History unavailable")
    assert vars(unavailable)["reason"] == "unsafe_file"
