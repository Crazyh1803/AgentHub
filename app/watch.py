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

import re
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
PROJECT_ACTION = re.compile(r"^/projects/(\d+)/([^/]+)")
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
    for row in list_projects(conn):
        if Path(row["path"]).resolve() == folder:
            raise ProjectError(f"That folder is already the project '{row['name']}'.")
        if row["name"].lower() == name.lower():
            raise ProjectError(f"There is already a project named '{name}'.")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cursor = conn.execute(
        "INSERT INTO projects (name, type, status, path, created_at, uid, watch_only) "
        "VALUES (?, ?, ?, ?, ?, ?, 1)",
        (name, project_type, bucket, str(folder), now, uuid.uuid4().hex))
    conn.commit()
    return cursor.lastrowid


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
    so no route can write into its folder, or serve its files, by mistake."""

    def __init__(self, app, db_path):
        self.app = app
        self.db_path = db_path          # a callable: the hub's current database

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            match = PROJECT_ACTION.match(scope.get("path", ""))
            allowed = {"POST": ALLOWED, "GET": ALLOWED_GET, "HEAD": ALLOWED_GET}.get(scope["method"], set())
            if match and match.group(2) not in allowed and self._watched(int(match.group(1))):
                await send({"type": "http.response.start", "status": 409,
                            "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
                await send({"type": "http.response.body", "body": REFUSED})
                return
        await self.app(scope, receive, send)

    def _watched(self, project_id: int) -> bool:
        from contextlib import closing
        from app.db import connect
        with closing(connect(self.db_path())) as conn:
            row = conn.execute("SELECT watch_only FROM projects WHERE id = ?", (project_id,)).fetchone()
        return bool(row and row["watch_only"])
