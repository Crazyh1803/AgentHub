"""Project links name the project's uid, never its id.

SQLite may give a deleted project's id to the next new one; a uid is never
reused. So a page left open can't act on a project that took its id, every
project link is /projects/<uid>/..., and this middleware turns the uid back
into the id the routes take. An id in the path is refused (404).
"""

import re
from contextlib import closing
from contextvars import ContextVar

import anyio

UID = re.compile(r"[0-9a-f]{32}")
PATH = re.compile(r"/projects/([^/]+)(/.*)?")
# The uid this request's path named. _project_or_404() (app/main.py) checks
# the row it reads still has it: a project deleted and its id given to a new
# one between this lookup and the route is not found, not the new one.
asked_uid: ContextVar[str | None] = ContextVar("asked_uid", default=None)
NOT_FOUND = "Project not found. Links now use the project's uid; open it from the home page.".encode()


class UidPaths:
    """ASGI middleware: rewrite /projects/<uid>[/rest] to /projects/<id>[/rest]
    before routing. A segment FastAPI would read as an int is refused, so an
    old /projects/5 link can't reach a project that took id 5."""

    def __init__(self, app, db_path):
        self.app = app
        self.db_path = db_path          # a callable: the hub's current database

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            match = PATH.fullmatch(scope.get("path", ""))
            if match is not None:
                segment, rest = match.group(1), match.group(2) or ""
                if UID.fullmatch(segment):
                    project_id = await anyio.to_thread.run_sync(self._id_for, segment)   # SQLite may wait
                    if project_id is None:
                        return await _not_found(send)
                    path = f"/projects/{project_id}{rest}"
                    scope = dict(scope, path=path, raw_path=path.encode())
                    token = asked_uid.set(segment)
                    try:
                        return await self.app(scope, receive, _uid_redirects(send, project_id, segment))
                    finally:
                        asked_uid.reset(token)
                if _reads_as_int(segment):
                    return await _not_found(send)
        await self.app(scope, receive, send)

    def _id_for(self, uid: str) -> int | None:
        from app.db import connect
        with closing(connect(self.db_path())) as conn:
            row = conn.execute("SELECT id FROM projects WHERE uid = ?", (uid,)).fetchone()
        return row["id"] if row else None


def _uid_redirects(send, project_id: int, uid: str):
    """A redirect Starlette builds from the rewritten path (a trailing slash
    added or dropped) points at the uid again, not the id."""
    id_path = re.compile(rb"/projects/%d(?=[/?#]|$)" % project_id)

    async def wrapped(message):
        if message["type"] == "http.response.start":
            headers = [(name, id_path.sub(b"/projects/" + uid.encode(), value) if name.lower() == b"location" else value)
                       for name, value in message.get("headers", [])]
            message = dict(message, headers=headers)
        await send(message)
    return wrapped


def _reads_as_int(segment: str) -> bool:
    """True if FastAPI would hand a route this segment as an int ("5", "+5", "5.0")."""
    from pydantic import TypeAdapter, ValidationError
    try:
        TypeAdapter(int).validate_python(segment)
    except ValidationError:
        return False
    return True


async def _not_found(send) -> None:
    await send({"type": "http.response.start", "status": 404,
                "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
    await send({"type": "http.response.body", "body": NOT_FOUND})
