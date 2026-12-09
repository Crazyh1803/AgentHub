"""Project links name the project's uid, never its id.

SQLite may give a deleted project's id to the next new one; a uid is never
reused. So a page left open can't act on a project that took its id, every
project link is /projects/<uid>/..., and this middleware turns the uid back
into the id the routes take. An id in the path is refused (404).
"""

import re
from contextlib import closing

UID = re.compile(r"[0-9a-f]{32}")
PATH = re.compile(r"/projects/([^/]+)(/.*)?")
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
                    project_id = self._id_for(segment)
                    if project_id is None:
                        return await _not_found(send)
                    path = f"/projects/{project_id}{rest}"
                    scope = dict(scope, path=path, raw_path=path.encode())
                elif _reads_as_int(segment):
                    return await _not_found(send)
        await self.app(scope, receive, send)

    def _id_for(self, uid: str) -> int | None:
        from app.db import connect
        with closing(connect(self.db_path())) as conn:
            row = conn.execute("SELECT id FROM projects WHERE uid = ?", (uid,)).fetchone()
        return row["id"] if row else None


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
