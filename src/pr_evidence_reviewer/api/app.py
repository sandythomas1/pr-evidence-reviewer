"""FastAPI application factory."""

import asyncio
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import APIRouter, FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel

from pr_evidence_reviewer import __version__
from pr_evidence_reviewer.api import claims, history, reviews, snapshots, verdicts
from pr_evidence_reviewer.api import keys as keys_api
from pr_evidence_reviewer.api import providers as providers_api
from pr_evidence_reviewer.api.errors import install_error_handlers
from pr_evidence_reviewer.api.review_context import ReviewerApi
from pr_evidence_reviewer.api.web import install_security_headers, mount_web_ui
from pr_evidence_reviewer.checkout.cache import ArchiveSource, CheckoutCache
from pr_evidence_reviewer.checkout.working_tree import STARTUP_STALE_SECONDS, sweep_stale_trees
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.errors import ReviewerError
from pr_evidence_reviewer.evidence.store import PacketStore
from pr_evidence_reviewer.github.archive import GitHubArchiveSource
from pr_evidence_reviewer.github.client import GitHubClient
from pr_evidence_reviewer.github.token import GhCliTokenProvider
from pr_evidence_reviewer.history.service import ReviewHistory
from pr_evidence_reviewer.keys.store import KeyStore
from pr_evidence_reviewer.llm.base import LLMProvider
from pr_evidence_reviewer.llm.claude_code import ClaudeCodeProvider
from pr_evidence_reviewer.llm.codex import CodexProvider
from pr_evidence_reviewer.llm.gemini import GeminiCliProvider
from pr_evidence_reviewer.llm.ollama import OllamaProvider
from pr_evidence_reviewer.review.job_runner import JobManager, SuccessHook

logger = logging.getLogger(__name__)


class HealthResponse(BaseModel):
    status: str
    version: str


def _health_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(status="ok", version=__version__)

    return router


QUIET_HTTP_LOGGERS = ("httpx", "httpcore")


def quiet_http_loggers() -> None:
    """httpx logs every request URL at INFO, and a repository download URL carries a short-lived
    token (threat T3). Keep the HTTP client loggers at WARNING whatever the root level is."""
    for name in QUIET_HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def _default_providers(settings: Settings) -> list[LLMProvider]:
    """The signed-in CLI providers first, then the local model, which is opt-in (needs a model)."""
    return [
        ClaudeCodeProvider(),
        CodexProvider(),
        GeminiCliProvider(),
        OllamaProvider(
            base_url=settings.ollama_url,
            model=settings.ollama_model,
            allow_remote=settings.ollama_allow_remote,
        ),
    ]


def _load_keys(keys: KeyStore) -> None:
    """Register every stored key with the log redactor at startup. A refused or damaged key file
    doesn't stop the runner: the keys routes report it with the fix-it message."""
    try:
        keys.load()
    except ReviewerError as error:
        logger.warning("API keys not loaded", extra={"error": error.code})


def _job_manager(settings: Settings, on_success: SuccessHook) -> JobManager:
    """Review jobs (#25). Ids are 128 random bits (threat T9); the store is bounded (threat T4).
    Each succeeded review is handed to `on_success`, the review history (#27)."""
    return JobManager(
        clock=lambda: datetime.now(UTC),
        new_id=lambda: secrets.token_hex(16),
        max_running=settings.review_jobs_max_running,
        max_stored=settings.review_jobs_max_stored,
        ttl=settings.review_jobs_ttl,
        cancel_wait=settings.review_jobs_cancel_wait_seconds,
        on_success=on_success,
    )


def create_app(
    settings: Settings | None = None,
    snapshot_source: snapshots.SnapshotSource | None = None,
    providers: list[LLMProvider] | None = None,
    archive_source: ArchiveSource | None = None,
    head_source: history.HeadSource | None = None,
) -> FastAPI:
    """Build the app. Tests pass their own settings and dependencies."""
    quiet_http_loggers()
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # The cache's asyncio locks belong to the running loop, so it's built here, not above.
        packets = PacketStore(settings.packets_dir, ttl=settings.retention_ttl)
        app.state.checkouts = CheckoutCache(
            settings.cache_dir,
            archive_source or GitHubArchiveSource(GhCliTokenProvider()),
            max_bytes=settings.checkout_cache_max_bytes,
            ttl=settings.retention_ttl,
            also_retain=packets.remove_expired_if_due,
        )
        app.state.packets = packets
        # Deep reviews run one at a time (threat T7), and working copies a hard kill left behind
        # are removed before the first one starts (threat T6).
        app.state.deep_reviews = asyncio.Semaphore(settings.deep_review_max_concurrent)
        await asyncio.to_thread(
            sweep_stale_trees, settings.worktrees_dir, older_than=STARTUP_STALE_SECONDS
        )
        _load_keys(app.state.keys)
        # Saved reviews (#27). Opening never raises: an unusable database leaves history
        # unavailable (503 on /api/history) and reviews still run, unsaved.
        review_history = ReviewHistory(
            settings.history_path, max_reviews=settings.history_max_reviews
        )
        await review_history.open()
        app.state.history = review_history
        # Its asyncio primitives belong to the running loop too. On exit every job is cancelled
        # and awaited, so no CLI tree or working copy outlives the runner (threat T5).
        app.state.review_jobs = _job_manager(settings, review_history.save)
        try:
            yield
        finally:
            await app.state.review_jobs.shutdown()

    # ReviewerApi puts a review id on every request and on every log line written while handling it.
    app = ReviewerApi(title="PR Evidence Reviewer", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    # Built before the providers, so the hosted-provider adapters (#22) can read keys from it.
    app.state.keys = KeyStore(settings.data_dir)
    app.state.snapshot_source = snapshot_source or GitHubClient(GhCliTokenProvider())
    app.state.head_source = head_source or history.head_source_for(app.state.snapshot_source)
    app.state.providers = providers if providers is not None else _default_providers(settings)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    install_security_headers(app)
    keys_api.install_no_store(app, (keys_api.KEYS_PATH, reviews.REVIEWS_PATH, history.HISTORY_PATH))
    install_error_handlers(app)
    app.include_router(_health_router())
    app.include_router(snapshots.router)
    app.include_router(claims.router)
    app.include_router(verdicts.router)
    app.include_router(reviews.router)
    app.include_router(history.router)
    app.include_router(providers_api.router)
    app.include_router(keys_api.router)
    mount_web_ui(app, settings.web_dist)
    return app
