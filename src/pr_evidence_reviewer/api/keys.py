"""/api/keys: which hosted providers have an API key, and setting, replacing or removing one.

Only the last four characters of a key ever leave the runner. Reads are for this computer only
(`require_local_peer`); writes must also come from the runner's own page or a local tool
(`require_local_write`). Every response under /api/keys, errors included, is `Cache-Control: no-store`.
The request body is never logged or echoed: a 422 names fields only, and the key is registered with
the log redactor (inside `KeyStore.set`) as soon as it's validated.
"""

from collections.abc import Awaitable, Callable, Sequence

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from pr_evidence_reviewer.api.errors import ErrorResponse
from pr_evidence_reviewer.api.guards import require_local_peer, require_local_write
from pr_evidence_reviewer.keys.store import KeyProvider, KeyStatus, KeyStore

KEYS_PATH = "/api/keys"

router = APIRouter(prefix=KEYS_PATH)

_STORE_ERRORS: dict[int | str, dict[str, object]] = {
    409: {"model": ErrorResponse, "description": "The key file was refused or is damaged."}
}
_WRITE_ERRORS: dict[int | str, dict[str, object]] = {
    **_STORE_ERRORS,
    403: {"model": ErrorResponse, "description": "Not from the reviewer's own page."},
    500: {"model": ErrorResponse, "description": "The key file couldn't be saved."},
}


class KeysResponse(BaseModel):
    keys: list[KeyStatus]


class SetKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    key: SecretStr = Field(description="The API key, as copied from the provider's console.")


def install_no_store(app: FastAPI, prefixes: Sequence[str] = (KEYS_PATH,)) -> None:
    """Keep every response under `prefixes`, errors included, out of browser and proxy caches."""
    paths = tuple(prefixes)

    @app.middleware("http")
    async def no_store(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        if any(_is_under(request.url.path, prefix) for prefix in paths):
            response.headers["Cache-Control"] = "no-store"
        return response


def _is_under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(f"{prefix}/")


def _store(request: Request) -> KeyStore:
    store: KeyStore = request.app.state.keys
    return store


@router.get(
    "",
    response_model=KeysResponse,
    responses=_STORE_ERRORS,
    dependencies=[Depends(require_local_peer)],
)
def list_keys(request: Request) -> KeysResponse:
    """Every provider, in order, with whether a key is set and its last four characters."""
    return KeysResponse(keys=_store(request).statuses())


@router.put(
    "/{provider}",
    response_model=KeyStatus,
    responses=_WRITE_ERRORS,
    dependencies=[Depends(require_local_write)],
)
def set_key(provider: KeyProvider, body: SetKeyRequest, request: Request) -> KeyStatus:
    """Set or replace the provider's key. Send `X-Requested-With: prev`."""
    return _store(request).set(provider, body.key)


@router.delete(
    "/{provider}",
    status_code=204,
    responses=_WRITE_ERRORS,
    dependencies=[Depends(require_local_write)],
)
def remove_key(provider: KeyProvider, request: Request) -> Response:
    """Remove the provider's key. Removing a key that isn't set also succeeds."""
    _store(request).remove(provider)
    return Response(status_code=204)
