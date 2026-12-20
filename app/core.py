"""What every part of the web app shares (RV15): settings, the page
templates, the agents and tools with their health, and the checks a run
passes before it starts.

The route modules (app/main.py, app/routes/) read these as `core.settings`,
`core.tools` and so on, never `from app.core import settings`: Settings and
Recheck swap them for new ones, and every reader must see the new one.
"""

import copy
import dataclasses
import threading
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.templating import Jinja2Templates

from app import gdrive, instance, pipeline, plans, uid_paths
from app.adapters import load_adapters
from app.assets import scan_project
from app.db import connect
from app.projects import get_project
from app.runs import project_is_busy
from app.settings import ROOT, load_settings
from app.tools import load_tools, timeout_s

WEB_DIR = ROOT / "web"
CAPABILITIES_FILE = ROOT / "config" / "capabilities.yaml"

settings = load_settings()
if instance.is_desktop():     # closing its window stops the hub (app/desktop.py)
    settings = dataclasses.replace(settings, close_with_browser=False)
templates = Jinja2Templates(directory=WEB_DIR / "templates")
adapters = load_adapters()
health: dict[str, bool] = {}    # adapter name -> available; filled at startup
tools = load_tools(CAPABILITIES_FILE)   # v0.3: programs the hub runs itself (app/tools/)
tool_health: dict[str, bool] = {}   # tool name -> available; filled at startup


WATCH_ONLY_ERROR = "This project is watch-only: make it a hub project first (on its page)."
PROJECT_GONE = "that project is gone (deleted or moved)."


_drive = None


def drive() -> gdrive.Drive:
    """The hub's Drive helper; one per process, so a sign-in's state survives
    until Google sends the browser back."""
    global _drive
    data_dir = settings.db_path.parent / "gdrive"
    if _drive is None or _drive.data_dir != data_dir:
        _drive = gdrive.Drive(data_dir, gdrive.folder_name())
    return _drive


# Starting a run, plan or pipeline, and claiming a project for a Git panel
# action, happen under this lock: each checks busy() and starts (or claims)
# before the next may check (GH1). Held only for that quick step, never
# through a run or a git command, so async routes never wait long on it.
admission = threading.Lock()
claimed: set[int] = set()         # project ids held by a Git panel action or a removal
BUSY_ERROR = "This project already has a run in progress. Wait for it to finish."


def busy(conn, project_id: int) -> bool:
    """A run in progress, a pipeline or plan between two of its steps, or a
    Git panel action (it may be moving the branch) or a removal; always,
    once the hub has agreed to stop (/hub/quit)."""
    return (instance.quitting.is_set() or project_is_busy(conn, project_id) or pipeline.is_active(project_id)
            or plans.is_active(project_id) or project_id in claimed)


def still_there(conn, project) -> None:
    """At run admission: the project read earlier still exists and is the
    same one: same uid (SQLite may give a removed project's id to a new one;
    a uid is never reused) and folder. Otherwise 404, never a run in the
    wrong place."""
    now = get_project(conn, project["id"])
    if now is None or now["uid"] is None or (now["uid"], now["path"]) != (project["uid"], project["path"]):
        raise HTTPException(status_code=404, detail="Project not found")


def project_or_404(conn, project_id: int):
    project = get_project(conn, project_id)
    asked = uid_paths.asked_uid.get()
    if project is None or (asked is not None and project["uid"] != asked):
        raise HTTPException(status_code=404, detail="Project not found")    # gone, or its id reused
    return project


def tool_for_run(name: str):
    """A copy of the tool with its time limit, so a run's settings never leak."""
    tool = copy.copy(tools[name])
    tool.run_timeout_s = timeout_s(name, CAPABILITIES_FILE)
    return tool


def rescan(project_id: int, folder: Path) -> None:
    with closing(connect(settings.db_path)) as conn:
        if folder.is_dir():
            scan_project(conn, project_id, folder)


def htmx(request: Request) -> bool:
    """A request from the hub's own page (htmx), not a cross-site form."""
    return request.headers.get("HX-Request") == "true"
