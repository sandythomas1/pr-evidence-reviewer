"""Reads a GitHub token from the gh CLI when it's needed. The token is never stored or logged, and
it's registered for redaction so no log line can show it."""

import shutil
import subprocess
from collections.abc import Callable
from typing import Protocol

from pr_evidence_reviewer.errors import GitHubAuthError
from pr_evidence_reviewer.observability.redaction import MIN_SECRET_LENGTH, register_secret

GH_TIMEOUT_SECONDS = 10
SIGN_IN_HINT = "Run `gh auth login` in a terminal, then try again."


class TokenProvider(Protocol):
    def __call__(self) -> str: ...


Runner = Callable[..., subprocess.CompletedProcess[str]]


class GhCliTokenProvider:
    """Calls `gh auth token --hostname github.com` for each request that needs a token."""

    def __init__(
        self,
        which: Callable[[str], str | None] = shutil.which,
        run: Runner = subprocess.run,
        register: Callable[[str], None] = register_secret,
    ):
        self._which = which
        self._run = run
        self._register = register

    def __call__(self) -> str:
        gh = self._which("gh")
        if gh is None:
            raise GitHubAuthError(
                "The GitHub CLI (gh) isn't installed. Install it from https://cli.github.com, "
                f"then sign in. {SIGN_IN_HINT}"
            )
        try:
            result = self._run(
                [gh, "auth", "token", "--hostname", "github.com"],
                capture_output=True,
                text=True,
                timeout=GH_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise GitHubAuthError(
                f"Couldn't read your GitHub sign-in from gh. {SIGN_IN_HINT}"
            ) from error

        token = result.stdout.strip()
        # A real gh token is 40+ characters; anything too short to mask can't be one.
        if result.returncode != 0 or len(token) < MIN_SECRET_LENGTH:
            raise GitHubAuthError(f"You're not signed in to GitHub in gh. {SIGN_IN_HINT}")
        self._register(token)
        return token
