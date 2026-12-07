from datetime import timedelta
from pathlib import Path

import platformdirs

from pr_evidence_reviewer.config import Settings


def test_cache_and_data_dirs_default_to_the_per_user_platform_dirs() -> None:
    settings = Settings()

    assert settings.cache_dir == Path(
        platformdirs.user_cache_dir("pr-evidence-reviewer", appauthor=False)
    )
    assert settings.data_dir == Path(
        platformdirs.user_data_dir("pr-evidence-reviewer", appauthor=False)
    )


def test_checkout_retention_defaults_to_two_gib_and_seven_days() -> None:
    settings = Settings()

    assert settings.checkout_cache_max_bytes == 2 * 1024**3
    assert settings.retention_ttl == timedelta(days=7)


def test_tests_can_point_state_at_a_temporary_directory(tmp_path: Path) -> None:
    settings = Settings(cache_dir=tmp_path / "cache", data_dir=tmp_path / "data")

    assert settings.cache_dir == tmp_path / "cache"
    assert settings.data_dir == tmp_path / "data"


def test_building_settings_creates_no_directories(tmp_path: Path) -> None:
    Settings(cache_dir=tmp_path / "cache", data_dir=tmp_path / "data")

    assert list(tmp_path.iterdir()) == []


def test_ollama_defaults_to_this_machine_with_no_model_and_no_remote() -> None:
    settings = Settings()

    assert settings.ollama_url == "http://127.0.0.1:11434"
    assert settings.ollama_model is None
    assert settings.ollama_allow_remote is False


def test_deep_review_gets_a_longer_timeout_and_a_bigger_output_cap_than_standard() -> None:
    settings = Settings()

    assert settings.deep_review_timeout_seconds == 900.0
    assert settings.deep_review_timeout_seconds > 300.0
    assert settings.deep_review_max_output_bytes == 4 * 1024 * 1024


def test_deep_review_runs_one_at_a_time_with_a_bounded_working_copy() -> None:
    """Threat T7: each deep review copies a repository and runs an agent for minutes."""
    settings = Settings()

    assert settings.deep_review_max_concurrent == 1
    assert settings.deep_review_max_tree_bytes == 256 * 1024 * 1024


def test_deep_review_working_copies_live_under_the_cache(tmp_path: Path) -> None:
    settings = Settings(cache_dir=tmp_path / "cache", data_dir=tmp_path / "data")

    assert settings.worktrees_dir == tmp_path / "cache" / "worktrees"
    assert list(tmp_path.iterdir()) == []


def test_review_history_lives_in_its_own_data_folder_and_keeps_200(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")

    assert settings.history_path == tmp_path / "data" / "history" / "history.sqlite3"
    assert settings.history_max_reviews == 200
