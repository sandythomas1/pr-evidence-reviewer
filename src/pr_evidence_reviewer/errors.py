"""Errors the runner reports to the user.

Each error carries a stable `code` for the API envelope and a message written for the person using the
tool. Messages must never contain a token, key, or other secret.
"""


class ReviewerError(Exception):
    """Base class for errors that are safe to show to the user."""

    code = "internal_error"
    http_status = 500

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class InvalidPullRequestUrlError(ReviewerError):
    code = "invalid_pr_url"
    http_status = 422


class GitHubAuthError(ReviewerError):
    code = "github_auth"
    http_status = 401


class GitHubNotFoundError(ReviewerError):
    code = "github_not_found"
    http_status = 404


class GitHubRateLimitedError(ReviewerError):
    code = "github_rate_limited"
    http_status = 429


class GitHubUnavailableError(ReviewerError):
    code = "github_unavailable"
    http_status = 502


class CheckoutUnavailableError(ReviewerError):
    """The repository at the head commit couldn't be read. A review degrades to the diff and CI.

    Raised with fixed messages and `from None`: a download URL can carry a short-lived token, so no
    transport error, URL or response text is ever chained or quoted (threat T3).
    """

    code = "checkout_unavailable"
    http_status = 502


class RepositoryTooLargeError(ReviewerError):
    """The repository at the head commit is over a size limit, so it isn't read in full."""

    code = "repository_too_large"
    http_status = 413


class ClaimsOutOfDateError(ReviewerError):
    """The claims sent for checking no longer match the pull request's current text."""

    code = "claims_out_of_date"
    http_status = 409


class ProviderUnavailableError(ReviewerError):
    """The model provider isn't installed, isn't signed in, or can't be started."""

    code = "llm_unavailable"
    http_status = 503


class ProviderTimeoutError(ReviewerError):
    code = "llm_timeout"
    http_status = 504


class ProviderInvalidOutputError(ReviewerError):
    """The model's reply didn't match the schema. Never turned into a partial result."""

    code = "llm_invalid_output"
    http_status = 502


class ProviderFailedError(ReviewerError):
    code = "llm_failed"
    http_status = 502


class UnknownProviderError(ReviewerError):
    """The request named a model provider this runner doesn't offer."""

    code = "unknown_provider"
    http_status = 422


class DeepReviewUnsupportedError(ReviewerError):
    """Deep review was asked of a provider that can't explore a repository read-only. It's refused,
    never quietly run as a standard review."""

    code = "deep_review_unsupported"
    http_status = 422


class DeepReviewBusyError(ReviewerError):
    """Another deep review is running. Deep reviews don't queue: each holds a working copy and an
    agent process, so the runner does one at a time (threat T7)."""

    code = "deep_review_busy"
    http_status = 429


class KeyStoreUnsafeError(ReviewerError):
    """The API key file could be read or changed by someone else, or isn't a plain file, so it's
    refused. The message says how to fix it and never quotes the file's contents."""

    code = "key_store_unsafe"
    http_status = 409


class KeyStoreCorruptError(ReviewerError):
    """The API key file isn't one this runner can read (damaged, or from a newer version)."""

    code = "key_store_corrupt"
    http_status = 409


class KeyStoreUnwritableError(ReviewerError):
    code = "key_store_unwritable"
    http_status = 500


class InvalidApiKeyError(ReviewerError):
    """The key sent doesn't look like an API key. The message states the rule, never the value."""

    code = "invalid_api_key"
    http_status = 422


class CrossSiteRequestError(ReviewerError):
    """A settings write that didn't come from the runner's own page on this computer."""

    code = "cross_site_refused"
    http_status = 403


class ReviewNotFoundError(ReviewerError):
    """A review job id that is unknown, malformed or expired. All three read the same (threat T9)."""

    code = "review_not_found"
    http_status = 404

    def __init__(self, message: str = "That review wasn't found. It may have expired.") -> None:
        super().__init__(message)


class ReviewJobsFullError(ReviewerError):
    """Every stored review is still queued or running, so a new one can't be added (threat T4)."""

    code = "review_jobs_full"
    http_status = 429

    def __init__(
        self,
        message: str = (
            "Too many reviews are waiting. Wait for one to finish, or cancel one, then try again."
        ),
    ) -> None:
        super().__init__(message)


class ReviewInProgressError(ReviewerError):
    """A review of the same pull request is already queued or running. Carries that review's id."""

    code = "review_in_progress"
    http_status = 409

    def __init__(
        self,
        job_id: str,
        message: str = (
            "This pull request is already being reviewed. Open that review, or cancel it and "
            "start again."
        ),
    ) -> None:
        super().__init__(message)
        self.job_id = job_id


class SavedReviewNotFoundError(ReviewerError):
    """A saved review id that is unknown, malformed, or whose stored row doesn't validate. All three
    read the same."""

    code = "saved_review_not_found"
    http_status = 404

    def __init__(
        self, message: str = "That saved review wasn't found. It may have been deleted."
    ) -> None:
        super().__init__(message)


HISTORY_TOO_NEW = (
    "Saved reviews can't be shown because a newer version of the reviewer saved them. Update the "
    "reviewer to see them. You can still run new reviews, but they won't be saved until you update."
)
HISTORY_UNAVAILABLE = "Saved reviews can't be shown right now. You can still run new reviews, but they won't be saved."


class HistoryUnavailableError(ReviewerError):
    """The review history can't be used (a newer database, an unsafe file, or a database error).
    New reviews still run; they just aren't saved."""

    code = "history_unavailable"
    http_status = 503

    def __init__(self, *, too_new: bool = False) -> None:
        super().__init__(HISTORY_TOO_NEW if too_new else HISTORY_UNAVAILABLE)
