"""One error envelope for every API failure: {"error": {"code": ..., "message": ...}}."""

import logging
import re
from collections.abc import Iterable, Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from pr_evidence_reviewer.api.web import SECURITY_HEADERS
from pr_evidence_reviewer.errors import ReviewerError

logger = logging.getLogger(__name__)

UNEXPECTED_FIELD = "unexpected field"
# A loc part that could be a declared field name. Anything else (an unknown key in the body, which
# could be a pasted API key) is never echoed.
_FIELD_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


def _envelope(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorResponse(error=ErrorDetail(code=code, message=message))
    return JSONResponse(status_code=status, content=body.model_dump())


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ReviewerError)
    async def reviewer_error(_: Request, error: ReviewerError) -> JSONResponse:
        return _envelope(error.http_status, error.code, error.message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, error: RequestValidationError) -> JSONResponse:
        # Never log `error`, its `.body` or its `.errors()`: they hold the raw input, which may be an
        # API key that isn't registered with the redactor yet (threat T5). Only field names go out.
        fields = _field_names(error.errors())
        return _envelope(422, "invalid_request", f"Check these fields: {', '.join(fields)}.")

    @app.exception_handler(Exception)
    async def unexpected_error(_: Request, error: Exception) -> JSONResponse:
        logger.exception("Unhandled error", exc_info=error)
        response = _envelope(
            500, "internal_error", "Something went wrong in the reviewer. Try again."
        )
        # This response skips the app's middleware, so it sets the security headers itself, and
        # no-store keeps any page (such as /api/keys) from caching it.
        response.headers.update(SECURITY_HEADERS)
        response.headers["Cache-Control"] = "no-store"
        return response


def _field_names(errors: Iterable[Mapping[str, Any]]) -> list[str]:
    """The fields named in validation errors, without the "body"/"query" prefix. A field the model
    doesn't declare (`extra_forbidden`), or any name that couldn't be a field, shows as
    "unexpected field": an unknown name in the body is user input and is never echoed."""
    names: set[str] = set()
    for item in errors:
        parts = [str(part) for part in item["loc"][1:]]
        names.add(_field_name(parts, extra=item["type"] == "extra_forbidden"))
    return sorted(names)


def _field_name(parts: list[str], *, extra: bool) -> str:
    declared = parts[:-1] if extra else parts
    if not all(part.isdigit() or _FIELD_NAME.fullmatch(part) for part in declared):
        return UNEXPECTED_FIELD
    if extra:
        return ".".join([*declared, UNEXPECTED_FIELD]) if declared else UNEXPECTED_FIELD
    return ".".join(parts)
