"""Route guards for settings: who may read them, and who may change them.

`require_local_peer` (reads) refuses any peer that isn't a loopback address. `require_local_write`
(every settings write, here and in #31) adds two checks a cross-site page can't pass:
1. `X-Requested-With: prev` must be sent. A page on another origin can't add a custom header without a
   CORS preflight, and the runner has no CORS, so the preflight fails.
2. `Origin`, when sent, must exactly equal one of the runner's own origins, built once from Settings
   (`http://<allowed host>:<port>`), never from the request's Host header. `Origin: null` is refused.
   A missing Origin is allowed (curl, scripts): browsers always send one on PUT and DELETE.

The peer is `request.client.host` as the server saw it. `prev serve` runs uvicorn with
`proxy_headers=False`, so `X-Forwarded-For` can't rewrite it. A missing or non-IP peer is refused.
Every refusal is a `CrossSiteRequestError` → 403 with the guarded area's fixed message (`CROSS_SITE`
for keys, `REVIEWS_CROSS_SITE` for review jobs, `HISTORY_CROSS_SITE` for saved reviews), and the
request is never quoted.
"""

import ipaddress
from collections.abc import Callable
from functools import cache

from fastapi import Request

from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.errors import CrossSiteRequestError

CROSS_SITE = (
    "Keys can only be changed from the reviewer's own page on this computer. Open the reviewer at "
    "its address and try again."
)
REVIEWS_CROSS_SITE = (
    "Reviews can only be started, checked or cancelled from the reviewer's own page on this "
    "computer. Open the reviewer at its address and try again."
)
HISTORY_CROSS_SITE = (
    "Saved reviews can only be viewed or deleted from the reviewer's own page on this computer. "
    "Open the reviewer at its address and try again."
)
WRITE_HEADER = "X-Requested-With"
WRITE_HEADER_VALUE = "prev"


Guard = Callable[[Request], None]


def local_peer_guard(message: str) -> Guard:
    """A guard that refuses, with `message`, a request whose peer isn't a loopback address."""

    def require_peer(request: Request) -> None:
        if not _peer_is_loopback(request):
            raise CrossSiteRequestError(message)

    return require_peer


def local_write_guard(message: str) -> Guard:
    """A guard that refuses, with `message`, a write unless it came from the runner's own page, or
    a tool, on this computer."""
    require_peer = local_peer_guard(message)

    def require_write(request: Request) -> None:
        require_peer(request)
        if request.headers.get(WRITE_HEADER) != WRITE_HEADER_VALUE:
            raise CrossSiteRequestError(message)
        origin = request.headers.get("origin")
        if origin is not None and origin.lower() not in _own_origins(request):
            raise CrossSiteRequestError(message)

    return require_write


require_local_peer = local_peer_guard(CROSS_SITE)
require_local_write = local_write_guard(CROSS_SITE)
require_reviews_peer = local_peer_guard(REVIEWS_CROSS_SITE)
require_reviews_write = local_write_guard(REVIEWS_CROSS_SITE)
require_history_peer = local_peer_guard(HISTORY_CROSS_SITE)
require_history_write = local_write_guard(HISTORY_CROSS_SITE)


def expected_origins(settings: Settings) -> frozenset[str]:
    """The runner's own page origins, lowercase: one per allowed host, on the runner's port."""
    return _origins_for(tuple(settings.allowed_hosts), settings.port)


@cache
def _origins_for(hosts: tuple[str, ...], port: int) -> frozenset[str]:
    return frozenset(f"http://{host}:{port}".lower() for host in hosts)


def _own_origins(request: Request) -> frozenset[str]:
    settings = getattr(request.app.state, "settings", None)
    if not isinstance(settings, Settings):
        return frozenset()
    return expected_origins(settings)


def _peer_is_loopback(request: Request) -> bool:
    host = request.client.host if request.client else None
    if host is None:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback
