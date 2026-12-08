"""Watch-only projects (W5, Dan 2026-12-08).

A folder Dan wants on the workbench board without making it a hub project:
a projects row with `watch_only = 1`. The hub writes nothing into the folder
(no project.yaml, decisions.md, notes/ or git init), runs no agent or tool
there and never deletes it. The board's own actions (bucket, notes,
check-ins, open in) work as for any project. **Make it a hub project** runs
the ordinary import on the folder and keeps the row's board fields.

Deleting this module removes adding and adopting watched folders; the
middleware line in main.py goes with it.
"""

import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.projects import ProjectError, import_project, list_projects

# The project actions a watch-only project allows: the board's, and removing it.
ALLOWED = {"bucket", "note", "cadence", "checked", "open", "pin", "delete", "adopt"}
# Its only sub-page: the card's folder line. Never Play (a cloned repo's page
# on the hub's own address could act on the hub), the Git panel or assets.
ALLOWED_GET = {"health"}
PREFIX = "/projects/{project_id}/"      # the routes the guard looks at
REFUSED = (b"This project is watch-only: the hub does not change its folder. "
           b"Use Make it a hub project on its page first.")


def is_watch_only(project) -> bool:
    return bool(project is not None and project["watch_only"])


def add(conn: sqlite3.Connection, folder_text: str, name: str, project_type: str,
        bucket: str = "parked") -> int:
    """Watch a folder that is not a project yet. Returns the new project id."""
    folder = Path(folder_text.strip().strip('"')).expanduser()
    if not folder.is_absolute() or not folder.is_dir():
        raise ProjectError(f"There is no folder at {folder}.")
    folder = folder.resolve()
    name = " ".join((name or folder.name).split())
    if not 0 < len(name) <= 63 or not name.isprintable():
        raise ProjectError("Give it a name of 63 characters at most.")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")     # the checks and the insert as one step
    try:
        _refuse_duplicates(conn, folder, name)
        cursor = conn.execute(
            "INSERT INTO projects (name, type, status, path, created_at, uid, watch_only) "
            "VALUES (?, ?, ?, ?, ?, ?, 1)",
            (name, project_type, bucket, str(folder), now, uuid.uuid4().hex))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        raise ProjectError("That folder or name was just taken. Look again.")
    except BaseException:
        conn.rollback()
        raise
    return cursor.lastrowid


def _refuse_duplicates(conn: sqlite3.Connection, folder: Path, name: str) -> None:
    for row in list_projects(conn):
        if Path(row["path"]).resolve() == folder:
            raise ProjectError(f"That folder is already the project '{row['name']}'.")
        if row["name"].lower() == name.lower():
            raise ProjectError(f"There is already a project named '{name}'.")


def adopt(conn: sqlite3.Connection, project_id: int, project_type: dict) -> int:
    """Make a watched folder a hub project: the ordinary import adds what is
    missing and commits only that, and the same row (id, uid, card) becomes
    a hub project in the same step. Returns the project id. On failure the
    files the hub added are removed and the row stays watched."""
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if not is_watch_only(row):
        raise ProjectError("That project is already a hub project.")
    import_project(conn, project_type, row["path"], row["name"], adopt_id=project_id)
    return project_id


class Guard:
    """ASGI middleware: refuse any POST to a watch-only project's actions
    other than ALLOWED, and any GET of its sub-pages other than ALLOWED_GET,
    so no route can write into its folder, or serve its files, by mistake.

    The request is matched against the app's own routes and the project id
    is read with the validator FastAPI uses, so "+5", " 5" or "5.0" are the
    project FastAPI would hand the route, never a way around the check."""

    def __init__(self, app, db_path, routes):
        self.app = app
        self.db_path = db_path          # a callable: the hub's current database
        self.routes = routes            # a callable: the app's routes

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path", "").startswith("/projects/"):
            found = self._project_action(scope)
            if found is not None:
                project_id, action = found
                allowed = {"POST": ALLOWED, "GET": ALLOWED_GET, "HEAD": ALLOWED_GET}.get(scope["method"], set())
                if action not in allowed and self._watched(project_id):
                    await send({"type": "http.response.start", "status": 409,
                                "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
                    await send({"type": "http.response.body", "body": REFUSED})
                    return
        await self.app(scope, receive, send)

    def _project_action(self, scope) -> tuple[int, str] | None:
        """(project id, action) for a route under /projects/{project_id}/, or None."""
        from pydantic import TypeAdapter, ValidationError
        from starlette.routing import Match
        for route in self.routes():
            path = getattr(route, "path", "")
            if not path.startswith(PREFIX):
                continue
            match, child = route.matches(scope)
            if match != Match.FULL:
                continue
            try:
                project_id = TypeAdapter(int).validate_python(child["path_params"]["project_id"])
            except (ValidationError, KeyError):
                return None         # FastAPI will refuse it too
            return project_id, path[len(PREFIX):].split("/", 1)[0]
        return None

    def _watched(self, project_id: int) -> bool:
        from contextlib import closing
        from app.db import connect
        with closing(connect(self.db_path())) as conn:
            row = conn.execute("SELECT watch_only FROM projects WHERE id = ?", (project_id,)).fetchone()
        return bool(row and row["watch_only"])
