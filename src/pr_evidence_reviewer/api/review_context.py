"""Gives every API request a review id: taken from a valid `X-Review-Id` header or newly made.

The id is set for the whole request, so every log line written while handling it carries the id,
and it's returned in the `X-Review-Id` response header. The web UI sends one id for all the requests
that make up one review.
"""

from typing import override

from fastapi import FastAPI
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pr_evidence_reviewer.observability.context import (
    is_valid_review_id,
    new_review_id,
    review_context,
)

REVIEW_ID_HEADER = "X-Review-Id"
_HEADER_KEY = REVIEW_ID_HEADER.lower().encode("latin-1")


class ReviewIdMiddleware:
    """Pure ASGI middleware, so the id stays in the request's own context (no extra task)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        review_id = _incoming_review_id(scope) or new_review_id()

        async def send_with_review_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REVIEW_ID_HEADER] = review_id
            await send(message)

        with review_context(review_id):
            await self.app(scope, receive, send_with_review_id)


def _incoming_review_id(scope: Scope) -> str | None:
    """The first X-Review-Id header if it's valid. An invalid value is dropped, never echoed."""
    for name, value in scope.get("headers", []):
        if name.lower() == _HEADER_KEY:
            candidate = value.decode("latin-1")
            return candidate if is_valid_review_id(candidate) else None
    return None


class ReviewerApi(FastAPI):
    """FastAPI with the review id middleware outermost.

    `add_middleware` would place it inside Starlette's server-error layer, so the app's "Unhandled
    error" log line and the 500 response would lose the id. Wrapping the built stack keeps it on both.

    Starlette re-raises the error after sending the 500, and uvicorn then writes its own "Exception in
    ASGI application" line. That happens after this middleware has exited, so that one line has a
    null review_id; the app's "Unhandled error" line just before it carries the id and the same
    traceback. It isn't caught here, because logging it again would duplicate the traceback.
    """

    @override
    def build_middleware_stack(self) -> ASGIApp:
        return ReviewIdMiddleware(super().build_middleware_stack())
