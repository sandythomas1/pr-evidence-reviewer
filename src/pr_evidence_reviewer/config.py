"""Runner settings. Everything the app needs from the outside world is passed in through here."""

from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import platformdirs

from pr_evidence_reviewer.llm.anthropic_api import VENDOR as ANTHROPIC_VENDOR
from pr_evidence_reviewer.llm.gemini_api import VENDOR as GEMINI_API_VENDOR
from pr_evidence_reviewer.llm.openai_api import VENDOR as OPENAI_VENDOR

APP_NAME = "pr-evidence-reviewer"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_CHECKOUT_CACHE_MAX_BYTES = 2 * 1024**3
# How long a saved repository copy or evidence packet is kept unused (review S9: one setting).
DEFAULT_RETENTION_TTL = timedelta(days=7)
# Ollama's own default address. Validated at startup by llm.ollama.ollama_endpoint (ADR 0004).
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
# The API-key providers' models, fixed at startup by --anthropic-model, --openai-model and
# --gemini-model and validated by llm.hosted.validate_model.
DEFAULT_ANTHROPIC_MODEL = ANTHROPIC_VENDOR.default_model
DEFAULT_OPENAI_MODEL = OPENAI_VENDOR.default_model
DEFAULT_GEMINI_MODEL = GEMINI_API_VENDOR.default_model
# Deep review lets an agent read around the checkout, so it gets longer than a standard call (300 s)
# and a bigger reply cap (standard: 2 MiB).
DEFAULT_DEEP_REVIEW_TIMEOUT_SECONDS = 900.0
DEFAULT_DEEP_REVIEW_MAX_OUTPUT_BYTES = 4 * 1024 * 1024
# Each deep review writes a working copy and runs an agent for minutes, so they're bounded (threat T7).
DEFAULT_DEEP_REVIEW_MAX_CONCURRENT = 1
DEFAULT_DEEP_REVIEW_MAX_TREE_BYTES = 256 * 1024 * 1024
# Background review jobs (#25): how many run at once, how many are kept, and for how long.
DEFAULT_REVIEW_JOBS_MAX_RUNNING = 2
DEFAULT_REVIEW_JOBS_MAX_STORED = 50
DEFAULT_REVIEW_JOBS_TTL = timedelta(hours=1)
DEFAULT_REVIEW_JOBS_CANCEL_WAIT_SECONDS = 15.0


def _default_web_dist() -> Path:
    """The built UI in a source checkout: <repo>/web/dist."""
    return Path(__file__).resolve().parents[2] / "web" / "dist"


def _default_evals_dir() -> Path:
    """Labeled eval cases in a source checkout: <repo>/evals (`prev eval` is a checkout command)."""
    return Path(__file__).resolve().parents[2] / "evals"


def _default_cache_dir() -> Path:
    """Evictable per-user state: repository checkouts."""
    return Path(platformdirs.user_cache_dir(APP_NAME, appauthor=False))


def _default_data_dir() -> Path:
    """Durable per-user state: stored evidence packets."""
    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))


@dataclass(frozen=True)
class Settings:
    """Settings for one runner process. Directories are only named here, never created."""

    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    web_dist: Path = field(default_factory=_default_web_dist)
    evals_dir: Path = field(default_factory=_default_evals_dir)
    cache_dir: Path = field(default_factory=_default_cache_dir)
    data_dir: Path = field(default_factory=_default_data_dir)
    checkout_cache_max_bytes: int = DEFAULT_CHECKOUT_CACHE_MAX_BYTES
    retention_ttl: timedelta = DEFAULT_RETENTION_TTL
    ollama_url: str = DEFAULT_OLLAMA_URL
    ollama_model: str | None = None
    ollama_allow_remote: bool = False
    anthropic_model: str = DEFAULT_ANTHROPIC_MODEL
    openai_model: str = DEFAULT_OPENAI_MODEL
    gemini_model: str = DEFAULT_GEMINI_MODEL
    deep_review_timeout_seconds: float = DEFAULT_DEEP_REVIEW_TIMEOUT_SECONDS
    deep_review_max_output_bytes: int = DEFAULT_DEEP_REVIEW_MAX_OUTPUT_BYTES
    deep_review_max_concurrent: int = DEFAULT_DEEP_REVIEW_MAX_CONCURRENT
    deep_review_max_tree_bytes: int = DEFAULT_DEEP_REVIEW_MAX_TREE_BYTES
    review_jobs_max_running: int = DEFAULT_REVIEW_JOBS_MAX_RUNNING
    review_jobs_max_stored: int = DEFAULT_REVIEW_JOBS_MAX_STORED
    review_jobs_ttl: timedelta = DEFAULT_REVIEW_JOBS_TTL
    review_jobs_cancel_wait_seconds: float = DEFAULT_REVIEW_JOBS_CANCEL_WAIT_SECONDS

    @property
    def packets_dir(self) -> Path:
        """Stored evidence packets (`prev cache clear --packets` deletes them)."""
        return self.data_dir / "packets"

    @property
    def worktrees_dir(self) -> Path:
        """Deep review's private working copies, each removed when its review ends."""
        return self.cache_dir / "worktrees"

    @property
    def is_loopback(self) -> bool:
        return self.host in LOOPBACK_HOSTS

    @property
    def allowed_hosts(self) -> list[str]:
        """Host headers the server answers. Blocks DNS-rebinding pages from reaching the API."""
        hosts = {"127.0.0.1", "localhost", "[::1]", self.host}
        return sorted(hosts)
