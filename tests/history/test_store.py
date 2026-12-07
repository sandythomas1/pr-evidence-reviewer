"""The history store: persistence, paging, delete, the size bound, validation on read, file safety (AC4)."""

import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

from pr_evidence_reviewer.fs.owner_only import UnsafeFileError, check_owner_only
from pr_evidence_reviewer.history import store as store_module
from pr_evidence_reviewer.history.models import (
    NotSavableError,
    VerdictTally,
    entry_from_view,
    tally_for,
)
from pr_evidence_reviewer.history.store import (
    HistoryStore,
    InvalidSavedReviewError,
    ReportTooLargeError,
)
from tests.history.builders import FINISHED, execute, job_id, report, view
from tests.review.builders import HEAD_SHA


def history_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "history" / "history.sqlite3"


def opened(tmp_path: Path, max_reviews: int = 200) -> HistoryStore:
    store = HistoryStore(history_path(tmp_path), max_reviews=max_reviews)
    assert store.open().status == "ready"
    return store


def save(store: HistoryStore, *numbers: int) -> None:
    for n in numbers:
        store.save(entry_from_view(view(n)))


def ids(store: HistoryStore, before: int | None = None, limit: int = 20) -> list[str]:
    return [item.id for item in store.page(before, limit).page.items]


# --- Persistence ---------------------------------------------------------------------------------


def test_a_saved_review_round_trips_with_its_metadata_and_report(tmp_path: Path) -> None:
    store = opened(tmp_path)
    saved_view = view(1)

    store.save(entry_from_view(saved_view))
    saved = HistoryStore(history_path(tmp_path), max_reviews=200).get(job_id(1))

    assert saved is not None
    assert saved.report == saved_view.report
    item = saved.item
    assert item.id == job_id(1)
    assert (item.pr.owner, item.pr.repo, item.pr.number) == ("acme", "shop", 7)
    assert item.title == "Add retry to the upload client"
    assert item.head_sha == HEAD_SHA
    assert (item.mode, item.provider, item.model) == ("standard", "claude_code", "claims-model")
    assert item.finished_at == saved_view.finished_at
    assert item.started_at == saved_view.started_at
    assert item.tally == VerdictTally(
        claims=2, supported=1, contradicted=1, insufficient_evidence=0, analysis_failed=0
    )


def test_the_verdicts_model_wins_over_the_claims_model(tmp_path: Path) -> None:
    store = opened(tmp_path)

    store.save(entry_from_view(view(1, result=report(model="verdict-model"))))

    saved = store.get(job_id(1))
    assert saved is not None
    assert saved.item.model == "verdict-model"


def test_times_are_stored_as_utc_text(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1)

    with closing(sqlite3.connect(history_path(tmp_path))) as conn:
        finished = conn.execute("SELECT finished_at FROM reviews").fetchone()[0]

    assert finished.endswith("+00:00")


def test_only_a_succeeded_review_with_a_report_can_be_saved() -> None:
    with pytest.raises(NotSavableError):
        entry_from_view(view(1, status="cancelled"))


# --- List and cursor -----------------------------------------------------------------------------


def test_the_list_is_newest_first(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1, 2, 3)

    assert ids(store) == [job_id(3), job_id(2), job_id(1)]


def test_the_cursor_pages_through_older_reviews(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1, 2, 3, 4, 5)

    first = store.page(None, 2).page
    second = store.page(first.next_before, 2).page
    third = store.page(second.next_before, 2).page

    assert [item.id for item in first.items] == [job_id(5), job_id(4)]
    assert [item.id for item in second.items] == [job_id(3), job_id(2)]
    assert [item.id for item in third.items] == [job_id(1)]
    assert first.next_before is not None
    assert second.next_before is not None
    assert third.next_before is None


def test_a_full_last_page_still_offers_a_cursor_that_then_returns_nothing(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1, 2)

    first = store.page(None, 2).page
    after = store.page(first.next_before, 2).page

    assert first.next_before is not None
    assert after.items == []
    assert after.next_before is None


def test_the_cursor_stays_put_after_a_delete(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1, 2, 3, 4)
    first = store.page(None, 2).page

    assert store.delete(job_id(4))
    assert store.delete(job_id(3))

    assert ids(store, first.next_before, 2) == [job_id(2), job_id(1)]


def test_an_empty_history_lists_nothing(tmp_path: Path) -> None:
    page = opened(tmp_path).page(None, 20).page

    assert (page.items, page.next_before) == ([], None)


# --- Delete --------------------------------------------------------------------------------------


def test_delete_removes_one_review_for_good(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1, 2)

    assert store.delete(job_id(1)) is True

    assert store.get(job_id(1)) is None
    assert ids(opened(tmp_path)) == [job_id(2)]


def test_deleting_an_unknown_id_reports_not_found(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1)

    assert store.delete(job_id(99)) is False
    assert store.get(job_id(99)) is None
    assert ids(store) == [job_id(1)]


# --- Bound (FR7) ---------------------------------------------------------------------------------


def test_the_oldest_reviews_are_dropped_beyond_the_bound(tmp_path: Path) -> None:
    store = opened(tmp_path, max_reviews=3)
    save(store, 1, 2, 3)

    evicted = store.save(entry_from_view(view(4)))

    assert evicted == 1
    assert ids(store) == [job_id(4), job_id(3), job_id(2)]
    assert store.get(job_id(1)) is None


def test_saving_within_the_bound_drops_nothing(tmp_path: Path) -> None:
    store = opened(tmp_path, max_reviews=3)

    assert store.save(entry_from_view(view(1))) == 0


def test_an_oversized_report_is_not_saved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = opened(tmp_path)
    entry = entry_from_view(view(1))
    monkeypatch.setattr(store_module, "MAX_REPORT_BYTES", len(entry.report_json.encode()) - 1)

    with pytest.raises(ReportTooLargeError):
        store.save(entry)

    assert ids(store) == []


# --- Validation on read --------------------------------------------------------------------------


def test_a_row_that_does_not_validate_is_skipped_and_counted(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1, 2, 3)
    execute(history_path(tmp_path), "UPDATE reviews SET mode = 'sideways' WHERE id = ?", job_id(2))

    stored = store.page(None, 20)

    assert [item.id for item in stored.page.items] == [job_id(3), job_id(1)]
    assert stored.skipped == 1


def test_a_skipped_row_still_advances_the_cursor(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1, 2, 3)
    execute(history_path(tmp_path), "UPDATE reviews SET mode = 'sideways' WHERE id = ?", job_id(2))

    first = store.page(None, 2)

    assert [item.id for item in first.page.items] == [job_id(3)]
    assert ids(store, first.page.next_before, 2) == [job_id(1)]


@pytest.mark.parametrize(
    ("damage", "value"),
    [
        ("UPDATE reviews SET report_json = ?", '{"not": "a report"}'),
        ("UPDATE reviews SET report_json = ?", "not json"),
        ("UPDATE reviews SET mode = ?", "sideways"),
    ],
)
def test_a_stored_review_that_does_not_validate_is_refused(
    tmp_path: Path, damage: str, value: str
) -> None:
    store = opened(tmp_path)
    save(store, 1)
    execute(history_path(tmp_path), damage, value)

    with pytest.raises(InvalidSavedReviewError):
        store.get(job_id(1))


# --- Tally ---------------------------------------------------------------------------------------


def test_the_tally_counts_each_claim_once_and_a_claim_without_a_verdict_as_failed() -> None:
    tally = tally_for(
        report(
            [
                "supported",
                "supported",
                "contradicted",
                "insufficient_evidence",
                "analysis_failed",
                None,
            ]
        )
    )

    assert tally == VerdictTally(
        claims=6, supported=2, contradicted=1, insufficient_evidence=1, analysis_failed=2
    )


def test_a_review_with_no_claims_tallies_zero() -> None:
    assert tally_for(report([])) == VerdictTally(
        claims=0, supported=0, contradicted=0, insufficient_evidence=0, analysis_failed=0
    )


# --- File safety ---------------------------------------------------------------------------------


def test_the_database_is_made_owner_only_in_its_own_folder(tmp_path: Path) -> None:
    opened(tmp_path)
    path = history_path(tmp_path)

    assert check_owner_only(path) is True
    assert sorted(child.name for child in path.parent.iterdir()) == ["history.sqlite3"]


def test_an_existing_history_folder_is_reused(tmp_path: Path) -> None:
    opened(tmp_path)

    store = HistoryStore(history_path(tmp_path), max_reviews=200)

    assert store.open().status == "ready"


def test_a_saved_review_leaves_no_journal_behind(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1)
    store.delete(job_id(1))

    assert sorted(child.name for child in history_path(tmp_path).parent.iterdir()) == [
        "history.sqlite3"
    ]


def test_a_linked_database_file_is_refused(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere.sqlite3"
    opened(tmp_path)
    path = history_path(tmp_path)
    os.replace(path, elsewhere)
    try:
        path.symlink_to(elsewhere)
    except OSError:
        pytest.skip("creating symlinks needs Developer Mode or admin on Windows")

    with pytest.raises(UnsafeFileError) as refused:
        HistoryStore(path, max_reviews=200).open()

    assert refused.value.reason == "link"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_a_database_file_others_can_read_is_refused(tmp_path: Path) -> None:
    opened(tmp_path)
    path = history_path(tmp_path)
    os.chmod(path, 0o644)

    with pytest.raises(UnsafeFileError) as refused:
        HistoryStore(path, max_reviews=200).open()

    assert refused.value.reason == "wider"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_the_history_folder_is_made_0700(tmp_path: Path) -> None:
    opened(tmp_path)

    assert os.stat(history_path(tmp_path).parent).st_mode & 0o777 == 0o700


def test_a_file_that_is_not_a_database_is_an_error_not_a_crash(tmp_path: Path) -> None:
    opened(tmp_path)
    path = history_path(tmp_path)
    with open(path, "r+b") as damaged:
        damaged.write(b"this is not a database at all" * 10)

    with pytest.raises(sqlite3.DatabaseError):
        HistoryStore(path, max_reviews=200).open()


def test_the_bound_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="max_reviews"):
        HistoryStore(history_path(tmp_path), max_reviews=0)


def test_finished_times_keep_their_order(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1, 2)

    items = store.page(None, 20).page.items

    assert [item.finished_at for item in items] == [
        FINISHED.replace(minute=32),
        FINISHED.replace(minute=31),
    ]


# --- Security audit fixes (S1, S3, S4) -----------------------------------------------------------


def test_a_deleted_review_leaves_none_of_its_bytes_in_the_file(tmp_path: Path) -> None:
    marker = "MARKER-private-excerpt-5f1c9e"
    store = opened(tmp_path)
    save(store, 1)
    result = report()
    store.save(
        entry_from_view(
            view(
                2,
                result=result.model_copy(
                    update={
                        "snapshot": result.snapshot.model_copy(
                            update={"title": marker, "body": marker * 50}
                        )
                    }
                ),
            )
        )
    )
    path = history_path(tmp_path)
    assert marker.encode() in path.read_bytes()

    assert store.delete(job_id(2))

    for leftover in path.parent.iterdir():
        assert marker.encode() not in leftover.read_bytes(), leftover.name
    assert ids(store) == [job_id(1)]


def test_an_evicted_review_leaves_none_of_its_bytes_in_the_file(tmp_path: Path) -> None:
    marker = "MARKER-evicted-excerpt-0a7d2b"
    store = opened(tmp_path, max_reviews=1)
    result = report()
    store.save(
        entry_from_view(
            view(
                1,
                result=result.model_copy(
                    update={"snapshot": result.snapshot.model_copy(update={"title": marker})}
                ),
            )
        )
    )

    save(store, 2)

    assert marker.encode() not in history_path(tmp_path).read_bytes()


def test_a_link_swapped_in_after_open_is_refused_on_the_next_use(tmp_path: Path) -> None:
    store = opened(tmp_path)
    save(store, 1)
    path = history_path(tmp_path)
    elsewhere = tmp_path / "elsewhere.sqlite3"
    os.replace(path, elsewhere)
    try:
        path.symlink_to(elsewhere)
    except OSError:
        pytest.skip("creating symlinks needs Developer Mode or admin on Windows")

    for use in (
        lambda: store.page(None, 20),
        lambda: store.get(job_id(1)),
        lambda: store.delete(job_id(1)),
        lambda: store.save(entry_from_view(view(2))),
    ):
        with pytest.raises(UnsafeFileError) as refused:
            use()
        assert refused.value.reason == "link"
    assert ids_via(elsewhere) == [job_id(1)]


def ids_via(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as conn:
        return [row[0] for row in conn.execute("SELECT id FROM reviews ORDER BY seq DESC")]


TAMPERED_ROWS = [
    ("UPDATE reviews SET owner = ? WHERE id = ?", "acme/../../user"),
    ("UPDATE reviews SET owner = ? WHERE id = ?", "-acme"),
    ("UPDATE reviews SET repo = ? WHERE id = ?", "shop/pulls/1?x="),
    ("UPDATE reviews SET repo = ? WHERE id = ?", ".."),
    ("UPDATE reviews SET head_sha = ? WHERE id = ?", "a" * 39),
    ("UPDATE reviews SET head_sha = ? WHERE id = ?", "A" * 40),
    ("UPDATE reviews SET number = ? WHERE id = ?", 0),
]


@pytest.mark.parametrize(("damage", "value"), TAMPERED_ROWS)
def test_a_row_with_a_tampered_pull_request_or_commit_is_skipped(
    tmp_path: Path, damage: str, value: object
) -> None:
    store = opened(tmp_path)
    save(store, 1, 2)
    execute(history_path(tmp_path), damage, value, job_id(1))

    stored = store.page(None, 20)

    assert [item.id for item in stored.page.items] == [job_id(2)]
    assert stored.skipped == 1
    with pytest.raises(InvalidSavedReviewError):
        store.get(job_id(1))
