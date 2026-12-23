"""What every part of the web app shares (RV15): settings, the page
templates and the page frame (header, sidebar, disk warning), the agents and
tools with their health, usage readings, and the checks a run passes before
it starts. Starting runs is app/engine.py's.

The route modules (app/main.py, app/routes/) read these as `core.settings`,
`core.tools` and so on, never `from app.core import settings`: Settings and
Recheck swap them for new ones, and every reader must see the new one.
"""

import copy
import dataclasses
import importlib
import importlib.util
import threading
import time
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app import autoclose, backup, gdrive, hub_project, hub_tests, install as installer_cli, instance, pipeline, plans, quality, reports, toolfinder, uid_paths, workbench
from app.adapters import load_adapters
from app.assets import scan_project
from app.db import connect
from app.projects import get_project, load_types, sidebar_projects
from app.runs import any_run_in_progress, project_is_busy
from app.settings import load_settings, ROOT
from app.tools import load_tools, timeout_s
from app.usage import read_usage, write_usage

WEB_DIR = ROOT / "web"


def optional(name: str):
    """RV18: a module that may be deleted (social, the phone): the module, or
    None when its file, or its package's, is gone. A module that is there but
    fails to import still raises."""
    try:
        found = importlib.util.find_spec(name)
    except ModuleNotFoundError as exc:      # its package is gone
        if exc.name and name.startswith(exc.name):
            return None
        raise
    return importlib.import_module(name) if found is not None else None

CAPABILITIES_FILE = ROOT / "config" / "capabilities.yaml"

settings = load_settings()
if instance.is_desktop():     # closing its window stops the hub (app/desktop.py)
    settings = dataclasses.replace(settings, close_with_browser=False)
templates = Jinja2Templates(directory=WEB_DIR / "templates")
adapters = load_adapters()
health: dict[str, bool] = {}    # adapter name -> available; filled at startup
logged_out: dict[str, str] = {}     # adapter name -> how to log in, if that is why it is down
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
THEMES_DIR = ROOT / "themes"
TYPES_DIR = ROOT / "types"
ROUTING_FILE = ROOT / "config" / "routing.yaml"
QUALITY_FILE = quality.CONFIG_FILE      # v0.4 step 6b
REPORTS_FILE = reports.CONFIG_FILE      # R1
THREAD_RUNS = 3     # how many earlier runs a follow-up's brief includes



# Added to CSS and JS links, so a restarted hub never runs on cached files.
ASSET_VERSION = str(int(time.time()))
USAGE_MAX_AGE_S = 60            # how often the usage panel re-reads the CLI logs
_usage = {"at": None, "readings": {}}
_usage_lock = threading.Lock()


def current_usage(force: bool = False) -> dict:
    """The latest usage readings, re-read when older than USAGE_MAX_AGE_S.
    Also written to <data folder>/usage/<agent>.json."""
    with _usage_lock:
        stale = _usage["at"] is None or time.monotonic() - _usage["at"] > USAGE_MAX_AGE_S
        if force or stale:
            readings = read_usage(CAPABILITIES_FILE)
            write_usage(readings, settings.db_path.parent / "usage")
            _usage.update(at=time.monotonic(), readings=readings)
        return _usage["readings"]


def hub_why_not(project) -> str | None:
    """Hub Maintenance (M3): runs start only while its folder is still the
    hub's own worktree on hub/maintenance. None for every other project."""
    if project["type"] != hub_project.TYPE:
        return None
    return hub_project.why_not(Path(project["path"]))
IDEAS_TYPE = "ideas"
QWEN_DOWN_ERROR = ("Qwen isn't available: Ollama isn't running, or its model isn't installed "
                   "(README, \"What you need\", says how to create it). Fix that and press Recheck, "
                   "or use Give to agent (uses tokens).")
SKETCHBOOK_TYPE = "sketchbook"



# RV12: how much of a long list or text a page shows at first.
ROWS_PAGE = 50


def themes() -> list[str]:
    return sorted(path.stem for path in THEMES_DIR.glob("*.css"))


def page(request: Request, template: str, context: dict) -> HTMLResponse:
    context["disk_low"] = disk_low()
    context["theme"] = settings.default_theme
    context["backup_problem"] = backup.problem()
    context["asset_version"] = ASSET_VERSION
    context["themes"] = themes()
    context["close_with_browser"] = settings.close_with_browser
    context["desktop"] = instance.is_desktop()
    context["health"] = health
    context["logged_out"] = logged_out
    context["tool_health"] = tool_health
    context["quality_positions"] = quality.POSITIONS
    context["quality_default"] = quality.load(QUALITY_FILE).default
    context |= sidebar_context(context.get("current_project_id"))
    return templates.TemplateResponse(request, template, context)


def sidebar_context(current: int | None) -> dict:
    with closing(connect(settings.db_path)) as conn:
        rows = sidebar_projects(conn)
    return {"sidebar": rows, "bar": workbench.bar(rows, load_types(TYPES_DIR)),
            "current_project_id": current,
            "current_project_uid": next((row["uid"] for row in rows if row["id"] == current), None)}


def inventory_file() -> Path:
    return settings.db_path.parent / "inventory.json"


def disk_folders() -> list[tuple[str, Path]]:
    finder = toolfinder.load_settings()
    return [(label, folder) for label, folder in (("ComfyUI models", finder.comfyui_models),
                                                  ("Hub tools", finder.tools_root)) if folder]


def disk_low() -> str:
    """A header line when free disk where tools go is under min_free_gb."""
    keep = toolfinder.load_settings().min_free_gb
    for label, folder in disk_folders():
        free = installer_cli._free_gb(folder)
        if free is not None and free < keep:
            return f"Disk low: {free:.0f} GB free at {label}, under the {keep:g} GB kept free."
    return ""



def ideas_project(conn):
    return conn.execute("SELECT * FROM projects WHERE type = ? ORDER BY id LIMIT 1",
                        (IDEAS_TYPE,)).fetchone()



def hub_working() -> bool:
    """A run in progress, a plan or pipeline running, or the hub's own tests
    after a Hub Maintenance run (keep-awake, PA7)."""
    with closing(connect(settings.db_path)) as conn:
        running = any_run_in_progress(conn)
    return running or plans.any_active() or pipeline.any_active() or hub_tests.busy()



presence = autoclose.Presence()  # which hub pages are open in the browser


def hub_url() -> str:
    """The `hub_url` setting: read at start, changed by the Settings page.
    Kept in memory, so the same-origin check never reads a half-written file."""
    return settings.hub_url


def idle_after_starts(timeout_s: float) -> bool:
    """With `instance.quitting` set (no new runs): True once every request
    that may be starting one has finished and nothing is running. Also used
    by the desktop window before it closes."""
    return instance.wait_for_posts(timeout_s) and not runs_going()


def runs_going() -> bool:
    """A run, plan or pipeline, or a Git panel action or removal (_claimed)."""
    if claimed or pipeline.any_active() or plans.any_active():
        return True
    with closing(connect(settings.db_path)) as conn:
        return any_run_in_progress(conn)
