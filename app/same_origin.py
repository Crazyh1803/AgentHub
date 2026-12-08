"""Refuses state-changing requests sent by another site (PA2).

The hub has no login, so any page open in the same browser could submit a
form to it. A browser says where a request came from in `Origin` (or, on
older paths, `Sec-Fetch-Site`). A POST, PUT, PATCH or DELETE is let through
only when that origin is the hub itself: the request's own Host, or the
`hub_url` address (Tailscale). Requests with neither header come from
programs, not pages (the desktop window's quit, scripts, tests), and pass.
Delete this file and its line in main.py to remove the check.
"""

from typing import Callable
from urllib.parse import urlsplit

UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
REFUSED = b"Refused: this request came from another site."


class SameOrigin:
    """ASGI middleware. `allowed_hosts()` gives extra `host[:port]` values to
    accept, read at each request (the `hub_url` setting's host)."""

    def __init__(self, app, allowed_hosts: Callable[[], set[str]] = set):
        self.app = app
        self.allowed_hosts = allowed_hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in UNSAFE or self._same(scope):
            return await self.app(scope, receive, send)
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
        await send({"type": "http.response.body", "body": REFUSED})

    def _same(self, scope) -> bool:
        headers = {name.decode("latin-1").lower(): value.decode("latin-1")
                   for name, value in scope.get("headers", [])}
        origin = headers.get("origin")
        if origin is None:
            return headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none")
        if origin == "null":                        # a sandboxed page or a file:// page
            return False
        host = urlsplit(origin).netloc.lower()
        return host in {headers.get("host", "").lower(), *self.allowed_hosts()}


def host_of(url: str) -> set[str]:
    """`{host[:port]}` of an address, or an empty set when there is none."""
    netloc = urlsplit(url).netloc.lower() if url else ""
    return {netloc} if netloc else set()
