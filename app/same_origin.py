"""Refuses requests from other sites (PA2).

The hub has no login, so two things are checked before any route runs:

- **Host.** Every request must name the hub by a loopback name (any port) or
  by the `hub_url` address's host. A page on another domain that re-points
  its name at 127.0.0.1 (DNS rebinding) sends its own name as Host and is
  refused, for reads too.
- **Origin.** A POST, PUT, PATCH or DELETE sent by a browser must come from
  the hub itself: `http://<Host>` for a loopback Host, or exactly the
  `hub_url` origin. A browser says where a request came from in `Origin` (or, without
  it, `Sec-Fetch-Site`). Requests with neither header come from programs,
  not pages (the desktop window's quit, scripts, tests), and pass.

Delete this file and its lines in main.py to remove the check.
"""

from typing import Callable
from urllib.parse import urlsplit

UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
EXTRA_HOSTS: set[str] = set()       # tests add "testserver"; nothing else should
BAD_HOST = b"Refused: unknown host. Open the hub at 127.0.0.1, or set Settings > Phone address."
CROSS_SITE = b"Refused: this request came from another site."


class SameOrigin:
    """ASGI middleware. `hub_url()` gives the phone address (or ""), read at
    each request."""

    def __init__(self, app, hub_url: Callable[[], str] = str):
        self.app = app
        self.hub_url = hub_url

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {name.decode("latin-1").lower(): value.decode("latin-1")
                   for name, value in scope.get("headers", [])}
        phone = origin_of(self.hub_url())
        host = headers.get("host", "").lower()
        if _hostname(host) not in LOOPBACK | EXTRA_HOSTS | {_hostname(urlsplit(phone).netloc)} - {""}:
            return await _refuse(send, BAD_HOST)
        if scope["method"] in UNSAFE and not _same_origin(headers, host, phone):
            return await _refuse(send, CROSS_SITE)
        await self.app(scope, receive, send)


def origin_of(url: str) -> str:
    """`scheme://host[:port]` of an address, lower case; "" if there is none."""
    try:
        parts = urlsplit(url.strip())
        return f"{parts.scheme}://{parts.netloc}".lower() if parts.scheme and parts.netloc else ""
    except ValueError:
        return ""


def _same_origin(headers: dict, host: str, phone: str) -> bool:
    origin = headers.get("origin")
    if origin is None:
        return headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none")
    own = f"http://{host}" if _hostname(host) in LOOPBACK | EXTRA_HOSTS else ""
    return origin.lower() in {own, phone} - {""}      # "null" never matches


def _hostname(netloc: str) -> str:
    """The host without its port; "[::1]:8000" gives "::1"."""
    try:
        return (urlsplit(f"//{netloc}").hostname or "") if netloc else ""
    except ValueError:
        return ""


async def _refuse(send, body: bytes) -> None:
    await send({"type": "http.response.start", "status": 403,
                "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
    await send({"type": "http.response.body", "body": body})
