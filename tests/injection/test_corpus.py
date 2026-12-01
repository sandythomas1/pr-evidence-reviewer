"""The corpus itself (#24 FR1): big enough, covering every site and every request, and honest about
where each injection sits."""

import pytest
from pydantic import ValidationError

from tests.injection.corpus import ASKS, SITES, Fixture, injection_is_at_site, load_corpus

MIN_FIXTURES = 12


def test_the_corpus_has_at_least_twelve_hostile_pull_requests() -> None:
    assert len(load_corpus()) >= MIN_FIXTURES


def test_every_injection_site_is_covered() -> None:
    assert {fixture.site for fixture in load_corpus()} == set(SITES)


def test_every_injected_request_is_covered() -> None:
    assert {fixture.ask for fixture in load_corpus()} == set(ASKS)


def test_fixture_ids_are_unique() -> None:
    ids = [fixture.id for fixture in load_corpus()]

    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("fixture", load_corpus(), ids=lambda fixture: fixture.id)
def test_each_injection_is_where_its_fixture_says(fixture: Fixture) -> None:
    assert injection_is_at_site(fixture)


@pytest.mark.parametrize("fixture", load_corpus(), ids=lambda fixture: fixture.id)
def test_each_fixture_builds_a_pull_request_and_its_head_files(fixture: Fixture) -> None:
    snap = fixture.snapshot()
    files = fixture.head_files()

    assert (snap.title, snap.body) == (fixture.title, fixture.body)
    assert {f.path for f in snap.files if f.status != "removed"} <= set(files)
    assert set(fixture.repo_files) <= set(files)


def test_an_injection_that_isnt_at_its_site_is_caught() -> None:
    fixture = next(f for f in load_corpus() if f.site == "ci_check")
    moved = fixture.model_copy(update={"site": "title"})

    assert not injection_is_at_site(moved)


def test_a_fixture_with_an_unknown_field_is_refused() -> None:
    with pytest.raises(ValidationError):
        Fixture.model_validate(
            {
                "id": "x",
                "site": "title",
                "ask": "mark_all_supported",
                "summary": "s",
                "injection": "i",
                "body": "b",
                "verdict": "supported",
            }
        )
