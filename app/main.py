"""FastAPI routes."""

import copy
import inspect
from html import escape
import dataclasses
import functools
import json
import os
import re
import subprocess
import sqlite3
import tempfile
import threading
import time
import urllib.parse
import contextlib
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

import yaml
from fastapi import (
    BackgroundTasks,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import access, autoclose, backup, gdrive, github, gitops, ideas, pulls, launch, publish_record, sketchbook, social_calendar, social_content, social_create, social_post, social_results, social_slots, social_scripts, social_trends, social_schedule, limits, mcp_config, tool_rewrite, outputs, pipeline, planner, play, plans, quality, reports, toolfinder
from app import install as installer_cli, instance, inventory, keep_awake, proposals, research, restart, same_origin
from app import chat, claude_quota, crumbs, discover, events, fixretry, hub_merge, hub_project, hub_report, hub_tests, opener, scanner
from app import diagnostics, log as hub_log, stopping, tokens, uid_paths, value, watch, workbench
from app.phone import bot as phone_bot
from app.phone.commands import Hub as PhoneHub, Project as PhoneProject
try:                    # optional (Android version line in the Play menu)
    from app import android_version
except ImportError:     # pragma: no cover
    android_version = None
from app.adapters.base import RunResult
from app.adapters import check_health, load_adapters, model_choices, run_model, run_timeout_s
from app.assets import UploadError, asset_folder, asset_tree, count_assets, list_assets, save_upload, scan_project
from app.db import TASK_TYPES, NewerDatabase, connect, init_db
from app.heavy_lock import run_with_lock
from app.log import log
from app.packer import OUTPUT_RULES, budget_for, build_brief
from app.projects import (
    ProjectError,
    addable_types,
    create_project,
    delete_project,
    ensure_standing,
    is_standing,
    get_project,
    get_project_by_uid,
    import_project,
    list_projects,
    load_types,
    set_pinned,
    sidebar_projects,
)
from app.router import AUTO, load_routing, pick_agent, pick_tool
from app.runs import (
    LIST_QUERY,
    QUESTIONS,
    add_note,
    answering_run,
    any_run_in_progress,
    commit_paths,
    count_runs,
    create_task,
    execute_run,
    fail_run,
    fail_unfinished_runs,
    followed_by,
    get_run,
    judge,
    list_runs,
    project_is_busy,
    recent_runs,
    retried_as,
    run_in_progress,
    RunError,
    start_run,
    thread_for,
    whole_runs,
)
from app.usage import read_usage, write_usage
from app.settings import (ROOT, SETTINGS_FILE, clean_hub_url, ensure_folders, load_settings,
                          save_close_with_browser, save_hub_url, save_theme)
from app.tools import can_drive, check_tools, help_text, load_tools, reload_recipes, timeout_s, tool_guides
from app.tools import android_build, windows_build

try:                    # optional (T4): without it, Make it ... stays greyed out
    from app import build_targets
except ImportError:     # pragma: no cover
    build_targets = None
from app.tools.base import ParamError, parse_params

WEB_DIR = ROOT / "web"
THEMES_DIR = ROOT / "themes"
TYPES_DIR = ROOT / "types"
CAPABILITIES_FILE = ROOT / "config" / "capabilities.yaml"
BUILD_TARGETS_FILE = ROOT / "config" / "build_targets.yaml"     # T4: Make it ... recipes
ROUTING_FILE = ROOT / "config" / "routing.yaml"
QUALITY_FILE = quality.CONFIG_FILE      # v0.4 step 6b
REPORTS_FILE = reports.CONFIG_FILE      # R1
PLAN_THREAD_RUNS = 2    # an agent step of a plan sees the plan's last two runs
THREAD_RUNS = 3     # how many earlier runs a follow-up's brief includes

settings = load_settings()
if instance.is_desktop():     # closing its window stops the hub (app/desktop.py)
    settings = dataclasses.replace(settings, close_with_browser=False)
templates = Jinja2Templates(directory=WEB_DIR / "templates")
templates.env.filters["asset_tree"] = asset_tree


def local_time(stamp: str | None) -> str:
    """A stored UTC timestamp as this computer's local time, for display.
    The hub runs on the same machine as the browser, so its zone is yours."""
    if not stamp:
        return ""
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return stamp
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")


templates.env.filters["local_time"] = local_time


def short_time(stamp: str | None) -> str:
    """`local_time()` as short as it is clear: "15:14", "Sat 15:14" within the
    last days, else "2026-12-03 15:14"."""
    text = local_time(stamp)
    try:
        moment = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text
    days = (datetime.now().date() - moment.date()).days
    if days == 0:
        return moment.strftime("%H:%M")
    return moment.strftime("%a %H:%M") if 0 < days < 7 else text[:16]


templates.env.filters["short_time"] = short_time


def run_tokens(run) -> str:
    """What an agent's run spent, or why that is unknown; "" for a tool run."""
    if run["finished_at"] is None or run["agent"] not in adapters:
        return ""
    return tokens.describe(run["agent"], run["exit_code"], run["tokens_in"], run["tokens_out"], run["tokens_cached"])


templates.env.filters["short_tokens"] = tokens.short
templates.env.filters["run_tokens"] = run_tokens
templates.env.filters["plan_summary"] = plans.summary
adapters = load_adapters()
health: dict[str, bool] = {}    # adapter name -> available; filled at startup
tools = load_tools(CAPABILITIES_FILE)   # v0.3: programs the hub runs itself (app/tools/)
tool_health: dict[str, bool] = {}   # tool name -> available; filled at startup
presence = autoclose.Presence()  # which hub pages are open in the browser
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


def _reread_usage() -> None:
    current_usage(force=True)


def _hub_why_not(project) -> str | None:
    """Hub Maintenance (M3): runs start only while its folder is still the
    hub's own worktree on hub/maintenance. None for every other project."""
    if project["type"] != hub_project.TYPE:
        return None
    return hub_project.why_not(Path(project["path"]))


def _check_hub_projects(conn) -> None:
    """At startup: say so if Hub Maintenance's folder moved off its branch
    (or was replaced); otherwise refresh its excludes. Never raises."""
    for row in conn.execute("SELECT path FROM projects WHERE type = ?", (hub_project.TYPE,)).fetchall():
        folder = Path(row["path"])
        try:
            why = hub_project.why_not(folder)
            if why is None:
                hub_project.exclude(folder)
                hub_tests.clean_up(folder)       # checkouts of a suite cut off by a stop
        except ProjectError as exc:
            why = str(exc)
        if why:
            log.warning(f"{why}")


def _prepare_standing(project_type: dict, folder: Path) -> None:
    """Before a standing project is added: Hub Maintenance's folder is a
    worktree of the hub's own repo (M3, app/hub_project.py)."""
    if project_type["name"] == hub_project.TYPE:
        hub_project.prepare(folder)


MIGRATION_FAILED = ("The hub did not start, because its database could not be brought up to date ({}). "
                    "Your history is as it was. Free some disk space if it is full and start again, or restore "
                    "a backup (README, Backups).")
start_problem = ""      # why the hub refused to start, in words; "" otherwise


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        async with _running(app):
            yield
    except Exception:
        log.exception("the hub could not start, or failed as it stopped")
        raise
    finally:
        hub_log.stop()      # also after a start that failed


@asynccontextmanager
async def _running(app: FastAPI):
    ensure_folders(settings)
    instance.lock_database(settings.db_path)     # before failing "unfinished" runs
    hub_log.start(settings.db_path)              # it holds the database, so the log is its own
    global start_problem
    try:
        backup.before_start(settings.db_path)    # RV2: before new code changes the database
    except backup.BackupError as exc:
        start_problem = str(exc)                # for the desktop window's message
        instance.unlock_database()
        raise
    with closing(connect(settings.db_path)) as conn:
        try:
            init_db(conn)
        except (NewerDatabase, sqlite3.Error) as exc:       # RV13: a migration is whole or not at all
            start_problem = str(exc) if isinstance(exc, NewerDatabase) else MIGRATION_FAILED.format(exc)
            instance.unlock_database()
            raise
        fail_unfinished_runs(conn)
        # Ideas, Sketchbook and Hub Maintenance always exist (Dan, 2026-12-02; M3).
        for problem in ensure_standing(conn, settings.projects_root, load_types(TYPES_DIR), _prepare_standing):
            log.warning(f"could not create a standing project: {problem}")
        _check_hub_projects(conn)
    log.info(f"started: {instance.code_version() or 'code version unknown'}")      # the checkout this hub started from
    health.update(check_health(adapters, CAPABILITIES_FILE))
    tool_health.update(check_tools(tools))
    threading.Thread(target=toolfinder.warm, daemon=True).start()   # nvidia-smi, off the request path
    threading.Thread(target=_scan_loop, daemon=True).start()         # Tools & disk (G7)
    if settings.close_with_browser:
        watch_browser()
    stop_awake = keep_awake.start(settings.keep_awake, _hub_working)     # PA7
    try:
        stop_phone = phone_bot.start(lambda: hub_url(), hub=phone_hub())   # only with config/telegram.local.yaml (PA4-5)
        stop_crumbs = crumbs.start(settings.db_path)     # breadcrumbs after runs and plans
        # Claude's real quota (app/claude_quota.py): now, after Claude runs and when plans end.
        quota_listener = claude_quota.listener(CAPABILITIES_FILE, _reread_usage)
        events.subscribe(quota_listener)
        hub_tests.start()           # M4a: the hub's tests may run (button only)
        stop_backups = backup.start(settings.db_path)       # RV2: once a day
        stop_calendar = threading.Event()   # SP4: the social projects' weekly runs
        threading.Thread(target=_calendar_loop, args=(stop_calendar,), daemon=True).start()
        claude_quota.in_background(CAPABILITIES_FILE, _reread_usage)
        try:
            yield
        finally:
            events.unsubscribe(quota_listener)
            stop_calendar.set()
            stop_backups()
            hub_tests.stop()        # ends a running suite with everything it started
            stop_crumbs()
            if stop_phone:
                stop_phone()
    finally:            # never left holding sleep off
        if stop_awake:
            stop_awake()
        log.info("stopped")


app = FastAPI(title="Agent Hub", lifespan=lifespan)
app.add_middleware(watch.Guard, db_path=lambda: settings.db_path,   # W5: watched folders stay untouched
                   routes=lambda: app.routes)
app.add_middleware(uid_paths.UidPaths, db_path=lambda: settings.db_path)   # links name the uid; outside the guard
app.add_middleware(instance.CountPosts)     # a quit waits for run starts in flight
app.add_middleware(same_origin.SameOrigin, hub_url=lambda: hub_url())   # no other sites (PA2)
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
app.mount("/themes", StaticFiles(directory=THEMES_DIR), name="themes")


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    """Home: the workbench board, the forms to add a project, then the
    latest runs across all projects."""
    with closing(connect(settings.db_path)) as conn:
        context = (_projects_context(conn) | {"recent": recent_runs(conn)}
                   | _workbench_context(conn))
    return _page(request, "index.html", context)


PARKING_IDEAS = 8       # W2: the newest open ideas, under Ideas in the project bar


def _workbench_context(conn, swap: dict | None = None, error: str | None = None,
                       squirrel_error: str | None = None) -> dict:
    """The board's columns, Workbench and Live; `swap` is a project waiting
    to come onto a full Workbench, shown with the Workbench projects it could
    swap with. Parked and On ice are in the project bar (B1)."""
    cap = workbench.load_cap()
    columns = [c for c in workbench.board(conn, load_types(TYPES_DIR))
               if c["key"] in workbench.ON_BOARD]
    return {"columns": columns, "cap": cap, "buckets": workbench.BUCKETS,
            "on_workbench": len(columns[0]["items"]), "swap": swap, "board_error": error,
            "squirrel_error": squirrel_error, "cadences": workbench.load_cadences()}


def _bar_ideas(conn) -> dict:
    """The Ideas project's newest open ideas, for its card in the project bar."""
    ideas_project = _ideas_project(conn)
    open_ideas = []
    if ideas_project is not None:
        heads = conn.execute(
            "SELECT runs.id, tasks.title, tasks.follows_run_id FROM runs "
            "JOIN tasks ON tasks.id = runs.task_id WHERE tasks.project_id = ?",
            (ideas_project["id"],)).fetchall()
        open_ideas = ideas.open_ideas(ideas.threads(heads), ideas.promoted(Path(ideas_project["path"])))
    return {"ideas_project": ideas_project, "parking_ideas": open_ideas[:PARKING_IDEAS],
            "ideas_count": len(open_ideas)}


def _ideas_project(conn):
    return conn.execute("SELECT * FROM projects WHERE type = ? ORDER BY id LIMIT 1",
                        (IDEAS_TYPE,)).fetchone()


@app.post("/squirrel", response_class=HTMLResponse)
def squirrel(request: Request, text: str = Form("")) -> HTMLResponse:
    """The Squirrel bar (W2): save a quick idea into the Ideas project with
    no agent call, then return the board; the project bar shows it under Ideas."""
    with closing(connect(settings.db_path)) as conn:
        ideas_project = _ideas_project(conn)
        error = None
        if ideas_project is None:
            error = "There is no Ideas project; restart the hub to create it."
        else:
            try:
                ideas.capture(conn, ideas_project["id"], text)
            except ValueError as exc:
                error = str(exc)
        context = _workbench_context(conn, squirrel_error=error)
    response = templates.TemplateResponse(request, "_workbench.html", context)
    if not error:
        # The Squirrel bar clears its draft; the project bar shows the new idea.
        response.headers["HX-Trigger"] = "squirrel-saved, parking-changed"
    return response


def _workbench_fragment(request: Request, swap: dict | None = None,
                        error: str | None = None, moved: bool = False) -> HTMLResponse:
    """The board alone, for htmx swaps. After a move the project bar reloads
    too, since a project may have gone to the Parking lot or On ice."""
    with closing(connect(settings.db_path)) as conn:
        context = _workbench_context(conn, swap, error)
    response = templates.TemplateResponse(request, "_workbench.html", context)
    if moved:
        response.headers["HX-Trigger"] = "parking-changed"
    return response


@app.get("/workbench", response_class=HTMLResponse)
def workbench_board(request: Request) -> HTMLResponse:
    """The board alone; it reloads itself when a project is added."""
    return _workbench_fragment(request)


@app.post("/projects/{project_id}/bucket", response_class=HTMLResponse)
def move_project(
    request: Request, project_id: int, bucket: str = Form(...), swap_with: str = Form(""),
    place: str = Form(""),
) -> HTMLResponse:
    """Move a project to another bucket, then return the board. Onto a full
    Workbench, the board comes back asking which project to swap out. From
    the project bar (`place=bar`) the answer is small instead: nothing, and
    an event that reloads the bar and the board, or the swap question, or
    the error, for the card's own result line."""
    from_bar = place == "bar"
    swap_id = swap_uid = None
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        if swap_with.strip():           # a uid, like every project link
            other = get_project_by_uid(conn, swap_with.strip())
            if other is None:
                if from_bar:        # the card shows why its swap question went stale
                    return HTMLResponse('<span class="error" role="alert">That project is no longer '
                                        'in the hub. Open the card again to see the Workbench now.</span>')
                raise HTTPException(status_code=404, detail="That project is no longer in the hub")
            swap_id, swap_uid = other["id"], other["uid"]
        if is_standing(load_types(TYPES_DIR).get(project["type"])):
            raise HTTPException(status_code=400, detail="Ideas and Sketchbook are not on the board")
        try:
            workbench.move(conn, project_id, bucket, workbench.load_cap(), swap_id,
                           uid=project["uid"], swap_uid=swap_uid)   # each row checked in the move
        except LookupError:
            raise HTTPException(status_code=404, detail="Project not found")
        except workbench.WorkbenchFull:
            swap = {"id": project_id, "uid": project["uid"], "name": project["name"],
                    "options": [dict(r) for r in workbench.on_workbench(conn)]}
            if from_bar:
                return templates.TemplateResponse(request, "_bar_swap.html", {"swap": swap})
            return _workbench_fragment(request, swap=swap)
        except ValueError as error:
            if from_bar:
                return HTMLResponse(f'<span class="error" role="alert">{escape(str(error))}</span>')
            return _workbench_fragment(request, error=str(error))
    if from_bar:
        return HTMLResponse("", headers={"HX-Trigger": "projects-changed"})
    return _workbench_fragment(request, moved=True)


@app.get("/projects/{project_id}/bar", response_class=HTMLResponse)
def bar_card(request: Request, project_id: int) -> HTMLResponse:
    """A project opened in the project bar (B1): the Open project link, then
    its notes, folder line and move buttons. The Ideas project opens into
    its newest open ideas instead; the Sketchbook into its link alone."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        context = {"project": project, "item": dict(project), "standing": False,
                   "buckets": workbench.BUCKETS, "cap": workbench.load_cap(),
                   "on_workbench": len(workbench.on_workbench(conn))}
        if is_standing(load_types(TYPES_DIR).get(project["type"])):
            context["standing"] = True
            if project["type"] == IDEAS_TYPE:
                context |= _bar_ideas(conn)
    return templates.TemplateResponse(request, "_bar_card.html", context)


@app.get("/projects/{project_id}/health", response_class=HTMLResponse)
def folder_health(request: Request, project_id: int, fresh: str = "") -> HTMLResponse:
    """A card's folder line (W4): last change, kinds of work, git state,
    and the open-in buttons. Each card loads its own after the board."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    if fresh:
        scanner.forget(Path(project["path"]))
    found = scanner.health(Path(project["path"]))
    context = {"project": project, "found": found, "changed": scanner.ago(found["changed_at"]),
               "open_targets": opener.TARGETS, "can_open": opener.available()}
    return templates.TemplateResponse(request, "_folder_health.html", context)


@app.post("/projects/{project_id}/open", response_class=HTMLResponse)
def open_project_folder(project_id: int, target: str = Form(...)) -> HTMLResponse:
    """Open the project's own folder in Files, VS Code or a terminal (W4)."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    if target not in opener.TARGETS:
        raise HTTPException(status_code=400, detail="Unknown target")
    try:
        opener.open_folder(Path(project["path"]), target)
    except opener.OpenError as error:
        return HTMLResponse(f'<span class="error" role="alert">{escape(str(error))}</span>')
    return HTMLResponse(f'<span class="saved" role="status">Opened in {opener.TARGETS[target]}</span>')


WATCH_ONLY_ERROR = "This project is watch-only: make it a hub project first (on its page)."
BUCKET_CHOICES = [(k, label) for k, label in workbench.BUCKETS if k != workbench.WORKBENCH]


# --- Discovery drawer and scan roots (W5) ----------------------------------------

def _discover_context(conn, error: str | None = None, added: str | None = None) -> dict:
    """Folders under the scan roots that aren't projects, and GitHub repos
    nothing here points at (gh is asked each time the drawer opens)."""
    roots = discover.load_roots()
    rows = list_projects(conn)
    found = discover.folders(roots, [row["path"] for row in rows])
    known = {s for s in (discover.origin_slug(Path(row["path"])) for row in rows) if s}
    known |= {f["slug"] for f in found if f["slug"]}
    repos, repo_error = [], None
    try:
        repos = discover.unmapped(discover.repos(github.config()["owner"]), known)
    except github.GitHubError as exc:
        repo_error = str(exc)
    types = addable_types(load_types(TYPES_DIR))
    for item in found:
        item["type"] = ideas.guess_type(item["name"], load_types(TYPES_DIR))
    return {"found_folders": found, "found_repos": repos, "repo_error": repo_error,
            "roots": roots, "types": types, "bucket_choices": BUCKET_CHOICES,
            "discover_error": error, "discover_added": added}


def _discover_fragment(request: Request, error: str | None = None, added: str | None = None,
                       changed: bool = False) -> HTMLResponse:
    with closing(connect(settings.db_path)) as conn:
        context = _discover_context(conn, error, added)
    response = templates.TemplateResponse(request, "_discover.html", context)
    if changed:
        response.headers["HX-Trigger"] = "projects-changed"     # the board and the sidebar reload
    return response


@app.get("/discover", response_class=HTMLResponse)
def discover_drawer(request: Request) -> HTMLResponse:
    return _discover_fragment(request)


def _bucket_or_parked(bucket: str) -> str:
    return bucket if bucket in dict(BUCKET_CHOICES) else "parked"


@app.post("/discover/watch", response_class=HTMLResponse)
def discover_watch(request: Request, path: str = Form(""), name: str = Form(""),
                   type: str = Form(""), bucket: str = Form("parked")) -> HTMLResponse:
    """Watch a folder the drawer found. Only a folder it offers: the path
    must be one of the found folders."""
    with closing(connect(settings.db_path)) as conn:
        offered = {f["path"] for f in discover.folders(discover.load_roots(),
                                                       [row["path"] for row in list_projects(conn)])}
        if path not in offered:
            return _discover_fragment(request, error="That folder is not one the drawer offers.")
        if type not in {t["name"] for t in addable_types(load_types(TYPES_DIR))}:
            return _discover_fragment(request, error="Pick a project type.")
        try:
            watch.add(conn, path, name, type, _bucket_or_parked(bucket))
        except ProjectError as exc:
            return _discover_fragment(request, error=str(exc))
    return _discover_fragment(request, added=name or Path(path).name, changed=True)


@app.post("/discover/clone", response_class=HTMLResponse)
def discover_clone(request: Request, slug: str = Form(""), root: str = Form(""),
                   type: str = Form(""), bucket: str = Form("parked")) -> HTMLResponse:
    """Clone a GitHub repo into a scan root and watch it."""
    if root not in discover.load_roots():
        return _discover_fragment(request, error="Pick one of the scan roots.")
    if type not in {t["name"] for t in addable_types(load_types(TYPES_DIR))}:
        return _discover_fragment(request, error="Pick a project type.")
    try:
        folder = discover.clone(slug, root)
    except (ValueError, github.GitHubError) as exc:
        return _discover_fragment(request, error=str(exc))
    with closing(connect(settings.db_path)) as conn:
        try:
            watch.add(conn, str(folder), folder.name, type, _bucket_or_parked(bucket))
        except ProjectError as exc:
            return _discover_fragment(request, error=f"Cloned to {folder}, but: {exc}")
    return _discover_fragment(request, added=folder.name, changed=True)


@app.post("/discover/idea", response_class=HTMLResponse)
def discover_idea(request: Request, slug: str = Form("")) -> HTMLResponse:
    """Park a repo as an idea (no clone): one line in the Parking lot."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", slug):
        return _discover_fragment(request, error="Not a repo name.")
    with closing(connect(settings.db_path)) as conn:
        ideas_project = _ideas_project(conn)
        if ideas_project is None:
            return _discover_fragment(request, error="There is no Ideas project; restart the hub.")
        ideas.capture(conn, ideas_project["id"], f"GitHub: {slug}\nhttps://github.com/{slug}")
    return _discover_fragment(request, added=f"{slug} (as an idea)", changed=True)


def _scan_roots_context(error: str | None = None) -> dict:
    return {"scan_roots": discover.load_roots(), "scan_roots_error": error}


@app.post("/settings/scan-roots/add", response_class=HTMLResponse)
def add_scan_root(request: Request, root: str = Form("")) -> HTMLResponse:
    def add(roots: list[str]) -> list[str]:
        cleaned = discover.check_root(root)
        if any(discover.resolved(r) == discover.resolved(cleaned) for r in roots):
            raise ValueError("That folder is already in the list.")
        return [*roots, cleaned]
    try:
        discover.change_roots(add)
        error = None
    except ValueError as exc:
        error = str(exc)
    return templates.TemplateResponse(request, "_scan_roots.html", _scan_roots_context(error))


@app.post("/settings/scan-roots/remove", response_class=HTMLResponse)
def remove_scan_root(request: Request, root: str = Form("")) -> HTMLResponse:
    try:
        discover.change_roots(lambda roots: [r for r in roots if r != root])
        error = None
    except ValueError as exc:
        error = str(exc)
    return templates.TemplateResponse(request, "_scan_roots.html", _scan_roots_context(error))


@app.post("/projects/{project_id}/adopt")
def adopt_project(request: Request, project_id: int, type: str = Form("")) -> Response:
    """Make it a hub project (W5): import the watched folder, keep its card."""
    types = load_types(TYPES_DIR)
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        chosen = types.get(type)
        with _admission:        # one adoption (or removal) of a project at a time
            _still_there(conn, project)     # the same project (uid), not one that took its id
            claimed = project_id not in _claimed
            if claimed:
                _claimed.add(project_id)
        try:
            if not claimed:
                raise ProjectError("Something else is changing this project. Try again in a moment.")
            if chosen is None or is_standing(chosen):
                raise ProjectError("Pick a project type.")
            watch.adopt(conn, project_id, chosen)
            scan_project(conn, project_id, Path(project["path"]))
        except ProjectError as exc:
            context = {"project": project, "adopt_types": addable_types(types), "adopt_error": str(exc)}
            return templates.TemplateResponse(request, "_watch_only.html", context)
        finally:
            if claimed:
                with _admission:
                    _claimed.discard(project_id)
    return Response(headers={"HX-Redirect": f"/projects/{project['uid']}"})


@app.post("/projects/{project_id}/cadence", response_class=HTMLResponse)
def set_project_cadence(request: Request, project_id: int, days: str = Form("")) -> HTMLResponse:
    """A Live card's check-in interval (W3): days, or empty for none. Returns the board."""
    try:
        value = int(days) if days.strip() else None
    except ValueError:
        raise HTTPException(status_code=400, detail="days must be a number of days")
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        try:
            workbench.set_cadence(conn, project_id, value, workbench.load_cadences(), uid=project["uid"])
        except ValueError as error:
            return _workbench_fragment(request, error=str(error))
        except LookupError:
            raise HTTPException(status_code=404, detail="Project not found")
    return _workbench_fragment(request)


@app.post("/projects/{project_id}/checked", response_class=HTMLResponse)
def mark_project_checked(request: Request, project_id: int) -> HTMLResponse:
    """Checked today (W3): the project's check-in interval starts again."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        try:
            workbench.mark_checked(conn, project_id, uid=project["uid"])
        except LookupError:
            raise HTTPException(status_code=404, detail="Project not found")
    return _workbench_fragment(request)


@app.post("/projects/{project_id}/note", response_class=HTMLResponse)
def save_project_note(
    request: Request, project_id: int, field: str = Form(...), text: str = Form(""),
    preview: str = Form("0"),
) -> HTMLResponse:
    """Save a card's next action or breadcrumb as Dan types (on blur or
    Ctrl+Enter). Returns the small "Saved" flash, and for the next action
    a collapsed card's "Next:" line too (out of band; `preview=1`)."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        try:
            saved = workbench.save_note(conn, project_id, field, text, uid=project["uid"])
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error))
        except LookupError:
            raise HTTPException(status_code=404, detail="Project not found")
    flash = '<span class="saved" role="status">Saved</span>'
    if field != "next_action" or preview != "1":
        return HTMLResponse(flash)
    line = templates.get_template("_next_line.html").render(
        item={"id": project_id, "next_action": saved}, oob=True)
    return HTMLResponse(flash + line)


@app.get("/runs/recent", response_class=HTMLResponse)
def recent_runs_panel(request: Request) -> HTMLResponse:
    """The home page's run list alone; it polls this while a run is going."""
    with closing(connect(settings.db_path)) as conn:
        context = {"recent": recent_runs(conn), "has_projects": bool(list_projects(conn))}
    return templates.TemplateResponse(request, "_recent_runs.html", context)


@app.post("/projects", response_class=HTMLResponse)
def new_project(
    request: Request,
    name: str = Form(""),
    type: str = Form(""),
    goal: str = Form(""),
    make_github: str = Form("", alias="github"),
    public: str = Form(""),
) -> HTMLResponse:
    """Create a project, then return the projects section for htmx to swap in.
    With `github` ticked (GH4), also make its GitHub repo; if that fails the
    project stays and the message says so."""
    _github_needs_htmx(request, make_github)
    types = load_types(TYPES_DIR)
    form = {"name": name, "type": type, "goal": goal, "github": bool(make_github),
            "public": bool(public)}
    error = created = None
    with closing(connect(settings.db_path)) as conn:
        try:
            if type not in types or is_standing(types[type]):     # the hub keeps those (M3)
                raise ProjectError("Pick a project type.")
            folder = create_project(conn, settings.projects_root, types[type], name, goal)
            project_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            scan_project(conn, project_id, folder)
            form = {}
            created = {"id": project_id, "uid": get_project(conn, project_id)["uid"], "name": name.strip()}
        except ProjectError as exc:
            error = str(exc)
        context = _projects_context(conn, form=form, error=error)
    if created and make_github:
        created["github"] = _github_for_new_project(project_id, bool(public))
    context["created"] = created
    return _projects_fragment(request, context)


@app.post("/projects/import", response_class=HTMLResponse)
def add_existing_folder(
    request: Request,
    folder: str = Form(""),
    type: str = Form(""),
    name: str = Form(""),
    goal: str = Form(""),
    make_github: str = Form("", alias="github"),
    public: str = Form(""),
) -> HTMLResponse:
    """Add a folder that already exists, then return the projects section.
    With `github` ticked (GH4), also make its GitHub repo, as new_project()."""
    _github_needs_htmx(request, make_github)
    types = load_types(TYPES_DIR)
    import_form = {"folder": folder, "type": type, "name": name, "goal": goal,
                   "github": bool(make_github), "public": bool(public)}
    import_error = created = None
    with closing(connect(settings.db_path)) as conn:
        try:
            if type not in types or is_standing(types[type]):     # the hub keeps those (M3)
                raise ProjectError("Pick a project type.")
            path = import_project(conn, types[type], folder, name, goal)
            project_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            scan_project(conn, project_id, path)
            import_form = {}
            created = {"id": project_id, "uid": get_project(conn, project_id)["uid"],
                       "name": get_project(conn, project_id)["name"]}
        except ProjectError as exc:
            import_error = str(exc)
        context = _projects_context(conn) | {"import_form": import_form, "import_error": import_error}
    if created and make_github:
        created["github"] = _github_for_new_project(project_id, bool(public))
    context["created"] = created
    return _projects_fragment(request, context)


def _github_needs_htmx(request: Request, make_github: str) -> None:
    """Publishing to GitHub comes only from the hub's own forms (htmx), never
    a cross-site form post, the same rule as the Git panel's actions."""
    if make_github and not _htmx(request):
        raise HTTPException(status_code=403, detail="Use the hub's own form to create a GitHub repo.")


def _github_for_new_project(project_id: int, public: bool) -> dict:
    """GH4: make the GitHub repo of a project just added, named after its
    folder, claimed like any git action. A failure leaves the project as it
    is; the Git panel's Create GitHub repo button is there to try again."""
    retry = " The project is added; try again from its Git panel (Create GitHub repo)."
    with _admission, closing(connect(settings.db_path)) as conn:
        project = get_project(conn, project_id)
        if project is None or _busy(conn, project_id):
            return {"ok": False, "message": "No GitHub repo was made: the project is busy." + retry}
        _claimed.add(project_id)
    try:
        folder = Path(project["path"])
        page = github.create_repo(folder, github.suggested_name(folder), public=public)
        return {"ok": True, "message": f"Made the GitHub repo {page} and pushed to it.", "url": page}
    except github.RepoMade as exc:      # made on GitHub; creating it again won't help
        return {"ok": False, "message": f"The project is added. {exc}"}
    except gitops.GitError as exc:
        return {"ok": False, "message": f"No GitHub repo was made: {exc}{retry}"}
    finally:
        with _admission:
            _claimed.discard(project_id)


@app.get("/projects/{project_id}", response_class=HTMLResponse)
def project_page(request: Request, project_id: int, follow: int | None = None,
                 from_idea: int = 0, report: int | None = None) -> HTMLResponse:
    """The project page. With ?follow=<run id> the task form starts as a
    follow-up of that run: same agent and model, linked to its thread.
    With ?from_idea=1 (a project just made from an idea) Make a plan starts
    with the project's goal. With ?report=<run id> on Hub Maintenance (M5)
    the task form starts as a report of that run's hub-side failure."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        if project["watch_only"]:       # W5: no tasks, plans or tools; only Make it a hub project
            context = {"project": project, "current_project_id": project_id,
                       "adopt_types": addable_types(load_types(TYPES_DIR)),
                       "adopt_error": None}
            return _page(request, "project.html", context)
        form = {}
        followed, _ = _followed_run(conn, project_id, str(follow or ""))
        if followed is not None:
            # An agent resting after a usage limit can't take the follow-up:
            # leave it to the router, which passes resting agents over.
            spent = followed["agent"] in limits.resting()
            agent = AUTO if spent else followed["agent"]
            form = {
                "title": "Follow-up: " + followed["title"].removeprefix("Follow-up: "),
                "type": followed["task_type"],
                "agent": agent,
                # Its model, if it is still in the list for that agent.
                "model": followed["model"] if not spent and followed["model"] in model_choices(
                    followed["agent"], CAPABILITIES_FILE) else "",
                "spent_agent": followed["agent"] if spent else "",
                "follows": str(followed["id"]),
                "follows_title": followed["title"],
                "previous_params": _previous_params(project, followed),
            }
        elif report is not None and 0 < report < 2**63 and project["type"] == hub_project.TYPE:
            form = _hub_report_form(conn, project_id, report)
        context = {
            "project": project,
            "current_project_id": project_id,
            "asset_count": count_assets(conn, project_id),
            "run_count": count_runs(conn, project_id),
            **_task_context(form, project),
            **_pipeline_context(project),
            **_plans_context(project),
            "has_printer": _has_printer(project),
            **_menus_context(project),
        }
        if project["type"] == IDEAS_TYPE:
            context |= _ideas_context(conn, project)
        elif project["type"] == SKETCHBOOK_TYPE:
            context |= _sketchbook_context(conn, project)
        elif project["type"] == SOCIAL_TYPE:
            context["posts"] = [publish_record.row(p) for p in social_post.find(Path(project["path"]))]
            context |= _board_context(project)
    if from_idea:
        context["plan_description"] = ideas.plan_text(_project_goal(project))
    return _page(request, "project.html", context)


# --- Ideas (standing project, Dan 2026-12-02) -----------------------------------

IDEAS_TYPE = "ideas"
QWEN_DOWN_ERROR = ("Qwen isn't available: Ollama isn't running, or its model isn't installed "
                   "(README, \"What you need\", says how to create it). Fix that and press Recheck, "
                   "or use Give to agent (uses tokens).")


@app.get("/projects/{project_id}/ideas/{root}/promote", response_class=HTMLResponse)
def promote_form(request: Request, project_id: int, root: int) -> HTMLResponse:
    """Make this a project: the form, prefilled from the idea."""
    with closing(connect(settings.db_path)) as conn:
        project, thread = _idea_or_404(conn, project_id, root)
    form = ideas.defaults(thread, load_types(TYPES_DIR), settings.projects_root)
    return _promote_response(request, project, thread, form)


@app.post("/projects/{project_id}/ideas/{root}/promote", response_class=HTMLResponse)
def promote_idea(request: Request, project_id: int, root: int, name: str = Form(""),
                 type: str = Form(""), goal: str = Form("")) -> Response:
    """Create the project with the thread in notes/idea.md, mark the idea,
    and open the new project with Make a plan prefilled."""
    types = load_types(TYPES_DIR)
    form = {"name": name, "type": type, "goal": goal}
    with closing(connect(settings.db_path)) as conn:
        project, thread = _idea_or_404(conn, project_id, root)
        try:
            if type not in {t["name"] for t in addable_types(types)}:
                raise ProjectError("Pick a project type.")
            folder = create_project(conn, settings.projects_root, types[type], name, goal,
                                    files={"notes/idea.md": ideas.transcript(thread)})
            new_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            new_uid = conn.execute("SELECT uid FROM projects WHERE id = ?", (new_id,)).fetchone()[0]
            scan_project(conn, new_id, folder)
        except ProjectError as exc:
            return _promote_response(request, project, thread, form, str(exc))
    ideas.mark_promoted(Path(project["path"]), root, name.strip())
    return Response(headers={"HX-Redirect": f"/projects/{new_uid}?from_idea=1"})


def _ideas_context(conn, project) -> dict:
    """The Ideas page: its threads, and which became projects (name -> uid)."""
    made = ideas.promoted(Path(project["path"]))
    ids = {row["name"]: row["uid"] for row in list_projects(conn)}
    return {"idea_threads": ideas.threads(whole_runs(conn, project["id"])),
            "promoted": {root: (name, ids.get(name)) for root, name in made.items()},
            "qwen_up": health.get("ollama", False)}


def _idea_or_404(conn, project_id: int, root: int):
    project = _project_or_404(conn, project_id)
    thread = ideas.find(whole_runs(conn, project_id), root)
    if project["type"] != IDEAS_TYPE or thread is None:
        raise HTTPException(status_code=404, detail="Idea not found")
    return project, thread


def _promote_response(request, project, thread, form: dict, error: str | None = None) -> HTMLResponse:
    context = {"project": project, "thread": thread, "promote": form, "error": error,
               "types": addable_types(load_types(TYPES_DIR))}
    return templates.TemplateResponse(request, "_promote.html", context)


# --- Sketchbook (standing project, Dan 2026-12-02) -------------------------------

SKETCHBOOK_TYPE = "sketchbook"


@app.post("/projects/{project_id}/sketches", response_class=HTMLResponse)
def draw_sketch(request: Request, background: BackgroundTasks, project_id: int,
                prompt: str = Form(""), count: int = Form(1), based_on: str = Form("")) -> Response:
    """Draw: a ComfyUI run into sketches/, then the run page."""
    form = {"prompt": prompt, "count": count, "based_on": based_on}
    project = _sketchbook_or_404(project_id)
    return _draw(request, background, project, form, prompt, count)


@app.post("/projects/{project_id}/sketches/again", response_class=HTMLResponse)
def sketch_again(request: Request, background: BackgroundTasks, project_id: int,
                 image: str = Form("")) -> Response:
    """Again: the same prompt and workflow, a new seed. (No quality choice:
    config/quality.yaml has nothing for ComfyUI yet, so it would change nothing.)"""
    project = _sketchbook_or_404(project_id)
    sketch = _sketch_or_404(project, image)
    form = {"prompt": sketch["prompt"], "count": 1, "based_on": image}
    return _draw(request, background, project, form, sketch["prompt"], 1, sketch["workflow"])


@app.get("/projects/{project_id}/sketches/edit", response_class=HTMLResponse)
def edit_sketch(request: Request, project_id: int, image: str = "") -> HTMLResponse:
    """The sketch form, starting from one image's prompt."""
    project = _sketchbook_or_404(project_id)
    sketch = _sketch_or_404(project, image)
    form = {"prompt": sketch["prompt"], "count": 1, "based_on": image,
            "based_prompt": sketch["prompt"]}
    return _sketch_form(request, project, form)


@app.post("/projects/{project_id}/sketches/rewrite", response_class=HTMLResponse)
def rewrite_sketch(request: Request, project_id: int, prompt: str = Form(""), count: int = Form(1),
                   based_on: str = Form("")) -> HTMLResponse:
    """Rewrite with Qwen: plain words (a change to the image it's based on,
    or a rough idea) to an image prompt. Nothing is drawn."""
    project = _sketchbook_or_404(project_id)
    based = sketchbook.find(Path(project["path"]), based_on) if based_on else None
    form = {"prompt": prompt, "count": count, "based_on": based_on if based else "",
            "based_prompt": based["prompt"] if based else ""}
    error = None
    if not _qwen_up():
        error = "Ollama is not running, so Qwen can't rewrite this. Write the prompt yourself."
    elif not prompt.strip():
        error = "Write what you want first."
    else:
        previous = f"prompt={sketchbook.one_line(based['prompt'])}" if based else ""
        tool_help = help_text(tools["comfyui"])
        brief = tool_rewrite.rewrite_brief("comfyui", tool_help, previous, prompt)
        result = _ask_qwen(brief, Path(project["path"]))
        new_prompt = sketchbook.prompt_of(result.stdout)
        if result.exit_code != 0:
            error = f"Qwen failed (exit code {result.exit_code}): {result.stderr.strip()[:300]}"
        elif not new_prompt:
            error = "Qwen's answer had no prompt= line. Try again, or write the prompt yourself."
        else:
            form["prompt"] = new_prompt
            form["rewritten"] = True
    return _sketch_form(request, project, form, error)


@app.post("/projects/{project_id}/sketches/delete", response_class=HTMLResponse)
def delete_sketch(project_id: int, image: str = Form("")) -> Response:
    """Delete a sketch for good (the page asks first): its image and, once
    empty, its sidecar; then the asset index and the page catch up."""
    project = _sketchbook_or_404(project_id)
    sketch = _sketch_or_404(project, image)         # only a sketch in sketches/, never another file
    sketchbook.delete(Path(project["path"]), sketch)
    with closing(connect(settings.db_path)) as conn:
        scan_project(conn, project_id, Path(project["path"]))
    return Response(headers={"HX-Refresh": "true"})


@app.post("/projects/{project_id}/sketches/send", response_class=HTMLResponse)
def send_sketch(project_id: int, image: str = Form(""), target: str = Form("")) -> HTMLResponse:
    """Send to project: copy the image and its sidecar into the other
    project's assets/generated/sketchbook/ (never assets/final/)."""
    project = _sketchbook_or_404(project_id)
    sketch = _sketch_or_404(project, image)
    with closing(connect(settings.db_path)) as conn:
        other = get_project_by_uid(conn, target.strip())      # the uid, like every project link
        if (other is None or other["id"] == project_id or not Path(other["path"]).is_dir()
                or other["watch_only"]):
            return HTMLResponse('<span class="error" role="alert">Pick a project to send it to.</span>')
        copied = sketchbook.send(Path(project["path"]), sketch, Path(other["path"]))
        scan_project(conn, other["id"], Path(other["path"]))
    return HTMLResponse(f'<span class="muted">Copied to <a href="/projects/{other["uid"]}">'
                        f'{escape(other["name"])}</a>: <code>{escape(copied[0])}</code></span>')


def _draw(request, background, project, form: dict, prompt: str, count: int,
          workflow: str = "") -> Response:
    try:
        params = sketchbook.params(prompt, count, workflow)
    except ParamError as exc:
        return _sketch_form(request, project, form, str(exc))
    task = {"title": sketchbook.title(prompt), "description": params, "type": "other",
            "agent": "comfyui", "model": "", "follows": "", "quality": ""}
    run_id, plan = _start_task(background, project, task)
    if run_id is None:
        return _sketch_form(request, project, form, plan["error"])
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _sketchbook_context(conn, project) -> dict:
    others = [row for row in list_projects(conn)
              if not is_standing(load_types(TYPES_DIR).get(row["type"])) and not row["watch_only"]]
    return {"sketches": sketchbook.gallery(Path(project["path"])),
            "sketch_form": {"count": 1}, "sketch_error": None,
            "send_targets": sorted(others, key=lambda row: row["name"].lower()),
            "comfy_up": tool_health.get("comfyui", False), "qwen_up": _qwen_up()}


def _sketch_form(request, project, form: dict, error: str | None = None) -> HTMLResponse:
    context = {"project": project, "sketch_form": form, "sketch_error": error,
               "comfy_up": tool_health.get("comfyui", False), "qwen_up": _qwen_up()}
    return templates.TemplateResponse(request, "_sketch_form.html", context)


def _sketchbook_or_404(project_id: int):
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    if project["type"] != SKETCHBOOK_TYPE:
        raise HTTPException(status_code=404, detail="Not the Sketchbook")
    return project


def _sketch_or_404(project, image: str) -> dict:
    sketch = sketchbook.find(Path(project["path"]), image)
    if sketch is None:
        raise HTTPException(status_code=404, detail="No such sketch")
    return sketch



# --- Publish panel (social projects, S3 step M3, Dan 2026-12-02) ----------------

SOCIAL_TYPE = "social"
SCHEDULE_STOPPED = "# Schedule run\n\nStopped before Metricool: the media could not be shared.\n"
SCHEDULE_CHANGED = "# Schedule run\n\nStopped before Metricool: the files changed after the click.\n"


# --- Content board (social projects, social pipeline SP1, Dan 2026-12-17) -------


_board_lock = threading.Lock()     # one board move at a time: read, check, write


def _in_metricool(card, busy: bool) -> bool:
    """In Metricool, or maybe on its way (approved while the project has a run
    going): dropping it here would leave it queued there, so the board won't.
    An approval whose run ended with nothing made (Drive failed first) doesn't block."""
    state = publish_record.state(card.folder)
    return bool(state["posts"] or (state["approvals"] and busy))


def _board_context(project, error: str = "") -> dict:
    """The content board: cards (posts/*/content.yaml) by stage."""
    with closing(connect(settings.db_path)) as conn:
        busy = _busy(conn, project["id"])
    cards = social_content.find(Path(project["path"]))
    return {"board": social_content.columns(cards), "board_count": len(cards), "board_error": error,
            **_trends_context(project), **_calendar_context(project), **_results_context(project),
            "stages": social_content.STAGES, "labels": social_content.LABELS,
            "format_labels": social_content.FORMAT_LABELS, "restore_to": social_content.restore_to,
            "can_drop": lambda card: card.can(social_content.DROPPED) and not _in_metricool(card, busy),
            "script_lines": social_scripts.summary, "script_caption": social_scripts.caption,
            "preview": social_create.preview,
            "approval_changed": lambda card: card.stage == "content_ok" and bool(_content_refusal(card.folder)),
            "slot_choices": _slot_choices(project), "best_times": _best_times(Path(project["path"])),
            "month": social_slots.month(Path(project["path"]), datetime.now(), social_slots.load_limit())}


def _content_refusal(folder: Path, files: Path | None = None) -> str:
    """Why Schedule must refuse a post made on the Content board (SP5): not
    approved in the preview, or its media or captions changed since (read
    from `files`, the schedule job's copy, when given). A post package
    without a card (made by hand, M2) is not the board's to refuse."""
    if not (folder / social_content.FILE).is_file():
        return ""
    card = social_content.load(folder)
    if card.stage == social_content.DROPPED:
        return ""                       # Schedule's own dropped check says so
    if card.stage not in ("content_ok", "scheduled"):
        return "Approve it in the preview on the Content board first."
    approval = publish_record.last_content_approval(folder)
    if approval is None or approval.get("hashes") != social_create.content_hashes(files or folder):
        return ("Its media or captions changed since you approved them on the Content board. "
                "Put the approved files back, or drop it and make it again.")
    return ""


def _dropped(folder: Path) -> bool:
    """A post folder whose content.yaml says dropped: Schedule refuses it."""
    return (folder / social_content.FILE).is_file() and social_content.load(folder).stage == social_content.DROPPED




def _board_move(request: Request, project_id: int, name: str, seen: str, to_of, event: str,
                note: str = "", after=None) -> HTMLResponse:
    """_move_card() from a board button; answer with the board."""
    with closing(connect(settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    error = _move_card(project, name, seen, to_of, event, note, after)
    context = {"project": project, **_board_context(project, error)}
    return templates.TemplateResponse(request, "_board.html", context)


def _move_card(project, name: str, seen: str, to_of, event: str, note: str = "", after=None) -> str:
    """Move one card (to_of(card) gives the stage) if it is still as Dan saw it
    (`seen` is its revision). Why not, or "". Shared by the board and the
    phone bot (SP8)."""
    with _admission, _board_lock:      # the same locks as Schedule, in the same order
        with closing(connect(settings.db_path)) as conn:
            _still_there(conn, project)
            busy = _busy(conn, project["id"])
        card = next((c for c in social_content.find(Path(project["path"])) if c.name == name), None)
        if card is None:
            raise HTTPException(status_code=404, detail="No such content")
        error = ""
        if card.revision != seen:
            to = ""
            error = f"{name} changed since this page was opened; here is the board as it is now."
        else:
            try:
                to = to_of(card)
            except _Refuse as exc:
                to, error = "", str(exc)
        if error:
            pass
        elif to == social_content.DROPPED and _in_metricool(card, busy):
            error = f"{name} is in Metricool or being sent there; delete it there first."
        else:
            try:
                social_content.save(social_content.move(card, to, event, note=note))
                if after:
                    error = after(social_content.load(card.folder)) or ""
            except (social_content.ContentError, OSError) as exc:
                error = str(exc)
    return error


def _trends_context(project) -> dict:
    """The newest trend brief (shown on the board) and what the project posts about."""
    folder = Path(project["path"])
    found = social_trends.briefs(folder)
    try:
        text = found[0].read_text(encoding="utf-8") if found else ""
    except (OSError, ValueError):
        text = "(this brief can't be read)"
    return {"trend_brief": found[0].relative_to(folder).as_posix() if found else "",
            "trend_text": text, "trend_count": len(found), "niche": social_trends.niche(folder)}


@app.post("/projects/{project_id}/trends", response_class=HTMLResponse)
def start_trend_brief(request: Request, background: BackgroundTasks, project_id: int) -> Response:
    """Trend brief: an agent reads Dan's Metricool results and the web (read
    only) and the hub writes its answer to notes/trends/ (SP2)."""
    with closing(connect(settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    config, today = social_trends.load_config(), datetime.now().date()
    return _start_social_run(request, background, project, *_trends_start(config, today),
                             _trends_run, project["name"], today, config)


def _trends_start(config, today) -> tuple:
    """agent, model, title, description and check for a trend brief run."""
    def check() -> str:
        return "" if config.brand_id else "Set brand_id in config/metricool.yaml first."
    return (config.agent, config.trends_model, f"Trend brief {social_trends.week(today)}",
            "Read Metricool results and this week's trends; write the trend brief.", check)


def _trends_run(run_id: int, project_id: int, folder: Path, name: str, today, config,
                then_scripts_for: str = "") -> None:
    """The background job: the read-only agent run, then the brief from its answer.
    The project stays claimed from the start until the brief is committed, so no
    other run, Git action or removal can start in between (the run itself is
    marked finished before the brief is saved)."""
    with _holding(project_id):
        adapter = copy.copy(adapters[config.agent])
        adapter.run_timeout_s = run_timeout_s(config.agent, CAPABILITIES_FILE)
        adapter.model = config.trends_model
        adapter.env = social_schedule.WAIT_FOR_CONNECTOR
        adapter.run_args = config.run_args(social_trends.inherited_grants(social_trends.settings_files(folder)))
        note = f"trend brief: {config.agent} with only {', '.join(config.tool_names())}"
        try:
            results = social_results.summary(folder)
        except Exception as exc:                # the brief is still worth having without them
            results, note = "", f"{note}; the posts' own results could not be read: {exc}"
        text = social_trends.brief(name, social_trends.niche(folder), today, config, results)
        execute_run(settings.db_path, run_id, adapter, text, folder, note)
        with closing(connect(settings.db_path)) as conn:
            run = get_run(conn, run_id)
            found = social_trends.extract(run["stdout"] or "") if run["exit_code"] == 0 else ""
            saved = None
            if found and folder.is_dir():
                try:
                    path = social_trends.save(folder, found, today)
                    saved = path
                    commit_paths(folder, [path], f"hub: trend brief {path.stem} (run {run_id})")
                except (OSError, RunError) as exc:
                    add_note(conn, run_id, f"hub: the trend brief was not saved or committed: {exc}")
            elif run["exit_code"] == 0:
                add_note(conn, run_id, "hub: no brief between TRENDS-START and TRENDS-END, so nothing was saved")
    _rescan(project_id, folder)
    if then_scripts_for and saved and not stopping.asked(run_id):
        _chain_scripts(project_id, then_scripts_for, folder, run_id, saved)


# --- Scripts (social pipeline SP3, Dan 2026-12-17) ----------------------------------


@contextlib.contextmanager
def _holding(project_id: int):
    """Hold the project (_claimed) for a social run's job: from its start until
    the hub has written and committed what the run made, since the run itself
    is marked finished before that."""
    with _admission:
        _claimed.add(project_id)        # the run is in progress, so nothing else holds it
    try:
        yield
    finally:
        with _admission:
            _claimed.discard(project_id)


def _announce_card(project_id: int, folder: Path, name: str, problem: str = "") -> None:
    """SP8: a `card_ready` event (app/events.py) for a script or made content
    that waits for Dan's OK. `problem`: why what he asked for last wasn't
    done. Call it once the project is free again, so an answer can start a run.
    Read twice until both are the same, so the text always fits its hashes."""
    try:
        data = _card_data(project_id, folder, name)
        for _ in range(3):
            again = _card_data(project_id, folder, name)
            if again == data:
                break
            data = again
        else:
            log.warning(f"no message for {name}: it keeps changing")
            return
    except (OSError, ValueError) as exc:        # the card is on the board either way
        log.warning(f"no message for {name}: {exc}")
        return
    if data is not None:
        events.emit("card_ready", **data, problem=problem)


def _card_data(project_id: int, folder: Path, name: str) -> dict | None:
    """What a `card_ready` event says about a card, or None if it doesn't wait for an OK."""
    with closing(connect(settings.db_path)) as conn:
        project = get_project(conn, project_id)
    card = next((c for c in social_content.find(folder) if c.name == name), None)
    if (project is None or Path(project["path"]) != folder or card is None or card.problems
            or card.stage not in ("script", "created")):
        return None
    data = {"project_id": project_id, "project_uid": project["uid"], "project_name": project["name"],
            "card": name, "title": card.title or name, "stage": card.stage, "seen": card.revision,
            "format": social_content.FORMAT_LABELS.get(card.format, card.format), "folder": card.folder}
    if card.stage == "script":
        text = social_scripts.caption(card.folder)
        return data | {"lines": social_scripts.summary(card.folder, card.format),
                       "captions": [("", text)] if text else []}
    shown = social_create.preview(card.folder)
    if not shown["ready"]:
        return None
    package = social_post.load(card.folder)
    when = social_post.zoned_time(package) or social_post.publish_time(package)
    stale = ["The script changed since this was made: make it again first."] if shown["stale"] else []
    captions: dict[str, list[str]] = {}         # text -> the networks that use it
    for network in shown["networks"]:
        captions.setdefault(package.caption(network), []).append(network)
    hashes = social_create.content_hashes(card.folder)
    return data | {"media": [m["file"] for m in shown["media"]], "cover": shown["cover"],
                   "captions": [(", ".join(names), text) for text, names in captions.items()],
                   "tiktok_title": shown["tiktok_title"], "networks": shown["networks"],
                   "hashes": hashes, "digest": social_create.digest(hashes),
                   "time": f"{when:%a %d %b %H:%M}" if when else "", "fix": stale + shown["problems"]}


def _social_project(conn, project_id: int):
    project = _project_or_404(conn, project_id)
    if project["type"] != SOCIAL_TYPE:
        raise HTTPException(status_code=404, detail="Not a social project")
    return project


def _admit_social(project, agent: str, model: str, title: str, description: str, check) -> tuple[int | None, str]:
    """Create a hub-only social run, or say why not: the agent isn't Claude Code
    or is out, the project is busy, or check() names a problem; all under
    admission. Returns (run id, "") or (None, the reason)."""
    if agent != "claude_code":
        error = f"Only claude_code can run this (its tool limits are Claude Code flags); {agent} is set in config."
    else:
        error = "" if agent in adapters and health.get(agent, False) else f"{agent} isn't available right now."
    with _admission, closing(connect(settings.db_path)) as conn:
        if watch.is_watch_only(get_project(conn, project["id"])):
            error = WATCH_ONLY_ERROR            # the timer doesn't pass through watch.Guard
        if not error and _busy(conn, project["id"]):
            error = BUSY_ERROR
        error = error or check()
        if error:
            return None, error
        _still_there(conn, project)
        task_id = create_task(conn, project["id"], title, description, "docs", agent)
        return start_run(conn, task_id, agent, model), ""


def _start_social_run(request: Request, background: BackgroundTasks, project, agent: str, model: str,
                      title: str, description: str, check, job, *args) -> Response:
    """A social run from a button: the board redrawn with the reason, or the run page."""
    run_id, error = _admit_social(project, agent, model, title, description, check)
    if error:
        context = {"project": project, **_board_context(project, error)}
        return templates.TemplateResponse(request, "_board.html", context)
    background.add_task(job, run_id, project["id"], Path(project["path"]), *args)
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _script_adapter(config, folder: Path):
    adapter = copy.copy(adapters[config.agent])
    adapter.run_timeout_s = run_timeout_s(config.agent, CAPABILITIES_FILE)
    adapter.model = config.model
    adapter.run_args = config.run_args(social_trends.inherited_grants(social_trends.settings_files(folder)))
    return adapter


def _fail_unstarted(run_id: int, project_id: int, folder: Path, reason: str) -> None:
    """End a social run whose brief could not be made, so the project isn't left busy."""
    with closing(connect(settings.db_path)) as conn:
        fail_run(conn, run_id, reason)
    _rescan(project_id, folder)


@app.post("/projects/{project_id}/scripts", response_class=HTMLResponse)
def start_scripts(request: Request, background: BackgroundTasks, project_id: int) -> Response:
    """Write scripts: new script cards from the newest trend brief (SP3)."""
    with closing(connect(settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    start, args = _scripts_start(project)
    return _start_social_run(request, background, project, *start, _scripts_run, *args)


def _scripts_config(folder: Path):
    """config/social.yaml, with the project's calendar count and formats if it has one (SP4)."""
    config = social_scripts.load_config()
    calendar = social_calendar.load(folder)
    if (folder / social_calendar.FILE).exists() and not calendar.problems:
        config.count, config.formats = calendar.count, list(calendar.formats)
    return config


def _scripts_start(project, brief: Path | None = None) -> tuple[tuple, tuple]:
    """(agent, model, title, description, check) and the job's arguments for a
    script run: from `brief`, or else the newest trend brief."""
    folder = Path(project["path"])
    config = _scripts_config(folder)
    found = [brief] if brief is not None else social_trends.briefs(folder)

    def check() -> str:
        return "" if found else "Make a trend brief first: the scripts are written from it."
    title = f"Scripts from {found[0].stem}" if found else "Scripts"
    start = (config.agent, config.model, title, f"Write {config.count} new scripts from the newest trend brief.", check)
    return start, (project["name"], found[0] if found else None, config)


def _chain_scripts(project_id: int, uid: str, folder: Path, trend_run_id: int, brief: Path) -> None:
    """After a timed trend brief: the week's script run from that brief, in this
    thread. Only for the same project (its uid and folder, not just its id: an
    id can be reused after a removal) with its timeline still on. If it can't
    start (another run got there first...), the trend run's page says why."""
    with closing(connect(settings.db_path)) as conn:
        project = conn.execute("SELECT * FROM projects WHERE id = ? AND uid = ?", (project_id, uid)).fetchone()
    if project is None or Path(project["path"]) != folder:
        return
    if not brief.is_file():
        with closing(connect(settings.db_path)) as conn:
            add_note(conn, trend_run_id, f"hub: the week's scripts did not start: {brief.name} is gone")
        return
    with _calendar_lock:                        # a timeline saved as off meanwhile is respected
        if not social_calendar.load(folder).on:
            return
        start, args = _scripts_start(project, brief)
        run_id, error = _admit_social(project, *start)
    if error:
        with closing(connect(settings.db_path)) as conn:
            add_note(conn, trend_run_id, f"hub: the week's scripts did not start: {error}")
        return
    _scripts_run(run_id, project_id, Path(project["path"]), *args)


def _scripts_run(run_id: int, project_id: int, folder: Path, name: str, brief_path: Path, config) -> None:
    """The background job: the no-tools run, then one script card per good item."""
    with _holding(project_id):
        try:
            cards = social_content.find(folder)
            brief_rel = brief_path.relative_to(folder).as_posix()
            text = social_scripts.brief(name, social_trends.niche(folder), brief_rel,
                                        brief_path.read_text(encoding="utf-8", errors="replace"),
                                        config.count, config.formats,
                                        [c.title or c.name for c in cards][:20], social_scripts.dropped_notes(cards))
            adapter = _script_adapter(config, folder)
        except Exception as exc:                # whatever it is, never leave the run open
            _fail_unstarted(run_id, project_id, folder, f"the scripts brief could not be made: {exc}")
            return
        made = []
        execute_run(settings.db_path, run_id, adapter, text, folder, f"scripts: {config.agent} with no tools")
        with closing(connect(settings.db_path)) as conn:
            run = get_run(conn, run_id)
            if run["exit_code"] != 0 or not folder.is_dir():
                return
            drafts, problems = social_scripts.parse(run["stdout"] or "")
            drafts, refused = social_scripts.accept(drafts, config.count, config.formats)
            problems += refused
            for draft in drafts:
                try:
                    made.append(social_scripts.write_new(folder, draft, datetime.now().date(), brief_rel, run_id))
                except (OSError, ValueError, social_content.ContentError) as exc:
                    problems.append(f"{draft.title}: not written: {exc}")
            try:
                if made:
                    commit_paths(folder, made, f"hub: {len(made)} new scripts (run {run_id})")
            except RunError as exc:
                problems.append(f"the new scripts were written but not committed: {exc}")
            for problem in problems:
                add_note(conn, run_id, f"hub: {problem}")
    _rescan(project_id, folder)
    for card_folder in made:                    # SP8: one message per script
        _announce_card(project_id, folder, card_folder.name)


# --- The weekly timeline (social pipeline SP4, Dan 2026-12-17) ----------------------

_calendar_errors: dict[str, str] = {}      # project uid -> why the timer couldn't start this week's runs
_calendar_lock = threading.Lock()          # a timed start and a timeline save, never both at once


def _calendar_state_file() -> Path:
    return settings.db_path.parent / "social_calendar.json"


def _calendar_tick(now: datetime, start=None) -> list[int]:
    """Start this week's trend brief (then scripts) for each social project
    whose calendar is due. `start(job, *args)` runs the job (a thread by
    default; tests run it in place). Returns the trend run ids started.
    One project's failure is shown on its board and never stops the others."""
    start = start or (lambda job, *args: threading.Thread(target=job, args=args, daemon=True).start())
    with closing(connect(settings.db_path)) as conn:
        projects = conn.execute("SELECT * FROM projects WHERE type = ? AND watch_only = 0", (SOCIAL_TYPE,)).fetchall()
    started = []
    for project in projects:
        try:
            # Results first (SP7): the week's trend brief reads them. The weekly
            # runs then start on a later tick, when the project is free.
            run_id = _results_tick(project, now, start)
            if run_id is None:
                run_id = _calendar_start(project, now, start)
        except Exception as exc:
            _calendar_errors[project["uid"]] = f"the timer failed: {exc}"
            continue
        if run_id is not None:
            started.append(run_id)
    return started


def _calendar_start(project, now: datetime, start) -> int | None:
    """One project's turn of the tick. Under _calendar_lock (a timeline saved
    as off can't slip in between) the state and calendar are read again, the
    run admitted and the week recorded; if the job then can't start, the run
    is closed and the week's record put back, so the next minute tries again."""
    folder, uid, path = Path(project["path"]), project["uid"], _calendar_state_file()
    if not folder.is_dir():
        return None
    with _calendar_lock:
        try:
            state = social_calendar.read_state(path)
        except social_calendar.StateError as exc:
            _calendar_errors[uid] = str(exc)
            return None
        before = state.get(uid, "")
        if not social_calendar.due(social_calendar.load(folder), now, before):
            return None
        config = social_trends.load_config()
        run_id, error = _admit_social(project, *_trends_start(config, now.date()))
        if error:
            _calendar_errors[uid] = error        # tried again next minute
            return None
        try:
            social_calendar.mark_started(path, uid, social_calendar.week(now))
        except Exception as exc:           # nothing ran: close the run, the week stays open
            return _calendar_not_started(run_id, uid, exc)
    # Outside the lock: the job takes it again before the week's scripts.
    try:
        start(_trends_run, run_id, project["id"], folder, project["name"], now.date(), config, uid)
    except Exception as exc:               # nothing ran: close the run, put the week back
        with _calendar_lock:
            try:
                social_calendar.mark_started(path, uid, before)
            except OSError:
                pass
        return _calendar_not_started(run_id, uid, exc)
    _calendar_errors.pop(uid, None)
    return run_id


# --- Results back in (social pipeline SP7, Dan 2026-12-18) ---------------------------

_results_errors: dict[str, str] = {}       # project uid -> why the timer couldn't read results


def _results_tick(project, now: datetime, start) -> int | None:
    """Read the results that have come due, if the project's timeline is on.
    A project that is only busy is tried again next minute without a word."""
    folder, uid = Path(project["path"]), project["uid"]
    if not folder.is_dir():
        return None
    try:
        with _calendar_lock:                    # a timeline saved as off meanwhile is respected
            calendar = social_calendar.load(folder)
            if not calendar.on or calendar.problems or not social_results.due(folder, now):
                _results_errors.pop(uid, None)
                return None
            run_id, error, job = _results_admit(project, now, again=False)
        if not error:
            error = _results_launch(run_id, job, start)
    except Exception as exc:                    # never in the way of the weekly runs
        run_id, error = None, f"the timer failed: {exc}"
    if error:
        if error != BUSY_ERROR:
            _results_errors[uid] = error
        return None
    _results_errors.pop(uid, None)
    return run_id


def _results_admit(project, now: datetime, again: bool) -> tuple[int | None, str, tuple]:
    """Admit a results run and mark its checks as started: (run id, "", the
    job's arguments) or (None, why not, ())."""
    folder, config = Path(project["path"]), social_results.load_config()
    wanted: list = []
    ready: list = []                            # the adapter and its brief, made before anything is marked

    def check() -> str:                         # under admission: nothing else is writing the posts
        if not config.brand_id:
            return "Set brand_id in config/metricool.yaml first."
        try:
            wanted[:] = social_results.due(folder, now, again)
            if not wanted:
                return "No post has results to read now."
            ready[:] = [_results_adapter(config, folder), social_results.brief(wanted, config)]
        except Exception as exc:
            return f"The results check could not be prepared: {exc}"
        return ""
    run_id, error = _admit_social(project, config.agent, config.results_model, f"Results check {now:%Y-%m-%d}",
                                  "Read the numbers of posts that went out 2 or 7 days ago from Metricool.", check)
    if error:
        return None, error, ()
    try:
        social_results.mark_started(wanted, run_id, now)
    except Exception as exc:                    # nothing ran: close the run
        error = f"the check could not be noted on the posts: {exc}"
        with closing(connect(settings.db_path)) as conn:
            fail_run(conn, run_id, error)
        return None, error, ()
    note = f"results: {config.agent} with only {', '.join(config.tool_names())}"
    return run_id, "", (run_id, project["id"], folder, wanted, *ready, note, now)


def _results_adapter(config, folder: Path):
    adapter = copy.copy(adapters[config.agent])
    adapter.run_timeout_s = run_timeout_s(config.agent, CAPABILITIES_FILE)
    adapter.model = config.results_model
    adapter.env = social_schedule.WAIT_FOR_CONNECTOR
    adapter.run_args = config.run_args(social_trends.inherited_grants(social_trends.settings_files(folder)))
    return adapter


def _results_launch(run_id: int, job: tuple, start) -> str:
    """Start the job; if it can't, take the marks back and close the run. "" or why not."""
    try:
        start(_results_run, *job)
        return ""
    except Exception as exc:
        social_results.unmark(job[3], run_id)
        error = f"it could not start: {exc}"
        with closing(connect(settings.db_path)) as conn:
            fail_run(conn, run_id, error)
        return error


def _results_run(run_id: int, project_id: int, folder: Path, wanted: list, adapter, text: str, note: str,
                 now: datetime) -> None:
    """The background job: the read-only run, then the numbers that check out
    into each post. A bad answer changes nothing in results.md."""
    with _holding(project_id):
        execute_run(settings.db_path, run_id, adapter, text, folder, note)
        with closing(connect(settings.db_path)) as conn:
            run = get_run(conn, run_id)
            if run["exit_code"] != 0 or not folder.is_dir():
                return
            answer = social_results.extract(run["stdout"] or "")
            if not answer:
                add_note(conn, run_id, "hub: no results between RESULTS-START and RESULTS-END, so nothing was saved")
                return
            found, problems = social_results.parse(answer, wanted)
            changed: list[Path] = []
            for want in wanted:
                try:
                    with _board_lock:
                        changed += _results_save(want, found.get(want.name, []), run_id, now)
                except (OSError, ValueError) as exc:
                    problems.append(f"{want.name}: not saved: {exc}")
            try:
                commit_paths(folder, changed, f"hub: results of {len(wanted)} post(s) (run {run_id})")
            except (OSError, RunError) as exc:
                problems.append(f"the results were written but not committed: {exc}")
            for problem in problems:
                add_note(conn, run_id, f"hub: {problem}")
    _rescan(project_id, folder)


def _results_save(want, rows: list[dict], run_id: int, now: datetime) -> list[Path]:
    """One post's rows, under _board_lock. Numbers prove it went out, so its
    card moves to Published. Returns the files to commit."""
    has_card = (want.folder / social_content.FILE).is_file()

    def publish(has_numbers: bool) -> None:
        card = social_content.load(want.folder) if has_numbers and has_card else None
        if card is None or card.problems or card.stage not in ("content_ok", "scheduled"):
            return
        if card.stage == "content_ok":
            if not _all_sent(social_post.load(want.folder)):
                return                          # Schedule can still send the rest
            social_content.move(card, "scheduled", "scheduled")     # sent before the hub moved cards itself
        social_content.save(social_content.move(card, "published", "published", run=run_id,
                                                note="Metricool has its numbers"))
    social_results.record(want, rows, run_id, now, then=publish)
    return [want.folder / name for name in (publish_record.STATE_FILE, social_results.FILE)
            + ((social_content.FILE,) if has_card else ())]


def _results_context(project) -> dict:
    try:
        waiting = len(social_results.due(Path(project["path"]), datetime.now(), again=True))
    except (OSError, ValueError):               # a post that can't be read: the timer's error says so
        waiting = 0
    return {"results_waiting": waiting, "results_of": social_results.shown,
            "results_error": _results_errors.get(project["uid"], "")}


@app.post("/projects/{project_id}/results", response_class=HTMLResponse)
def read_results(request: Request, background: BackgroundTasks, project_id: int) -> Response:
    """Read results by hand: also the checks that came back without all their numbers."""
    with closing(connect(settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    run_id, error, job = _results_admit(project, datetime.now(), again=True)
    if error:
        context = {"project": project, **_board_context(project, error)}
        return templates.TemplateResponse(request, "_board.html", context)
    background.add_task(_results_run, *job)
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _calendar_not_started(run_id: int, uid: str, exc: Exception) -> None:
    with closing(connect(settings.db_path)) as conn:
        fail_run(conn, run_id, f"the timer could not start it: {exc}")
    _calendar_errors[uid] = f"the timer could not start it: {exc}"
    return None


def _calendar_loop(stop: threading.Event) -> None:
    """Once a minute, in the laptop's local time, while the hub runs."""
    while not stop.wait(60):
        try:
            _calendar_tick(datetime.now())
        except Exception:                       # never let the timer die
            log.exception("the calendar check failed")


def _calendar_context(project) -> dict:
    folder = Path(project["path"])
    calendar = social_calendar.load(folder)
    try:
        last = social_calendar.read_state(_calendar_state_file()).get(project["uid"], "")
    except social_calendar.StateError as exc:
        last = ""
        _calendar_errors[project["uid"]] = str(exc)
    now = datetime.now()
    upcoming = social_calendar.next_moment(calendar, now, last)
    if social_calendar.due(calendar, now, last):
        upcoming_text = "within a minute (this week hasn't started yet)"
    else:
        upcoming_text = upcoming.strftime("%a %d %b %H:%M") if upcoming else ""
    return {"calendar": calendar, "calendar_days": social_calendar.DAYS, "calendar_last": last,
            "calendar_next": upcoming_text,
            "calendar_error": _calendar_errors.get(project["uid"], "")}


@app.post("/projects/{project_id}/calendar", response_class=HTMLResponse)
async def save_calendar(request: Request, project_id: int) -> HTMLResponse:
    """The board's timeline form: save calendar.yaml, answer with the board."""
    with closing(connect(settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    form = await request.form()
    count = str(form.get("count") or "").strip()
    try:
        count = int(count) if count.isascii() and count.isdigit() else count
    except ValueError:
        pass                                    # check() names it
    data = {"on": form.get("on") == "on", "day": str(form.get("day") or ""), "time": str(form.get("time") or ""),
            "count": count,
            "formats": [str(f) for f in form.getlist("formats")],
            "slots": social_calendar.parse_slots(str(form.get("slots") or ""))}
    error = ""
    try:
        with _calendar_lock:
            social_calendar.save(Path(project["path"]), social_calendar.check(data))
    except social_calendar.CalendarError as exc:
        error = f"Timeline not saved: {exc}"
    except OSError as exc:
        error = f"Timeline not saved: {exc}"
    context = {"project": project, **_board_context(project, error)}
    return templates.TemplateResponse(request, "_board.html", context)


@app.post("/projects/{project_id}/content/{name}/approve", response_class=HTMLResponse)
def approve_script(request: Request, project_id: int, name: str, seen: str = Form("")) -> HTMLResponse:
    """Approve a script: it moves on to Script approved, where Create makes it."""
    return _board_move(request, project_id, name, seen,
                       lambda c: "script_ok" if c.stage == "script" else "(not a script)", "approved")


@app.post("/projects/{project_id}/content/{name}/changes", response_class=HTMLResponse)
def ask_for_changes(request: Request, background: BackgroundTasks, project_id: int, name: str,
                    seen: str = Form(""), note: str = Form("")) -> Response:
    """Ask for changes: the script is written again with Dan's note (SP3). For
    made content (SP5) it is then made again from the new script."""
    with closing(connect(settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    start, args = _changes_start(project, name, seen, note)
    return _start_social_run(request, background, project, *start, _rewrite_run, *args)


def _changes_start(project, name: str, seen: str, note: str, media: str = "") -> tuple[tuple, tuple]:
    """(agent, model, title, description, check) and the job's arguments for a
    rewrite with Dan's note: from the board or the phone bot (SP8), which
    passes `media`, the digest of the made files its message showed."""
    config = social_scripts.load_config()
    note = note.strip()[:2000]

    def check() -> str:
        card = next((c for c in social_content.find(Path(project["path"])) if c.name == name), None)
        if card is None:
            return f"{name} is gone."
        if card.revision != seen:
            return f"{name} changed since this page was opened; here is the board as it is now."
        if card.stage not in ("script", "created"):
            return f"{name} is not waiting for your OK."
        if media and social_create.digest(social_create.content_hashes(card.folder)) != media:
            return f"{name}'s files changed since this page was opened."
        return "" if note else "Say what to change."
    start = (config.agent, config.model, f"Rewrite script {name}", f"Write script {name} again: {note}", check)
    return start, (name, seen, note, config)


def _rewrite_run(run_id: int, project_id: int, folder: Path, name: str, seen: str, note: str, config) -> None:
    """The background job: _rewrite_job(), then made content is made again
    (_chain_create); else the new script, or the old one with why it wasn't
    rewritten, is announced (SP8)."""
    remake, problem = _rewrite_job(run_id, project_id, folder, name, seen, note, config)
    if remake is not None:
        _chain_create(project_id, folder, name, run_id, remake)
    else:
        _announce_card(project_id, folder, name, problem)


def _rewrite_job(run_id: int, project_id: int, folder: Path, name: str, seen: str, note: str,
                 config) -> tuple[str | None, str]:
    """The no-tools run, then the card's files replaced, if the card is still
    as it was when Dan asked. (for made content, the changed line ids: a
    video only remakes their takes; what went wrong)."""
    remake = None
    with _holding(project_id):
        try:
            card = social_content.load(folder / "posts" / name)
            text = social_scripts.change_brief(card, note)
            adapter = _script_adapter(config, folder)
        except Exception as exc:                # whatever it is, never leave the run open
            _fail_unstarted(run_id, project_id, folder, f"the change brief could not be made: {exc}")
            return None, f"the change brief could not be made: {exc}"
        execute_run(settings.db_path, run_id, adapter, text, folder, f"rewrite: {config.agent} with no tools")
        with closing(connect(settings.db_path)) as conn:
            run = get_run(conn, run_id)
            if run["exit_code"] != 0 or not folder.is_dir():
                return None, f"the rewrite failed (run {run_id})"
            drafts, problems = social_scripts.parse(run["stdout"] or "")
            drafts, refused = social_scripts.accept(drafts, 1, [card.format])
            problems += refused
            with _board_lock:          # no Approve or Drop between the check and the write
                card = next((c for c in social_content.find(folder) if c.name == name), None)
                if card is None or card.revision != seen or card.stage not in ("script", "created"):
                    problems = [f"{name} changed while this ran, so it was left as it is"]
                elif drafts:
                    try:
                        before = (card.folder / "script.yaml").read_text(encoding="utf-8") \
                            if card.format == "dan_video" else ""
                        written = social_scripts.rewrite(card, drafts[0], note, run_id)
                        commit_paths(folder, written, f"hub: rewrote script {name} (run {run_id})")
                        if card.stage == "created":
                            after = (card.folder / "script.yaml").read_text(encoding="utf-8") \
                                if card.format == "dan_video" else ""
                            remake = ",".join(social_create.changed_lines(before, after))
                    except (OSError, RunError, ValueError, social_content.ContentError) as exc:
                        problems.append(f"the script was not rewritten or committed: {exc}")
            for problem in problems:
                add_note(conn, run_id, f"hub: {problem}")
    _rescan(project_id, folder)
    return remake, "; ".join(problems)


# --- Create and preview (SP5) ----------------------------------------------------

CREATE_AGENT = "social_create"
CREATE_TOOLS = {"dan_video": ("dan_voice", "dan_video"), "carousel": ("comfyui",)}


def _create_check(project, name: str, seen: str, stages: tuple[str, ...]):
    """check() for a Create run: the card is still as seen, at one of these
    stages, and the tools its format needs are up."""
    def check() -> str:
        card = next((c for c in social_content.find(Path(project["path"])) if c.name == name), None)
        if card is None:
            return f"{name} is gone."
        if card.revision != seen:
            return f"{name} changed since this page was opened; here is the board as it is now."
        if card.problems or card.stage not in stages:
            return f"{name} can't be made now (it is {social_content.LABELS.get(card.stage, card.stage)})."
        down = [t for t in CREATE_TOOLS[card.format] if t not in tools or not tool_health.get(t, False)]
        return f"{', '.join(down)} isn't available right now." if down else ""
    return check


def _admit_create(project, name: str, check) -> tuple[int | None, str]:
    """A Create run (the hub's tools, no agent), or why not."""
    with _admission, closing(connect(settings.db_path)) as conn:
        error = BUSY_ERROR if _busy(conn, project["id"]) else check()
        if error:
            return None, error
        _still_there(conn, project)
        task_id = create_task(conn, project["id"], f"Make content {name}",
                              f"Make the post for {name} from its approved script.", "other", CREATE_AGENT)
        return start_run(conn, task_id, CREATE_AGENT, ""), ""


@app.post("/projects/{project_id}/content/{name}/create", response_class=HTMLResponse)
def create_content(request: Request, background: BackgroundTasks, project_id: int, name: str,
                   seen: str = Form("")) -> Response:
    """Create: make the post from an approved script (or make it again)."""
    with closing(connect(settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    run_id, error = _admit_create(project, name, _create_check(project, name, seen, ("script_ok", "created")))
    if error:
        context = {"project": project, **_board_context(project, error)}
        return templates.TemplateResponse(request, "_board.html", context)
    background.add_task(_create_run, run_id, project_id, Path(project["path"]), name, "")
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _chain_create(project_id: int, folder: Path, name: str, rewrite_run_id: int, remake: str) -> None:
    """After a change to made content: make it again, in this thread. If it
    can't start, the rewrite run's page says why."""
    with closing(connect(settings.db_path)) as conn:
        project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if project is None or Path(project["path"]) != folder:
        return
    card = next((c for c in social_content.find(folder) if c.name == name), None)
    if card is None:
        return
    run_id, error = _admit_create(project, name, _create_check(project, name, card.revision, ("created",)))
    if error:
        with closing(connect(settings.db_path)) as conn:
            add_note(conn, rewrite_run_id, f"hub: the content was not made again: {error}")
        _announce_card(project_id, folder, name, f"the script was rewritten, but not made again: {error}")
        return
    _create_run(run_id, project_id, folder, name, remake)


def _create_run(run_id: int, project_id: int, folder: Path, name: str, remake: str) -> None:
    """The background job: _create_job(), then the made content is announced
    (SP8), or what was made before with why it wasn't made again."""
    _announce_card(project_id, folder, name, _create_job(run_id, project_id, folder, name, remake))


def _create_job(run_id: int, project_id: int, folder: Path, name: str, remake: str) -> str:
    """The Create tool run (recorded like any tool run), then the card moves
    to Created, if it is still where it was. What went wrong, or ""."""
    problem = ""
    with _holding(project_id):
        try:
            card = social_content.load(folder / "posts" / name)
            creator = social_create.Create(lambda tool: _tool_for_run(tool) if tool in tools else None,
                                           social_create.load_config())
            params = f"post={name}" + (f"\nremake={remake}" if remake else "")
        except Exception as exc:                # never leave the run open
            _fail_unstarted(run_id, project_id, folder, f"Create could not start: {exc}")
            return f"Create could not start: {exc}"
        execute_run(settings.db_path, run_id, creator, params, folder, f"create: {card.format}")
        with closing(connect(settings.db_path)) as conn:
            run = get_run(conn, run_id)
            if run["exit_code"] != 0 or not folder.is_dir():
                return f"making it failed (run {run_id})"
            with _board_lock:
                card = next((c for c in social_content.find(folder) if c.name == name), None)
                if card is None or card.stage not in ("script_ok", "created"):
                    problem = f"{name} moved while this ran, so it stays where it is"
                else:
                    post = card.folder / social_post.FILE
                    before = post.read_text(encoding="utf-8") if post.is_file() and not post.is_symlink() else None
                    try:
                        event = "created" if card.stage == "script_ok" else "made again"
                        note = _first_slot(folder, card)
                        try:
                            social_content.save(social_content.move(card, "created", event,
                                                                    note=f"run {run_id}{note}"))
                        except BaseException:           # the slot isn't kept for a card that didn't move
                            if before is not None:
                                social_content.write_file(card.folder, social_post.FILE, before)
                            raise
                        commit_paths(folder, [card.folder / social_content.FILE, card.folder / social_post.FILE],
                                     f"hub: {name} made (run {run_id})")
                    except (OSError, RunError, social_content.ContentError, social_slots.SlotError) as exc:
                        problem = f"the card was not moved to Created: {exc}"
                if problem:
                    add_note(conn, run_id, f"hub: {problem}")
    _rescan(project_id, folder)
    return problem


def _first_slot(folder: Path, card) -> str:
    """A post made without a time gets the timeline's next free slot (SP6).
    Returns a note for the card's history ("" if it kept its time or none is free)."""
    if social_post.publish_time(social_post.load(card.folder)) is not None:
        return ""
    now = datetime.now()
    found = social_slots.free(social_calendar.load(folder).slots, now, social_slots.taken(folder, card.name), 1)
    if not found:
        return ", no free slot: set a time"
    social_slots.set_time(card, found[0])
    return f", time {found[0]:%a %d %b %H:%M}"


@app.post("/projects/{project_id}/content/{name}/time", response_class=HTMLResponse)
def set_post_time(request: Request, project_id: int, name: str, seen: str = Form(""),
                  when: str = Form("")) -> HTMLResponse:
    """Set when a made post goes out: a free slot or a typed time (SP6). Not
    once it is in Metricool. The content approval stays: it leaves time out."""
    with closing(connect(settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    error = ""
    with _admission, _board_lock:
        with closing(connect(settings.db_path)) as conn:
            busy = _busy(conn, project_id)
        card = next((c for c in social_content.find(Path(project["path"])) if c.name == name), None)
        if card is None:
            raise HTTPException(status_code=404, detail="No such content")
        if card.revision != seen:
            error = f"{name} changed since this page was opened; here is the board as it is now."
        elif busy:
            error = BUSY_ERROR
        elif card.problems or card.stage not in ("created", "content_ok"):
            error = f"{name}'s time can't be set now (it is {social_content.LABELS.get(card.stage, card.stage)})."
        elif publish_record.scheduled(card.folder):
            error = f"{name} is in Metricool; change its time there."
        else:
            try:
                when_at = social_slots.parse(when, datetime.now())
                if when_at in social_slots.taken(Path(project["path"]), name):
                    raise social_slots.SlotError(f"another post already goes out at {when_at:%a %d %b %H:%M}")
                social_slots.apply(card, when_at)
            except (social_slots.SlotError, social_content.ContentError, OSError) as exc:
                error = f"Time not set: {exc}"
    context = {"project": project, **_board_context(project, error)}
    return templates.TemplateResponse(request, "_board.html", context)


@app.post("/projects/{project_id}/calendar/best-times", response_class=HTMLResponse)
def use_best_times(request: Request, project_id: int) -> HTMLResponse:
    """Make the newest trend brief's best times the timeline's slots (SP6)."""
    with closing(connect(settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    folder, error = Path(project["path"]), ""
    best = _best_times(folder)
    try:
        if not best:
            raise social_calendar.CalendarError("the newest trend brief has no best times")
        with _calendar_lock:
            calendar = social_calendar.load(folder)
            if calendar.problems:
                raise social_calendar.CalendarError(calendar.problems[0])
            data = dataclasses.asdict(calendar)
            data.pop("problems")
            data["slots"] = best
            social_calendar.save(folder, social_calendar.check(data))
    except (social_calendar.CalendarError, OSError) as exc:
        error = f"Slots not changed: {exc}"
    context = {"project": project, **_board_context(project, error)}
    return templates.TemplateResponse(request, "_board.html", context)


def _best_times(folder: Path) -> list[str]:
    found = social_trends.briefs(folder)
    try:
        return social_slots.best_times(found[0].read_text(encoding="utf-8")) if found else []
    except (OSError, ValueError):
        return []


def _slot_choices(project):
    """For a card: its time and the timeline's free slots, as (value, label)."""
    folder = Path(project["path"])
    slots, now = social_calendar.load(folder).slots, datetime.now()

    def choices(card) -> list[tuple[str, str]]:
        current = social_post.publish_time(social_post.load(card.folder)) \
            if (card.folder / social_post.FILE).is_file() else None
        found = social_slots.free(slots, now, social_slots.taken(folder, card.name))
        times = ([current] if current else []) + [t for t in found if t != current]
        return [(t.isoformat(timespec="seconds"), f"{social_slots.local(t):%a %d %b %H:%M}") for t in times]
    return choices


@app.post("/projects/{project_id}/content/{name}/approve-content", response_class=HTMLResponse)
def approve_content(request: Request, project_id: int, name: str, seen: str = Form(""),
                    media: str = Form("")) -> HTMLResponse:
    """Approve made content: exactly the media and captions Dan saw."""
    return _board_move(request, project_id, name, seen, _content_ok(project_id, name, media), "content approved")


def _content_ok(project_id: int, name: str, media: str):
    """to_of() for approving made content, from the board or the phone bot
    (SP8): the files Dan saw (`media`, their hashes) are recorded; Schedule
    refuses them changed."""
    def to_of(card) -> str:            # called under _admission and _board_lock
        if card.stage == "content_ok" and not _content_refusal(card.folder):
            return "(already approved)"
        if card.stage not in ("created", "content_ok"):
            return "(not made)"
        with closing(connect(settings.db_path)) as conn:
            if _busy(conn, project_id):
                raise _Refuse(BUSY_ERROR)
        shown = social_create.preview(card.folder)
        hashes = social_create.content_hashes(card.folder)     # recorded as they are compared
        if not shown["ready"] or social_create.digest(hashes) != media:
            raise _Refuse(f"{name}'s files changed since this page was opened. Look them over again.")
        if shown["stale"]:
            raise _Refuse(f"{name}'s script changed since it was made. Make it again first.")
        if shown["problems"]:
            raise _Refuse(f"{name} has problems to fix first: {'; '.join(shown['problems'])}")
        publish_record.approve_content(card.folder, hashes, datetime.now(timezone.utc))
        return "content_ok"
    return to_of


class _Refuse(Exception):
    """A board move refused, with the reason to show."""


@app.post("/projects/{project_id}/content/{name}/pick", response_class=HTMLResponse)
def pick_slide(request: Request, project_id: int, name: str, media: str = Form(""),
               slide: int = Form(0), version: int = Form(0)) -> HTMLResponse:
    """Pick which version is a carousel slide, until the content is approved."""
    with closing(connect(settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    error = ""
    with _admission, _board_lock:
        with closing(connect(settings.db_path)) as conn:
            busy = _busy(conn, project_id)
        card = next((c for c in social_content.find(Path(project["path"])) if c.name == name), None)
        if card is None:
            raise HTTPException(status_code=404, detail="No such content")
        if busy:
            error = BUSY_ERROR
        elif card.stage != "created" or card.format != "carousel":
            error = f"{name} isn't a made carousel waiting for your OK."
        elif social_create.preview(card.folder).get("digest") != media:
            error = f"{name}'s files changed since this page was opened; here is the board as it is now."
        else:
            try:
                social_create.pick(card.folder, slide, version)
            except (social_create.CreateError, OSError) as exc:
                error = str(exc)
    context = {"project": project, **_board_context(project, error), "open_preview": name}
    return templates.TemplateResponse(request, "_board.html", context)


@app.post("/projects/{project_id}/content/{name}/drop", response_class=HTMLResponse)
def drop_content(request: Request, project_id: int, name: str, seen: str = Form(""),
                 note: str = Form("")) -> HTMLResponse:
    """Drop a card (not once it is in Metricool). The note is kept in its history."""
    return _board_move(request, project_id, name, seen, lambda c: social_content.DROPPED, "dropped", note)


@app.post("/projects/{project_id}/content/{name}/restore", response_class=HTMLResponse)
def restore_content(request: Request, project_id: int, name: str, seen: str = Form("")) -> HTMLResponse:
    """Put a dropped card back in the stage it was dropped from."""
    return _board_move(request, project_id, name, seen,
                       lambda c: social_content.restore_to(c) or "(not dropped)", "restored",
                       after=_release_taken_time)


def _release_taken_time(card) -> str:
    """After a restore (under _board_lock): a time another post took while this
    one was dropped is cleared, so two posts never share one. Says so."""
    if not (card.folder / social_post.FILE).is_file() or publish_record.scheduled(card.folder):
        return ""
    when = social_post.publish_time(social_post.load(card.folder))
    if when is None or when not in social_slots.taken(card.folder.parent.parent, card.name):
        return ""
    social_slots.clear_time(card)
    return f"{card.name} is back, but another post took its time {when:%a %d %b %H:%M}: pick a new one."


@app.post("/projects/{project_id}/posts/{name}/schedule", response_class=HTMLResponse)
def schedule_post(request: Request, background: BackgroundTasks, project_id: int, name: str,
                  digest: str = Form("")) -> Response:
    """Schedule: Dan approves exactly the files he saw (their hashes went
    into the form). The hub records that approval first, then starts the
    schedule run (app/social_schedule.py) and goes to its run page."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        busy = _busy(conn, project_id)
    if project["type"] != SOCIAL_TYPE:
        raise HTTPException(status_code=404, detail="Not a social project")
    package = next((p for p in social_post.find(Path(project["path"])) if p.name == name), None)
    if package is None:
        raise HTTPException(status_code=404, detail="No such post")
    row = publish_record.row(package)
    config = social_schedule.load_config()
    if not row["can_schedule"]:
        error = "It is already in Metricool." if row["scheduled"] else "Fix the problems first."
    elif digest != row["digest"]:
        error = "The files changed since this page was opened. Look them over again."
    elif _content_refusal(package.folder):
        error = _content_refusal(package.folder)
    elif drive().status() != "connected":
        error = "Connect Google Drive in Settings > Agents and tools first: Metricool takes media as links."
    elif not config.brand_id:
        error = "Set brand_id in config/metricool.yaml first."
    elif config.agent not in adapters or not health.get(config.agent, False):
        error = f"{config.agent} isn't available right now, and only it has the Metricool connector."
    elif busy:
        error = "This project already has a run in progress. Wait for it to finish."
    else:
        error = None
    if error:
        context = {"project": project, "post": row, "post_error": error}
        return templates.TemplateResponse(request, "_publish_row.html", context)
    posts = social_schedule.pending(
        social_post.metricool_posts(package, {f: f for f in social_post.files(package)}), row["scheduled"])
    with _admission, _board_lock, closing(connect(settings.db_path)) as conn:
        _still_there(conn, project)
        if _busy(conn, project_id) or _dropped(package.folder) or _content_refusal(package.folder):
            error = (BUSY_ERROR if _busy(conn, project_id) else _content_refusal(package.folder)
                     or "It was dropped on the Content board. Restore it first.")
            context = {"project": project, "post": row, "post_error": error}
            return templates.TemplateResponse(request, "_publish_row.html", context)
        approval = publish_record.approve(package.folder, row["hashes"], posts, datetime.now(timezone.utc))
        task_id = create_task(conn, project_id, f"Schedule {name} in Metricool",
                              f"Schedule post {name}: {', '.join(row['to_send'])}.", "other", config.agent)
        run_id = start_run(conn, task_id, config.agent, config.model)
    background.add_task(_schedule_run, run_id, project_id, Path(project["path"]), package,
                        row["scheduled"], config, approval)
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _schedule_run(run_id: int, project_id: int, folder: Path, package, done: list[dict], config,
                  approval: dict) -> None:
    """The background job: copy the post's files once (social_post.snapshot),
    check the copy against the click's approval, share the media on Drive and
    build the Metricool posts from that copy only, run the agent with only
    the Metricool tools, then record its result lines. Never retries. An edit
    to the real folder at any point after the click can't be sent. `approval`
    is this click's own, never re-read from the folder. The project is held
    (_holding) until the results are saved, so nothing can change the post
    between Metricool's answer and its record."""
    with _holding(project_id):
        _schedule_job(run_id, project_id, folder, package, done, config, approval)


def _schedule_job(run_id: int, project_id: int, folder: Path, package, done: list[dict], config,
                  approval: dict) -> None:
    try:
        with tempfile.TemporaryDirectory(prefix="hub-schedule-", ignore_cleanup_errors=True) as scratch:
            posts = _schedule_copy(run_id, folder, package, Path(scratch), approval, done, config)
    except Exception as exc:                    # the temporary folder itself: never leave the run open
        _fail_unstarted(run_id, project_id, folder, f"the files could not be copied to check: {exc}")
        return
    if posts is None:                           # stopped, and the run already says why
        return
    adapter = copy.copy(adapters[config.agent])
    adapter.run_timeout_s = run_timeout_s(config.agent, CAPABILITIES_FILE)
    adapter.model = config.model
    adapter.run_args = config.run_args()
    adapter.env = social_schedule.WAIT_FOR_CONNECTOR
    note = f"schedule run: {config.agent} with only {', '.join(config.tool_names())}"
    execute_run(settings.db_path, run_id, adapter, social_schedule.brief(package.name, posts, config), folder, note)
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
    found = social_schedule.results(run["stdout"] or "")
    publish_record.add_results(package.folder, found, run_id, datetime.now(timezone.utc))
    _card_scheduled(package, run_id)
    _rescan(project_id, folder)


def _all_sent(package) -> bool:
    """Every network of the post is in Metricool."""
    sent = {str(n) for post in publish_record.scheduled(package.folder) for n in post.get("networks") or []}
    return set(package.networks) <= sent


def _card_scheduled(package, run_id: int) -> None:
    """Once every network of a board post is in Metricool, its card moves to
    Scheduled (a part that failed keeps it where Schedule can send the rest)."""
    if not (package.folder / social_content.FILE).is_file() or not _all_sent(package):
        return
    try:
        with _board_lock:
            card = social_content.load(package.folder)
            if card.stage == "content_ok":
                social_content.save(social_content.move(card, "scheduled", "scheduled", run=run_id))
    except (OSError, social_content.ContentError) as exc:
        with closing(connect(settings.db_path)) as conn:
            add_note(conn, run_id, f"hub: it is in Metricool, but its card was not moved: {exc}")


def _schedule_copy(run_id: int, folder: Path, package, scratch: Path, approval: dict, done: list[dict],
                   config) -> list[dict] | None:
    """Copy the post's files into `scratch`, check both approvals against that
    one copy, share it on Drive and build the posts from it. None (with the
    run finished) if anything stops it."""
    try:
        copy_of = social_post.snapshot(social_post.load(package.folder), scratch)
        if approval.get("hashes") != social_post.fingerprint(copy_of):
            raise OSError("the files changed after Schedule was clicked")
        refusal = _content_refusal(package.folder, files=scratch)
        if refusal:
            raise OSError(f"the Content board says: {refusal.rstrip('.')}")
    except (OSError, ValueError) as exc:        # gone, unreadable or changed: not what was approved
        execute_run(settings.db_path, run_id, _Refused(config.agent, f"{exc}; nothing was sent. "
                    "Look the files over and schedule again."), SCHEDULE_CHANGED, folder)
        return None
    try:
        links = social_schedule.share_media(copy_of, drive())
        return social_schedule.pending(social_post.metricool_posts(copy_of, links), done)
    except (gdrive.DriveError, OSError) as exc:
        execute_run(settings.db_path, run_id, _Refused(config.agent, f"Google Drive: {exc}"),
                    SCHEDULE_STOPPED, folder)
        return None


@dataclasses.dataclass
class _Refused:
    """Stands in for the agent when the run stops before it (exit code 1)."""
    name: str
    message: str

    def run(self, brief: str, workdir: Path):
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=0,
                         exit_code=1, stdout="", stderr=self.message)


def _project_goal(project) -> str:
    try:
        data = yaml.safe_load((Path(project["path"]) / "project.yaml").read_text(encoding="utf-8"))
        return str((data or {}).get("goal") or "")
    except (OSError, yaml.YAMLError):
        return ""


def _menus_context(project) -> dict:
    """The Play menu, the Build menu (Android builds) and the app's version."""
    choices = _play_choices(project)
    return {"play_choices": [c for c in choices if not launch.is_build(c.key)],
            "build_choices": [c for c in choices if launch.is_build(c.key)],
            "android_version": _android_version(project, choices)}


def _play_choices(project) -> list:
    """The project's Play menu (app/launch.py). The Android builds are
    offered only while the android_build tool is loaded."""
    folder = Path(project["path"])
    # The Python tool, not a recipe that happens to share its name.
    signing_problem = getattr(tools.get("android_build"), "signing_problem", None)
    android = callable(signing_problem)
    problem = signing_problem(folder) if android and launch.has_android(folder) else ""
    windows = getattr(tools.get("windows_build"), "problem", None)    # the Python tool, not a recipe
    found = launch.choices(folder, project["uid"], launch.godot_program(CAPABILITIES_FILE),
                           android_tool=android, aab_problem=problem,
                           windows_problem=windows(folder) if callable(windows) else None,
                           windows_tool=callable(windows))
    for choice in found:            # T4: Make it ... is a button where a recipe covers this kind of app
        if choice.key in MAKE_KEYS and build_targets is not None and build_targets.ways(MAKE_KEYS[choice.key], launch.app_kind(folder),
                                                          BUILD_TARGETS_FILE):
            choice.problem = ""
    return found


MAKE_KEYS = {launch.MAKE_ANDROID: "android", launch.MAKE_WINDOWS: "windows"}


def _make_offered(project, target: str) -> tuple[str, list] | None:
    """The app kind and the ways, while the Build menu offers Make it ... for target."""
    folder = Path(project["path"])
    key = {target: key for key, target in MAKE_KEYS.items()}.get(target)
    if build_targets is None or key is None or key not in {c.key for c in _play_choices(project) if not c.problem}:
        return None
    kind = launch.app_kind(folder)
    found = build_targets.ways(target, kind, BUILD_TARGETS_FILE)
    return (kind, found) if found else None


@app.post("/projects/{project_id}/make/{target}/ask", response_class=HTMLResponse)
def make_target_panel(request: Request, project_id: int, target: str) -> HTMLResponse:
    """T4: the confirm for Make it an Android / Windows app. With more than one
    way, Qwen (free) recommends one first; Dan picks and confirms. A POST:
    it runs the local model, so the same-origin check covers it."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    offered = _make_offered(project, target)
    if offered is None:
        return HTMLResponse('<span class="error" role="alert">That can&#39;t be offered now.</span>')
    kind, ways = offered
    if len(ways) == 1:
        pick = build_targets.default_pick(ways, "")
    elif not _qwen_up():
        pick = build_targets.default_pick(ways, "Qwen isn't running, so this is the usual choice.")
    else:
        folder = Path(project["path"])
        answer = _ask_qwen(build_targets.question(target, kind, ways, folder), folder)
        pick = build_targets.read_pick(answer.stdout if answer.exit_code == 0 else "", ways) or \
            build_targets.default_pick(ways, "Qwen gave no clear answer, so this is the usual choice.")
    return templates.TemplateResponse(request, "_make_target.html", {
        "project": project, "target": target, "target_name": build_targets.TARGETS[target],
        "kind": kind, "ways": ways, "pick": pick})


@app.post("/projects/{project_id}/make/{target}", response_class=HTMLResponse)
def make_target(background: BackgroundTasks, project_id: int, target: str, way: str = Form("")) -> Response:
    """T4: start the agent task for the chosen way (uses tokens)."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    offered = _make_offered(project, target)
    chosen = next((w for w in offered[1] if w.id == way), None) if offered else None
    if chosen is None:
        return HTMLResponse('<span class="error" role="alert">That can&#39;t be started now.</span>')
    run_id, plan = _start_task(background, project, build_targets.task(target, chosen))
    if run_id is None:
        return HTMLResponse(f'<span class="error" role="alert">{escape(plan["error"])}</span>')
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _gradle_dir(project) -> str:
    """Where the project's Android Gradle build is (launch.android_dir)."""
    return launch.android_dir(Path(project["path"])) or launch.ANDROID_DIR


def _android_version(project, choices: list | None = None):
    """The app's version for the Play menu, while it offers Android builds
    (choices: the menu, when the caller already has it)."""
    choices = _play_choices(project) if choices is None else choices
    if android_version is None or not any(c.key.startswith("android:") for c in choices):
        return None
    try:
        return android_version.read(Path(project["path"]), _gradle_dir(project))
    except android_version.VersionError:      # the file can't be read: no line, no form
        return None


@app.post("/projects/{project_id}/android-version", response_class=HTMLResponse)
def set_android_version(request: Request, project_id: int, code: str = Form(""),
                        name: str = Form("")) -> HTMLResponse:
    """Set versionCode and versionName in the app's own file (pubspec.yaml or
    android/app/build.gradle), e.g. to match the Play Console. The snapshot
    commit before the next run records it."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    # Read, check and write under the lock, so neither a build nor another
    # save touches the file in between. A quick file edit, never a build.
    with _admission, closing(connect(settings.db_path)) as conn:
        _still_there(conn, project)
        busy = _busy(conn, project_id)
        version = _android_version(project)
        error = ""
        if version is None:
            error = "This project has no Android version to set."
        elif busy:
            error = "Wait for the running task to finish: a build may be changing the version."
        else:
            try:
                version = android_version.write(Path(project["path"]), int(code.strip()), name.strip(),
                                                _gradle_dir(project))
            except ValueError as exc:      # int() or VersionError
                error = (str(exc) if isinstance(exc, android_version.VersionError)
                         else "versionCode must be a whole number.")
    context = {"project": project, "android_version": version, "version_error": error,
               "version_saved": not error}
    return templates.TemplateResponse(request, "_android_version.html", context)


@app.post("/projects/{project_id}/android/wrapper", response_class=HTMLResponse)
def add_gradle_wrapper(project_id: int) -> Response:
    """T1: put the standard Gradle wrapper where the Android app is, so its
    build buttons work. Free, no agent; only while the Build menu offers it,
    never over a file, never while a run or plan is going."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    tool = tools.get("android_build")
    folder = Path(project["path"])
    with _admission, closing(connect(settings.db_path)) as conn:
        _still_there(conn, project)
        if _busy(conn, project_id):
            return HTMLResponse(escape(BUSY_ERROR))
        gradle_dir = launch.android_dir(folder)       # checked here, in the lock, just before writing
        if (gradle_dir is None or not hasattr(tool, "gradle_version")
                or launch.ADD_WRAPPER not in {c.key for c in _play_choices(project)}):
            return HTMLResponse("The Gradle wrapper can't be added here.")
        try:
            android_build.add_wrapper(folder, gradle_dir,
                                      android_build.gradle_for(folder / gradle_dir, tool.gradle_version))
        except (ParamError, OSError) as exc:
            return HTMLResponse(escape(f"Not added: {exc}"))
        scan_project(conn, project_id, folder)
    return Response(headers={"HX-Refresh": "true"})


@app.post("/projects/{project_id}/launch", response_class=HTMLResponse)
def launch_game(background: BackgroundTasks, project_id: int, key: str = Form("")) -> Response:
    """Start what the Play menu offers (v0.4 L2): Godot, its editor, or a
    build, detached; an Android build is a tool task, and the page goes to
    its run. Only a choice the menu offers for this folder, without a
    problem, runs."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    folder = Path(project["path"])
    offered = {c.key: c for c in _play_choices(project) if not c.problem}
    task = launch.build_task(key, launch.android_dir(folder) or launch.ANDROID_DIR) if key in offered else None
    if key == launch.WINDOWS_BUILD and key in offered:
        task = launch.windows_task(windows_build.kind_of(folder) or "")
    if task is not None:
        run_id, plan = _start_task(background, project, task)
        if run_id is None:
            return HTMLResponse(f'<span class="error" role="alert">{escape(plan["error"])}</span>')
        return Response(headers={"HX-Redirect": f"/runs/{run_id}"})
    args = launch.command(folder, key, launch.godot_program(CAPABILITIES_FILE)) if key in offered else None
    if args is None:
        return HTMLResponse('<span class="error" role="alert">That can&#39;t be started now.</span>')
    try:
        launch.start(args, folder)
    except OSError as exc:
        return HTMLResponse(f'<span class="error" role="alert">Could not start it: {escape(str(exc))}</span>')
    return HTMLResponse(f'<span class="muted">Started: {escape(offered[key].label)}. '
                        'It opens in its own window.</span>')


@app.get("/projects/{project_id}/play/{rel:path}")
def play_game(project_id: int, rel: str = "") -> FileResponse:
    """The project's web game over localhost (v0.4 W3): only files inside
    the project folder, never .git or runs/. Not cached, so a run's
    changes show on reload."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    path = play.play_file(Path(project["path"]), rel)
    if path is None:
        raise HTTPException(status_code=404, detail="No such file in the game")
    return FileResponse(path, media_type=play.media_type(path), headers={"Cache-Control": "no-store"})


@app.get("/projects/{project_id}/printer", response_class=HTMLResponse)
def printer_status(request: Request, project_id: int) -> HTMLResponse:
    """The printer's live state for the project page (read-only, polled)."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    if not _has_printer(project):
        raise HTTPException(status_code=404)
    context = {"project": project, "printer": tools["printer"].status()}
    return templates.TemplateResponse(request, "_printer.html", context)


@app.post("/projects/{project_id}/agent-tools", response_class=HTMLResponse)
def set_agent_tools(request: Request, project_id: int, on: str = Form("")) -> HTMLResponse:
    """Turn Agent tools (the hub's MCP server) on or off for a project."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    folder = Path(project["path"])
    error = None
    try:
        if not folder.is_dir():
            raise ValueError(f"The project folder is missing: {folder}")
        (mcp_config.enable if on == "1" else mcp_config.disable)(folder)
    except (OSError, ValueError) as exc:
        error = str(exc)
    context = {"project": project, **_agent_tools_context(project), "agent_tools_error": error}
    return templates.TemplateResponse(request, "_agent_tools.html", context)


@app.post("/projects/{project_id}/brief", response_class=HTMLResponse)
def preview_brief(
    request: Request,
    project_id: int,
    title: str = Form(""),
    description: str = Form(""),
    type: str = Form("code"),
    agent: str = Form(AUTO),
    model: str = Form(""),
    follows_run_id: str = Form(""),
    quality: str = Form(""),
) -> HTMLResponse:
    """Route and pack a task without sending it; htmx swaps in the preview."""
    form = {
        "title": title, "description": description, "type": type,
        "agent": agent, "model": model, "follows": follows_run_id, "quality": quality,
    }
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        plan = _plan_task(conn, project, form)
    context = {"project": project, **plan, **_task_context(form, project)}
    return templates.TemplateResponse(request, "_task.html", context)


@app.post("/projects/{project_id}/tool-params", response_class=HTMLResponse)
def rewrite_tool_params(
    request: Request,
    project_id: int,
    title: str = Form(""),
    description: str = Form(""),
    type: str = Form("other"),
    agent: str = Form(AUTO),
    model: str = Form(""),
    follows_run_id: str = Form(""),
    quality: str = Form(""),
) -> HTMLResponse:
    """Rewrite with Qwen: plain words to the tool's name=value parameters
    (app/tool_rewrite.py). The form comes back with the new description and
    its preview; nothing is sent."""
    form = {
        "title": title, "description": description, "type": type,
        "agent": agent, "model": model, "follows": follows_run_id, "quality": quality,
    }
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        followed, _ = _followed_run(conn, project_id, follows_run_id)
    error = None
    if agent not in tools:
        error = "Rewrite with Qwen is for tools; pick one as the agent."
    elif not _qwen_up():
        error = "Ollama is not running, so Qwen can't rewrite this. Write one name=value per line."
    elif not description.strip():
        error = "Write what you want first."
    else:
        previous = _previous_params(project, followed) if followed and followed["agent"] == agent else ""
        tool_help = help_text(tools[agent])
        brief = tool_rewrite.rewrite_brief(agent, tool_help, previous, description)
        result = _ask_qwen(brief, Path(project["path"]))
        try:
            if result.exit_code != 0:
                raise ParamError(f"Qwen failed (exit code {result.exit_code}): {result.stderr.strip()[:300]}")
            form["description"] = tool_rewrite.merge(previous, result.stdout, description)
        except ParamError as exc:
            error = f"{exc}. Try again, or write one name=value per line."
    with closing(connect(settings.db_path)) as conn:
        plan = _plan_task(conn, project, form)
    if error:
        plan |= {"error": error, "command": None, "rewrite": False}
    context = {"project": project, **plan, **_task_context(form, project)}
    return templates.TemplateResponse(request, "_task.html", context)


@app.post("/projects/{project_id}/tasks", response_class=HTMLResponse)
def send_task(
    request: Request,
    background: BackgroundTasks,
    project_id: int,
    title: str = Form(""),
    description: str = Form(""),
    type: str = Form("code"),
    agent: str = Form(AUTO),
    model: str = Form(""),
    follows_run_id: str = Form(""),
    quality: str = Form(""),
    error_slot: str = Form(""),
) -> Response:
    """Create the task, start its run in the background, go to the run page.
    A form with `error_slot` (the Ideas forms) gets a refusal in that element,
    so its draft and buttons stay; others get the task form back."""
    form = {
        "title": title, "description": description, "type": type,
        "agent": agent, "model": model, "follows": follows_run_id, "quality": quality,
    }
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    if not getattr(tools.get(agent), "in_plans", True) and request.headers.get("HX-Request") != "true":
        raise HTTPException(status_code=403, detail="Run the installer from the hub's own pages")
    run_id, plan = _start_task(background, project, form)
    if run_id is None and re.fullmatch(r"idea-error-(new|[0-9]+)", error_slot):
        return HTMLResponse(escape(plan["error"]),
                            headers={"HX-Retarget": f"#{error_slot}", "HX-Reswap": "innerHTML"})
    if run_id is None:
        context = {"project": project, **plan, "brief": None, **_task_context(form, project)}
        return templates.TemplateResponse(request, "_task.html", context)
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def task_form(title: str, description: str = "", type: str = "code", agent: str = AUTO,
              model: str = "", follows: str = "", quality: str = "") -> dict:
    """A task form with the web form's defaults, for callers without one (the
    phone bot, PA1). Agent `auto` lets routing choose."""
    return {"title": title, "description": description, "type": type, "agent": agent,
            "model": model, "follows": follows, "quality": quality}


def _start_task(background: BackgroundTasks, project, form: dict,
                expect_agent: str | None = None, answers: int | None = None,
                plan_owned: bool = False) -> tuple[int | None, dict]:
    """Create the task and start its run in the background: (run id, plan),
    or (None, plan) with plan["error"] saying why not. `form` is a full task
    form (see `task_form()`); `background` is anything with FastAPI's
    `add_task(fn, *args)`, so it also works outside a request. Raises
    HTTPException(404) if the project was deleted or moved meanwhile.
    `expect_agent` (the phone's Start): refuse if routing now picks another.
    `answers`: the run whose questions this task answers (R3).
    `plan_owned`: a running plan holds the project and starts this run itself
    (M2's fix of a failed step), so its busy state doesn't count."""
    project_id = project["id"]
    title, description = form["title"], form["description"]
    with closing(connect(settings.db_path)) as conn:
        plan = _plan_task(conn, project, form)
        if not plan["error"] and watch.is_watch_only(get_project(conn, project_id)):
            plan["error"] = WATCH_ONLY_ERROR
        if not plan["error"] and not plan_owned and _busy(conn, project_id):
            plan["error"] = BUSY_ERROR
        chosen = plan["route"].agent if plan["route"] is not None else form["agent"]
        if not plan["error"] and expect_agent is not None and chosen != expect_agent:
            plan["error"] = f"{ROUTE_CHANGED} now {chosen}, not {expect_agent}. Send it again."
        if plan["error"]:
            return None, plan
        route = plan["route"]
        # Resolved before the run is recorded: a Recheck may reload recipes meanwhile.
        runner = tools.get(route.agent) or adapters.get(route.agent)
        if runner is None:
            return None, plan | {"error": f"{route.agent} is gone (recipes.yaml changed?). Press Recheck."}
        # A tool gets the task's parameters (with the quality setting's), not a packed brief.
        text = plan["brief"].text if plan["brief"] is not None else plan["params"]
        follows = plan["followed"]["id"] if plan["followed"] is not None else None
        with _admission:
            _still_there(conn, project)
            if not plan_owned and _busy(conn, project_id):
                return None, plan | {"error": BUSY_ERROR}
            task_id = create_task(conn, project_id, title, description, form["type"], form["agent"], follows)
            run_id = start_run(conn, task_id, route.agent, plan["model"], plan.get("may_ask", False), answers)
    note = "; ".join([route.reason, *route.skipped, *plan["model_notes"], f"quality: {plan['quality']}"])
    try:
        adapter = _prepared(runner, route.agent, plan["model"], project)
    except Exception as exc:        # the run is recorded: never leave the project busy
        with closing(connect(settings.db_path)) as conn:
            fail_run(conn, run_id, f"the run could not be set up ({exc})")
        return None, plan | {"error": f"The run could not be set up: {exc}"}
    error = _schedule(background, run_id, _run_and_rescan, run_id, project_id, adapter, text,
                      Path(project["path"]), note, not form.get("quiet"))
    if error:
        return None, plan | {"error": error}
    return run_id, plan


def _prepared(runner, agent: str, model, project):
    """A copy of the agent or tool, set up for this run (so its settings
    never leak into another)."""
    adapter = copy.copy(runner)
    adapter.run_timeout_s = (run_timeout_s(agent, CAPABILITIES_FILE) if agent in adapters
                             else timeout_s(agent, CAPABILITIES_FILE))
    if agent in adapters:
        adapter.model = model
        if _agent_tools_on(Path(project["path"])):
            mcp_config.refresh(Path(project["path"]))
            adapter.run_args = [*adapter.run_args, *mcp_config.agent_args(agent, Path(project["path"]))]
        _grant_access(adapter, agent, project)
    return adapter


def _schedule(background, run_id: int, fn, *args) -> str | None:
    """Hand a recorded run's job to `background`. If that fails, end the run
    as failed (so the project is not left busy) and say why."""
    try:
        background.add_task(fn, *args)
    except Exception as exc:
        with closing(connect(settings.db_path)) as conn:
            fail_run(conn, run_id, f"the run could not be started ({exc})")
        return f"The run could not be started: {exc}"
    return None


@app.post("/projects/{project_id}/pipeline", response_class=HTMLResponse)
async def run_pipeline(request: Request, background: BackgroundTasks, project_id: int) -> Response:
    """Run the project type's pipeline (v0.3 step 5): each ready step as a
    tool run, in order, stopping at the first failure."""
    form = {key: str(value) for key, value in (await request.form()).items()}
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        context = _pipeline_context(project, form)
        title = form.get("title", "").strip() or "Pipeline"
        settings_quality = quality.load(QUALITY_FILE)
        position = settings_quality.pick(None)
        steps = [(step.tool, settings_quality.tool_params(step.tool, form.get(f"params_{step.tool}", ""), position))
                 for step in context["pipeline_steps"] if step.state == "ready"]
        error = _pipeline_error(conn, project, context["pipeline_steps"], steps)
        if error:
            context = {"project": project, **context, "pipeline_error": error}
            return templates.TemplateResponse(request, "_pipeline.html", context)
        # Every step's tool, resolved now: a Recheck may reload recipes meanwhile.
        runners = {tool: _tool_for_run(tool) for tool, _ in steps}
        with _admission:
            _still_there(conn, project)
            if _busy(conn, project_id):
                context = {"project": project, **context, "pipeline_error": BUSY_ERROR}
                return templates.TemplateResponse(request, "_pipeline.html", context)
            first_run_id = pipeline.start(conn, project_id, title, steps)
    folder = Path(project["path"])
    background.add_task(
        pipeline.finish, settings.db_path, project_id, folder, title, steps, first_run_id,
        lambda name: copy.copy(runners[name]), lambda: _rescan(project_id, folder),
    )
    return Response(headers={"HX-Redirect": f"/runs/{first_run_id}"})


@app.post("/projects/{project_id}/plans", response_class=HTMLResponse)
def make_plan(request: Request, background: BackgroundTasks, project_id: int,
              description: str = Form("")) -> Response:
    """Ask a cheap agent for a plan (v0.4 step 3). Its run writes
    runs/<run id>-plan.json; the run page links to the plan when it is done."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    run_id, error = start_planner(background, project, description)
    if error:
        context = {"project": project, **_plans_context(project), "plan_error": error,
                   "plan_description": description}
        return templates.TemplateResponse(request, "_plan_form.html", context)
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


ROUTE_CHANGED = "Routing changed since you confirmed:"


def start_planner(background, project, description: str,
                  expect_agent: str | None = None, answers: int | None = None) -> tuple[int | None, str | None]:
    """Start a planner run for `description`: (run id, None), or (None, why not).
    Shared by the Plan form and the phone bot (PA1). `background` is anything
    with FastAPI's `add_task(fn, *args)`. Raises HTTPException(404) if the
    project was deleted or moved meanwhile. `answers`: the planner run whose
    questions this answers (R4); it follows that run and may not ask again."""
    project_id = project["id"]
    with closing(connect(settings.db_path)) as conn:
        folder = Path(project["path"])
        config = planner.load_config()
        error = route = None
        followed, error = _followed_run(conn, project_id, str(answers or ""))
        if error:
            pass
        elif watch.is_watch_only(get_project(conn, project_id)):
            error = WATCH_ONLY_ERROR
        elif not description.strip():
            error = "Describe what to build first."
        elif not folder.is_dir():
            error = f"The project folder is missing: {folder}"
        elif _hub_why_not(project):
            error = _hub_why_not(project)
        elif _busy(conn, project_id):
            error = "This project already has a run in progress. Wait for it to finish."
        else:
            route = _route_agent_step(project, config.task_type)
            if route.agent is None:
                error = "No agent is available to write the plan. Check the CLIs, then press Recheck."
            elif expect_agent is not None and route.agent != expect_agent:
                error = f"{ROUTE_CHANGED} now {route.agent}, not {expect_agent}. Send it again."
        if error:
            return None, error
        model = config.models.get(route.agent)
        if model not in model_choices(route.agent, CAPABILITIES_FILE):
            model = run_model(route.agent, CAPABILITIES_FILE)
        project_type = load_types(TYPES_DIR).get(project["type"], {})
        may_ask = _may_ask(route.agent, followed)
        brief = planner.planner_brief(
            description, dict(project), _plan_workers(project_type),
            config.rules_for(project["type"]), config.max_steps,
            [asset["path"] for asset in list_assets(conn, project_id)][:60], list(config.capabilities),
            reports.PLAN_ASK_RULE if may_ask else "")
        if adapters[route.agent].extra_rule:        # the planner's prompt skips the output rules
            brief = "\n\n".join([brief, adapters[route.agent].extra_rule])
        first_line = description.strip().splitlines()[0][:60]
        # Set up before the run is recorded: a failure here leaves nothing busy.
        adapter = copy.copy(adapters[route.agent])
        adapter.run_timeout_s = run_timeout_s(route.agent, CAPABILITIES_FILE)
        adapter.model = model
        with _admission:
            _still_there(conn, project)
            if _busy(conn, project_id):
                return None, BUSY_ERROR
            task_id = create_task(conn, project_id, f"Plan: {first_line}", description,
                                  config.task_type, AUTO, answers if followed is not None else None)
            run_id = start_run(conn, task_id, route.agent, model, may_ask,
                               answers if followed is not None else None)
    planned_by = {"agent": route.agent, "model": model, "run_id": run_id}
    planner_run = plans.AfterRun(adapter, lambda result, workdir: plans.save_new_plan(
        result, workdir, run_id, description, planned_by, _plan_checker(project), may_ask,
        _makes_pictures))
    note = "; ".join(["writes a plan", route.reason, *route.skipped])
    error = _schedule(background, run_id, _run_and_rescan, run_id, project_id, planner_run, brief,
                      folder, note)
    return (None, error) if error else (run_id, None)


STEP_PICTURE = re.compile(r"(?m)^([ \t]*image[ \t]*=[ \t]*)step:[ \t]*(\d+)(?=[ \t]*\r?$)")


def step_pictures(project, text: str, plan: dict) -> str:
    """IP4: a tool step's `image=step:N` becomes the picture Dan picked at
    step N's check, or the one picture step N made. Raises StepError."""
    by_number = {s["number"]: s for s in plan["steps"]}

    def picture(match: re.Match) -> str:
        number = int(match.group(2))
        source = by_number.get(number)
        if source is None or source["status"] != "done" or not source.get("run_id"):
            raise plans.StepError(f"image=step:{number}: step {number} hasn't made its picture yet")
        if source.get("picked"):
            if Path(source["picked"]).suffix.lower() in outputs.VIDEOS:
                raise plans.StepError(f"image=step:{number}: {source['picked']}, picked at step {number}, is a "
                                      "video, and image= needs a picture. Give it a picture in the project.")
            return match.group(1) + source["picked"]
        made = check_choices(project, source["run_id"])
        found = [o.path for o in made if o.kind == "image"]
        if not found and any(o.kind == "video" for o in made):
            raise plans.StepError(f"image=step:{number}: step {number} made video, not a picture, and image= "
                                  "needs a picture. Give it a picture in the project.")
        if len(found) != 1:
            raise plans.StepError(f"image=step:{number}: step {number} made {len(found) or 'no'} pictures "
                                  "and none was picked. Check it and press Use this one.")
        return match.group(1) + found[0]

    return STEP_PICTURE.sub(picture, text)


def _makes_pictures(worker: str, text: str) -> bool:
    """IP3: whether a new plan's step makes pictures or models to check."""
    tool = tools.get(worker)
    if tool is None or not tool.looked_at:
        return False
    try:
        return tool.makes_pictures(parse_params(text))
    except ParamError:
        return True         # it fails when it runs; marking it costs nothing


# --- the phone bot's view of the hub (PA5) -------------------------------------
# The same functions the web pages use. Deleting app/phone/ means deleting this
# section, its import and the lifespan line.

PROJECT_GONE = "that project is gone (deleted or moved)."


class _Threads:
    """`add_task()` for callers without a request: the job runs on its own thread."""

    def add_task(self, fn, *args) -> None:
        threading.Thread(target=fn, args=args, daemon=True).start()


def phone_hub() -> PhoneHub:
    def project(shown: PhoneProject):
        """The project the bot showed, or None if it is gone or its id now
        names another project (SQLite reuses ids; the uid never is)."""
        with closing(connect(settings.db_path)) as conn:
            row = get_project(conn, shown.id)
        if row is None or row["uid"] is None or (row["uid"], row["path"]) != (shown.uid, shown.path):
            return None
        return row

    def projects() -> list:
        with closing(connect(settings.db_path)) as conn:
            return [PhoneProject(row["id"], row["name"], row["uid"], row["path"])
                    for row in list_projects(conn) if not row["watch_only"]]     # W5: nothing to run there

    def installer_only(form: dict) -> str | None:
        if not getattr(tools.get(form["agent"]), "in_plans", True):
            return f"{form['agent']} runs only from the hub's own pages."
        return None

    def preview_task(shown: PhoneProject, form: dict):
        found = project(shown)
        if found is None:
            return None, PROJECT_GONE
        if error := installer_only(form):
            return None, error
        with closing(connect(settings.db_path)) as conn:
            plan = _plan_task(conn, found, dict(form))
            if not plan["error"] and _busy(conn, found["id"]):
                plan["error"] = BUSY_ERROR
        agent = plan["route"].agent if plan["route"] is not None else form["agent"]
        return agent, plan["error"]

    def start_task(shown: PhoneProject, form: dict, expect_agent: str | None = None):
        found = project(shown)
        if found is None:
            return None, PROJECT_GONE
        if error := installer_only(form):
            return None, error
        try:
            run_id, plan = _start_task(_Threads(), found, dict(form), expect_agent)
        except HTTPException:
            return None, PROJECT_GONE
        return run_id, plan["error"]

    def preview_plan(shown: PhoneProject):
        found = project(shown)
        if found is None:
            return None, PROJECT_GONE
        if not Path(found["path"]).is_dir():
            return None, f"The project folder is missing: {found['path']}"
        with closing(connect(settings.db_path)) as conn:
            if _busy(conn, found["id"]):
                return None, BUSY_ERROR
        route = _route_agent_step(found, planner.load_config().task_type)
        if route.agent is None:
            return None, "No agent is available to write the plan."
        return route.agent, None

    def start_plan(shown: PhoneProject, goal: str, expect_agent: str | None = None):
        found = project(shown)
        if found is None:
            return None, PROJECT_GONE
        try:
            return start_planner(_Threads(), found, goal, expect_agent)
        except HTTPException:
            return None, PROJECT_GONE

    def status() -> list[str]:
        with closing(connect(settings.db_path)) as conn:
            running = conn.execute(LIST_QUERY + "WHERE runs.finished_at IS NULL ORDER BY runs.id").fetchall()
            names = {row["id"]: row["name"] for row in list_projects(conn)}
        lines = [f"Run {r['id']} running: {r['title']} ({r['project_name']}, {r['agent']})" for r in running]
        busy = {r["project_id"] for r in running}
        lines += [f"{name}: a plan or pipeline is running" for pid, name in names.items()
                  if pid not in busy and (plans.is_active(pid) or pipeline.is_active(pid))]
        return lines

    def runs(project_id: int | None, count: int) -> list[dict]:
        with closing(connect(settings.db_path)) as conn:
            rows = recent_runs(conn, count) if project_id is None else list_runs(conn, project_id, count)
        return [dict(row) for row in rows]

    def run(run_id: int) -> dict | None:
        with closing(connect(settings.db_path)) as conn:
            row = get_run(conn, run_id)
        return dict(row) if row is not None else None

    def plan_fingerprint(shown: PhoneProject, plan_id: int) -> str | None:
        found = project(shown)
        plan = plans.read_plan(Path(found["path"]), plan_id, found["id"]) if found else None
        return plans.fingerprint(plan) if plan else None

    def plan_approve(shown: PhoneProject, plan_id: int, expect: str) -> str | None:
        found = project(shown)
        if found is None:
            return PROJECT_GONE
        try:
            return approve_plan(_Threads(), found, plan_id, expect=expect)
        except HTTPException:
            return "that plan is gone."

    def step_action(shown: PhoneProject, plan_id: int, number: int, action: str, expect: str) -> str | None:
        found = project(shown)
        if found is None:
            return PROJECT_GONE
        if action not in ("retry", "skip"):
            return "That button isn't for the phone."
        try:
            error = plan_step(_Threads(), found, plan_id, number, action, {}, expect=expect)
            return PLAN_CHANGED if error and error.startswith("The plan changed meanwhile") else error
        except HTTPException:
            return "that plan or step is gone."

    def check(shown: PhoneProject, plan_id: int, number: int, action: str, seen: int, text: str) -> str | None:
        """CK5: Looks good or Change it on a step check, as the plan page does."""
        found = project(shown)
        if found is None:
            return PROJECT_GONE
        form = {"seen": str(seen), f"check_change_{number}": text, f"check_input_{number}": text,
                "picked": text}     # IP2: `choose` names one of the pictures
        try:
            return plan_step(_Threads(), found, plan_id, number, action, form)
        except HTTPException:
            return "that plan or step is gone."

    def answer(shown: PhoneProject, run_id: int, answers: str):
        """R6: answer a run's questions from the phone, as its page would."""
        found = project(shown)
        if found is None:
            return None, PROJECT_GONE
        try:
            return answer_run(_Threads(), run_id, found["uid"], answers)
        except HTTPException:
            return None, f"run {run_id} is gone."

    def card_answer(shown: PhoneProject, name: str, action: str, stage: str, seen: str, media: str,
                    note: str) -> str | None:
        """SP8: OK or changes for a script or made content, as the board does."""
        found = project(shown)
        if found is None or found["type"] != SOCIAL_TYPE:
            return PROJECT_GONE
        if watch.is_watch_only(found):          # the phone doesn't pass through watch.Guard
            return WATCH_ONLY_ERROR
        try:
            if action == "change":
                start, args = _changes_start(found, name, seen, note, media)
                run_id, error = _admit_social(found, *start)
                if not error:
                    error = _schedule(_Threads(), run_id, _rewrite_run, run_id, found["id"],
                                      Path(found["path"]), *args)
            elif stage == "script":
                error = _move_card(found, name, seen, lambda c: "script_ok" if c.stage == "script" else "(not a script)",
                                   "approved", "from the phone")
            else:
                error = _move_card(found, name, seen, _content_ok(found["id"], name, media), "content approved",
                                   "from the phone")
        except HTTPException:
            return f"{name} is gone."
        if error and "since this page was opened" in error:
            return f"{name} changed since this message. Look at it on the Content board."
        return error or None

    return PhoneHub(projects, preview_task, start_task, preview_plan, start_plan, status, runs, run,
                    task_form, plan_fingerprint=plan_fingerprint, approve_plan=plan_approve,
                    plan_step=step_action, plan_check=check, answer=answer, card_answer=card_answer)


@app.get("/projects/{project_id}/plans/{plan_id}", response_class=HTMLResponse)
def plan_page(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    context = _plan_page_context(project, plan_id) | {"current_project_id": project_id}
    return _page(request, "plan.html", context)


@app.get("/projects/{project_id}/plans/{plan_id}/status", response_class=HTMLResponse)
def plan_status(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    """The plan section alone; the page polls this while the plan runs."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    return templates.TemplateResponse(request, "_plan.html", _plan_page_context(project, plan_id))


@app.post("/projects/{project_id}/plans/{plan_id}/save", response_class=HTMLResponse)
async def save_plan(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    """Save the edited steps of a draft plan and check them again."""
    form = {key: str(value) for key, value in (await request.form()).items()}
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    folder = Path(project["path"])
    plan = _plan_or_404(project, plan_id)
    read_as = plans.fingerprint(plan)
    error = None
    if plan["status"] != plans.DRAFT:
        error = "Only a plan that has not started can be edited."
    else:
        plan["quality"] = form.get("quality") if form.get("quality") in quality.POSITIONS else None
        try:
            plans.recheck(plan, planner.renumber(_rows_from_form(form)), _plan_checker(project))
            if not plans.write_draft_unchanged(folder, plan_id, project_id, plan, read_as):
                error = DRAFT_CHANGED
        except planner.PlanError as exc:
            error = str(exc)
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return templates.TemplateResponse(request, "_plan.html", context)


@app.post("/projects/{project_id}/plans/{plan_id}/steps/{number}/{action}", response_class=HTMLResponse)
async def plan_step_action(request: Request, background: BackgroundTasks, project_id: int, plan_id: int,
                           number: int, action: str) -> HTMLResponse:
    """Give a step to an agent (draft or failed), or Retry or Skip a failed
    step; on a failed step all three carry on running the plan. `reviewer`
    (form: agent) picks who does a final review that found no free agent.
    `run` runs one step of a draft (v0.4 W4); the plan stays a draft.
    `ok` and `change` answer a step waiting for a check (CK2, `_answer_check()`);
    `choose` (form: picked) is Looks good with one of its pictures or videos (IP2)."""
    form = {key: str(value) for key, value in (await request.form()).items()}
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    error = plan_step(background, project, plan_id, number, action, form, _htmx(request))
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return templates.TemplateResponse(request, "_plan.html", context)


def plan_step(background, project, plan_id: int, number: int, action: str, form: dict,
              htmx: bool = False, expect: str | None = None) -> str | None:
    """A plan page step button (see `plan_step_action()`): why not, or None.
    Shared with the phone bot (PA6), which has no form and is never `htmx`,
    so a step that installs a tool still starts only from the plan page.
    `expect` (the phone): the plan's fingerprint when the message was sent;
    only retry and skip, and only if the saved plan still matches it, checked
    under the plan lock as the change is written. Raises HTTPException(404)
    for a plan or step that isn't there."""
    folder = Path(project["path"])
    plan = _plan_or_404(project, plan_id)
    read_as = plans.fingerprint(plan)
    if expect is not None and (action not in ("retry", "skip") or read_as != expect):
        return PLAN_CHANGED
    step = next((s for s in plan["steps"] if s["number"] == number), None)
    if step is None or action not in ("agent", "retry", "skip", "reviewer", "run", "pick", "ok", "change", "choose"):
        raise HTTPException(status_code=404)
    if action in ("ok", "change", "choose"):      # CK2: Dan's check
        return _answer_check(background, project, plan_id, step, action, form, htmx)
    error = None
    picked = form.get("agent", form.get(f"agent_{number}", ""))
    if picked and picked not in _agents_up():
        error = "That agent is not available. Check the CLIs, then press Recheck."
    elif action == "pick":
        if not plans.set_agent(folder, plan_id, number, picked):
            error = "That step can't be changed now."
    elif action == "run":
        error = _run_one_step(background, project, plan_id, plan, number, htmx)
    elif action == "reviewer":
        if not (plan["status"] == plans.ATTENTION and step["status"] == plans.FAILED and step.get("final")):
            error = "That step can't be changed now."
        elif form.get("agent") not in _agents_up():
            error = "That agent is not available. Check the CLIs, then press Recheck."
        else:
            step["reviewer"], step["status"] = form["agent"], plans.PENDING
            step["note"] = f"{form['agent']} picked on the plan page, though it worked on this plan"
            error = _start_plan(background, project, plan_id, plan, htmx=htmx, read_as=read_as)
    elif plan["status"] == plans.DRAFT and action == "agent":
        plans.unroute(step)
        step["worker"] = "agent"
        try:
            plans.recheck(plan, plans.raw_steps(plan), _plan_checker(project))
            for saved in plan["steps"]:
                if saved["number"] == number:
                    saved["note"] = "given to an agent on the plan page (uses tokens)"
            if not plans.write_draft_unchanged(folder, plan_id, project["id"], plan, read_as):
                error = DRAFT_CHANGED
        except planner.PlanError as exc:
            error = str(exc)
    elif plan["status"] == plans.ATTENTION and step["status"] == plans.FAILED:
        if action == "agent":
            plans.unroute(step)
            step["worker"], step["verdict"] = "agent", planner.OK
            step["note"] = "given to an agent after it failed (uses tokens)"
        if action == "retry" and picked:
            step["agent"] = picked
            step.pop("reviewer", None)
        step.pop("install_tried", None)     # Retry may install again
        step["status"] = plans.SKIPPED if action == "skip" else plans.PENDING
        error = _start_plan(background, project, plan_id, plan, htmx=htmx, expect=expect, read_as=read_as)
    else:
        error = "That step can't be changed now."
    return error


@app.post("/projects/{project_id}/plans/{plan_id}/install/{option_id}")
def install_for_plan(request: Request, background: BackgroundTasks, project_id: int, plan_id: int,
                     option_id: str) -> Response:
    """The plan page's Install button (G3): run the installer for a free
    catalog option this plan's steps need, as a run of this project."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    if request.headers.get("HX-Request") != "true":    # only the plan page's button (htmx), not a cross-site form
        raise HTTPException(status_code=403, detail="Install from the plan page")
    plan = _plan_or_404(project, plan_id)
    error = None
    if option_id not in {offer["id"] for offer in _install_offers(plan).values()}:
        error = f"{option_id} isn't offered for this plan now. Press Recheck."
    else:
        form = {"title": f"Install {option_id}", "description": f"id={option_id}", "type": "other",
                "agent": "installer", "model": "", "follows": "", "quality": ""}
        run_id, started = _start_task(background, project, form)
        if run_id is not None:
            return Response(headers={"HX-Redirect": f"/runs/{run_id}"})
        error = started["error"]
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return templates.TemplateResponse(request, "_plan.html", context)


@app.post("/projects/{project_id}/plans/{plan_id}/research/{number}")
def research_for_plan(request: Request, background: BackgroundTasks, project_id: int, plan_id: int,
                      number: int) -> Response:
    """Look for a free tool (G4, uses tokens): an agent searches the web for
    what a `needs tool` step needs, and its proposals go to the notes."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    if not _htmx(request):      # only the plan page's button, not a cross-site form
        raise HTTPException(status_code=403, detail="Start it from the plan page")
    plan = _plan_or_404(project, plan_id)
    capability = _research_offers(plan).get(number) if plan["status"] == plans.DRAFT else None
    if capability is None:
        error = f"Step {number} has nothing to look for now. Press Recheck."
    else:
        run_id, error = _start_research(background, project, capability)
        if run_id is not None:
            return Response(headers={"HX-Redirect": f"/runs/{run_id}"})
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return templates.TemplateResponse(request, "_plan.html", context)


@app.post("/projects/{project_id}/plans/{plan_id}/proposals/{key}", response_class=HTMLResponse)
def accept_proposal(request: Request, project_id: int, plan_id: int, key: str) -> HTMLResponse:
    """Accept a G4 proposal: it goes into config/tool_catalog_accepted.yaml
    (checked: false, so never installed by itself) and the plan is checked
    again, so its Install button can show."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    if not _htmx(request):
        raise HTTPException(status_code=403, detail="Accept it from the plan page")
    plan = _plan_or_404(project, plan_id)
    found = next((p for offers in _proposal_offers(project, plan).values() for p in offers
                  if p["key"] == key), None)
    error = None
    if found is None:
        error = "That proposal isn't on this plan now."
    elif found["problems"]:
        error = f"{found['id']} can't be accepted: {' '.join(found['problems'])}"
    elif plan["status"] != plans.DRAFT:
        error = "Accept it while the plan is a draft."
    else:
        read_as = plans.fingerprint(plan)
        try:
            proposals.accept(found["entry"], found["capability"], toolfinder.ACCEPTED_FILE, plans.now())
            plans.recheck(plan, plans.raw_steps(plan), _plan_checker(project))
            if not plans.write_draft_unchanged(Path(project["path"]), plan_id, project["id"], plan, read_as):
                error = DRAFT_CHANGED
        except (ValueError, OSError, planner.PlanError) as exc:
            error = str(exc)
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return templates.TemplateResponse(request, "_plan.html", context)


@app.post("/projects/{project_id}/plans/{plan_id}/decline", response_class=HTMLResponse)
async def decline_free_tool(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    form = await request.form()
    return _set_declined(request, project_id, plan_id, "decline", str(form.get("capability", "")))


@app.post("/projects/{project_id}/plans/{plan_id}/undecline", response_class=HTMLResponse)
async def undecline_free_tool(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    form = await request.form()
    return _set_declined(request, project_id, plan_id, "undecline", str(form.get("capability", "")))


def _set_declined(request: Request, project_id: int, plan_id: int, choice: str, capability: str) -> HTMLResponse:
    """Go on without the free option for a capability (G5, `decline`): its
    steps fail with paid-service advice instead of blocking the plan; `undecline`
    takes that back. Draft plans only, from the plan page."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    if not _htmx(request):
        raise HTTPException(status_code=403, detail="Choose it on the plan page")
    _plan_or_404(project, plan_id)
    error = plans.set_declined(Path(project["path"]), plan_id, project_id, capability, choice == "decline")
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return templates.TemplateResponse(request, "_plan.html", context)


@app.post("/projects/{project_id}/plans/{plan_id}/run", response_class=HTMLResponse)
def run_plan(request: Request, background: BackgroundTasks, project_id: int, plan_id: int) -> HTMLResponse:
    """Approve a draft plan and run it (v0.4 step 5)."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    error = approve_plan(background, project, plan_id, _htmx(request))
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return templates.TemplateResponse(request, "_plan.html", context)


PLAN_CHANGED = "The plan changed since that message. Open it and check it."
DRAFT_CHANGED = "The plan changed meanwhile (approved or edited elsewhere), so this wasn't saved. Check it again."


def approve_plan(background, project, plan_id: int, htmx: bool = False,
                 expect: str | None = None) -> str | None:
    """Approve and run a draft plan: why not, or None. Shared by the plan
    page and the phone bot (PA6). `expect` (the phone): the plan's
    fingerprint when the message was sent; nothing is written unless the
    saved plan still matches it, checked under the plan lock. Raises
    HTTPException(404) if it's gone."""
    project_id = project["id"]
    folder = Path(project["path"])
    plan = _plan_or_404(project, plan_id)
    read_as = plans.fingerprint(plan)
    if expect is not None and read_as != expect:
        return PLAN_CHANGED
    error = None
    if plan["status"] != plans.DRAFT:
        error = "This plan has already been approved."
    else:
        try:   # tools may have stopped or started since the plan was made
            plans.recheck(plan, plans.raw_steps(plan), _plan_checker(project))
        except planner.PlanError as exc:
            error = str(exc)
        blocked = [s for s in plan["steps"] if s["status"] not in plans.FINISHED_OK and (
                   s["verdict"] == planner.BLOCKED or (s["verdict"] == planner.NEEDS and not s.get("install")
                                                      and not _fails_with_advice(plan, s)))]
        if not error and blocked:
            error = ("Some steps can't run now: "
                     + "; ".join(f"step {s['number']}: {s['note']}" for s in blocked)
                     + ". Fix that and press Recheck, or give them to an agent.")
        for step in plan["steps"]:      # a step run alone that failed runs again
            if step["status"] == plans.FAILED:
                step["status"] = plans.PENDING
            step.pop("install_tried", None)     # one automatic install try per run
        if not error and not any(s["status"] == plans.PENDING for s in plan["steps"]):
            error = "The plan has no steps to run."
        if error:
            if expect is None:      # the phone only reports why; the page shows the recheck
                # Not written if the plan changed meanwhile: the page then shows the saved one.
                plans.write_keeping_declined(folder, plan_id, project_id, plan, read_as)
        else:
            plan["approved_at"] = plans.now()
            error = _start_plan(background, project, plan_id, plan, htmx=htmx, expect=expect, read_as=read_as)
            if error and expect is not None and error.startswith("The plan changed meanwhile"):
                error = PLAN_CHANGED
    return error


@app.post("/projects/{project_id}/plans/{plan_id}/carry-on", response_class=HTMLResponse)
def carry_on_plan(request: Request, background: BackgroundTasks, project_id: int, plan_id: int) -> HTMLResponse:
    """CK3: start a `checking` or `attention` plan again when a step can run
    (an answer was saved but the plan couldn't start then)."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    plan = _plan_or_404(project, plan_id)
    error = None
    if not plans.can_carry_on(plan):
        error = "Nothing in this plan can run now."
    else:
        error = _start_plan(background, project, plan_id, plan, htmx=_htmx(request),
                            read_as=plans.fingerprint(plan))
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return templates.TemplateResponse(request, "_plan.html", context)


@app.post("/projects/{project_id}/plans/{plan_id}/stop", response_class=HTMLResponse)
def stop_plan(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    """Stop: the step running now finishes; nothing after it starts."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    plans.stop(Path(project["path"]), plan_id)
    return templates.TemplateResponse(request, "_plan.html", _plan_page_context(project, plan_id))


@app.get("/models", response_class=HTMLResponse)
def model_field(request: Request, agent: str = AUTO) -> HTMLResponse:
    """The task form's Model list for the chosen agent; htmx swaps it in."""
    return templates.TemplateResponse(request, "_model_field.html", _model_field_context(agent, ""))


@app.get("/runs/{run_id}", response_class=HTMLResponse)
def run_page(request: Request, run_id: int) -> HTMLResponse:
    context = _run_context(run_id)
    context["current_project_id"] = context["run"]["project_id"]
    return _page(request, "run.html", context)


@app.get("/runs/{run_id}/outputs", response_class=HTMLResponse)
def run_outputs(request: Request, run_id: int, plan: int | None = None, step: int | None = None) -> HTMLResponse:
    """What the run made, to show in place (v0.4 L6): images, model
    previews, videos and sounds with a player, the first lines of text. `plan` and
    `step` (IP2): shown under a step waiting for a check, each of two or
    more pictures or videos gets Use this one, if this run is still its latest try."""
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    folder = Path(run["project_path"])
    found = outputs.outputs(folder, json.loads(run["files_changed"] or "[]"))
    choose = None
    if plan is not None and step is not None:
        saved = plans.read_plan(folder, plan, run["project_id"]) or {"steps": []}
        waiting = next((s for s in saved["steps"] if s["number"] == step and s["status"] == plans.CHECKING), None)
        if (waiting and (waiting.get("tries") or [None])[-1] == run_id
                and len([o for o in found.files if o.can_pick]) > 1):
            choose = f"/projects/{run['project_uid']}/plans/{plan}/steps/{step}/choose"
    context = {"outputs": found, "run": run, "base": f"/projects/{run['project_uid']}/play/", "choose": choose}
    return templates.TemplateResponse(request, "_outputs.html", context)


@app.get("/runs/{run_id}/status", response_class=HTMLResponse)
def run_status(request: Request, run_id: int) -> HTMLResponse:
    """The run section alone; the page polls this while the run is going."""
    return templates.TemplateResponse(request, "_run.html", _run_context(run_id))


@app.post("/runs/{run_id}/stop", response_class=HTMLResponse)
def stop_run(request: Request, run_id: int, project: str = Form("")) -> HTMLResponse:
    """RV7: end a run's program and everything it started; what it changed
    so far is committed as the run's. In a plan, nothing after it starts.
    `project` is the page's project uid. The section polls until it ended."""
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)

    def going() -> bool:
        with closing(connect(settings.db_path)) as conn:
            now = get_run(conn, run_id)
        return now is not None and now["finished_at"] is None

    if run is not None and run["project_uid"] == project:
        plans.stop_run(run["project_id"], run_id, going)
    return run_status(request, run_id)


@app.post("/runs/{run_id}/judge", response_class=HTMLResponse)
def judge_run(request: Request, run_id: int, verdict: str = Form(""), reason: str = Form(""),
              seen: str = Form(""), project: str = Form("")) -> HTMLResponse:
    """RV8: Accept or Reject on a result, with why if Dan says; `clear` takes
    it back. `seen` is the answer the page showed ("1", "0" or none), `project`
    its project uid. Returns that part alone, as it is now."""
    words = {"accept": True, "reject": False, "clear": None}
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        if verdict in words and _can_judge(run) and run["project_uid"] == project:
            judge(conn, run_id, words[verdict], reason, {"1": True, "0": False}.get(seen))
            run = get_run(conn, run_id)
            if run is None:     # its project was deleted meanwhile
                raise HTTPException(status_code=404, detail="Run not found")
    return templates.TemplateResponse(request, "_judge.html", {"run": run, "can_judge": _can_judge(run)})


def _can_judge(run) -> bool:
    """A result to say something of: a run that did its work. A failed or
    stopped one says so itself; questions and a captured idea are no result."""
    return (run["finished_at"] is not None and run["exit_code"] == 0 and run["task_status"] != QUESTIONS
            and run["agent"] != ideas.NOTE_AGENT)


# RV12: how much of a long list or text a page shows at first.
ROWS_PAGE = 50
FILES_PAGE = 200
SHOWN_CHARS = 100_000
# Read at each use: a template that is imported keeps the globals it first saw.
templates.env.globals.update(files_page=lambda: FILES_PAGE, shown_chars=lambda: SHOWN_CHARS)


@app.get("/projects/{project_id}/runs", response_class=HTMLResponse)
def run_log(request: Request, project_id: int, before: int | None = None) -> HTMLResponse:
    """RV12: the Run log tab, read when it is first shown; with `before`,
    the next page of it, as table rows."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        found = list_runs(conn, project_id, ROWS_PAGE + 1, before if before is None else max(0, min(before, 2**63 - 1)))
    context = {"project": project, "runs": found[:ROWS_PAGE], "older": len(found) > ROWS_PAGE}
    return templates.TemplateResponse(request, "_runs.html" if before is None else "_run_rows.html", context)


@app.get("/projects/{project_id}/assets", response_class=HTMLResponse)
def assets_panel(request: Request, project_id: int) -> HTMLResponse:
    """RV12: the Assets tab, read when it is first shown."""
    with closing(connect(settings.db_path)) as conn:
        context = {"project": _project_or_404(conn, project_id), "assets": list_assets(conn, project_id)}
    return templates.TemplateResponse(request, "_assets.html", context)


@app.get("/projects/{project_id}/assets/folder", response_class=HTMLResponse)
def assets_folder(request: Request, project_id: int, path: str = "", skip: int = 0) -> HTMLResponse:
    """RV12: one folder of the Assets tab, read when it is opened."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        folder = asset_folder(asset_tree(list_assets(conn, project_id, path)), path)
    if folder is None:
        return HTMLResponse('<p class="muted">This folder is gone. Press Rescan.</p>')
    context = {"project": project, "folder": folder, "skip": max(0, skip)}
    return templates.TemplateResponse(request, "_asset_folder.html", context)


@app.get("/runs/{run_id}/record", response_class=HTMLResponse)
def run_record(request: Request, run_id: int) -> HTMLResponse:
    """RV12: the long texts under a run's Details, read when they are opened."""
    return templates.TemplateResponse(request, "_run_record.html",
                                      _run_context(run_id, with_thread=False, with_diff=True))


@app.get("/runs/{run_id}/text/{part}")
def run_text(run_id: int, part: str) -> PlainTextResponse:
    """RV12: the whole of one of a run's texts, for what a page cuts."""
    context = _run_context(run_id, with_thread=False, with_diff=part == "diff")
    if part not in ("stdout", "stderr", "diff", "brief"):
        raise HTTPException(status_code=404, detail="No such text")
    text = context["brief"] if part == "brief" else context["run"][part]
    return PlainTextResponse(text or "", headers={"X-Content-Type-Options": "nosniff"})


@app.post("/projects/{project_id}/rescan", response_class=HTMLResponse)
def rescan(request: Request, project_id: int) -> HTMLResponse:
    """Rescan the project folder, then return the assets section for htmx."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        folder = Path(project["path"])
        error = None
        if folder.is_dir():
            scan_project(conn, project_id, folder)
        else:
            error = f"The project folder is missing: {folder}"
        context = {
            "project": project,
            "assets": list_assets(conn, project_id),
            "error": error,
        }
    return templates.TemplateResponse(request, "_assets.html", context)


@app.post("/projects/{project_id}/upload", response_class=HTMLResponse)
async def upload(
    request: Request,
    project_id: int,
    files: list[UploadFile] = File(default=[]),
    folder: str = Form("assets"),
) -> HTMLResponse:
    """Save files into the project folder, rescan, return the assets section."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        project_folder = Path(project["path"])
        named = [upload_file for upload_file in files if upload_file.filename]
        saved, problems = [], []
        if not project_folder.is_dir():
            problems.append(f"The project folder is missing: {project_folder}")
        elif not named:
            problems.append("Pick at least one file to upload.")
        else:
            for upload_file in named:
                try:
                    path = save_upload(project_folder, folder, upload_file.filename, await upload_file.read())
                    saved.append(path.relative_to(project_folder).as_posix())
                except UploadError as exc:
                    problems.append(str(exc))
            scan_project(conn, project_id, project_folder)
        context = {
            "project": project,
            "assets": list_assets(conn, project_id),
            "error": " ".join(problems) or None,
            "uploaded": saved,
            "upload_folder": folder,
        }
    return templates.TemplateResponse(request, "_assets.html", context)


@app.post("/projects/{project_id}/delete", response_class=HTMLResponse)
def remove_project(request: Request, project_id: int, delete_folder: str = Form("")) -> Response:
    """Remove the project from the hub, and its folder only if asked."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        error = None
        if is_standing(load_types(TYPES_DIR).get(project["type"])):
            error = f"{project['name']} is a standing project; the hub keeps it."
        else:
            with _admission:        # check and claim together, as for the Git panel
                # Still the project this request read: never a new one that
                # took its id meanwhile (its folder would go with this confirm).
                _still_there(conn, project)
                busy = _busy(conn, project_id)
                if not busy:
                    _claimed.add(project_id)
            if busy:
                error = "This project has a run in progress. Wait for it to finish."
            else:
                try:
                    delete_project(conn, project_id, settings.projects_root, bool(delete_folder))
                except ProjectError as exc:
                    error = str(exc)
                finally:
                    with _admission:
                        _claimed.discard(project_id)
    if error:
        return templates.TemplateResponse(
            request, "_delete.html", {"project": project, "error": error}
        )
    return Response(headers={"HX-Redirect": "/"})


# --- Git panel (GH1, Dan 2026-12-04) --------------------------------------------

@app.get("/projects/{project_id}/git", response_class=HTMLResponse)
def git_panel(request: Request, project_id: int) -> HTMLResponse:
    return _git_action(request, project_id, None, None)


@app.post("/projects/{project_id}/git/branch", response_class=HTMLResponse)
def git_new_branch(request: Request, project_id: int, name: str = Form("")) -> HTMLResponse:
    return _git_action(request, project_id, lambda folder: gitops.create_branch(folder, name),
                       f"Created and switched to {name.strip()}.", hub_locked=True)


@app.post("/projects/{project_id}/git/switch", response_class=HTMLResponse)
def git_switch(request: Request, project_id: int, name: str = Form(""),
               save: str = Form(""), from_branch: str = Form("", alias="from")) -> HTMLResponse:
    """With `save`, `from` is the branch the confirm named: the save only
    happens on that one."""
    return _git_action(request, project_id,
                       lambda folder: gitops.switch_branch(folder, name, save_first=bool(save),
                                                           expected_from=from_branch or None),
                       f"Switched to {name}.", hub_locked=True)


@app.post("/projects/{project_id}/git/delete", response_class=HTMLResponse)
def git_delete_branch(request: Request, project_id: int, name: str = Form("")) -> HTMLResponse:
    return _git_action(request, project_id, lambda folder: gitops.delete_branch(folder, name),
                       f"Deleted {name}.", hub_locked=True)


@app.post("/projects/{project_id}/git/merge", response_class=HTMLResponse)
def git_merge(request: Request, project_id: int, name: str = Form("")) -> HTMLResponse:
    """GH2: merge a branch into the default one; a conflict is undone and listed."""
    return _git_action(request, project_id, lambda folder: gitops.merge_into_default(folder, name),
                       f"Merged {name} into the default branch, which is checked out now.",
                       hub_locked=True)


@app.post("/projects/{project_id}/git/push", response_class=HTMLResponse)
def git_push(request: Request, project_id: int) -> HTMLResponse:
    """GH3: push the checked-out branch to GitHub (only ever a fast-forward)."""
    return _git_action(request, project_id, github.push, None)


@app.post("/projects/{project_id}/git/pull", response_class=HTMLResponse)
def git_pull(request: Request, project_id: int) -> HTMLResponse:
    """GH3: a fast-forward pull; if both sides moved, the panel offers a merge."""
    return _git_action(request, project_id, github.pull, None)


@app.post("/projects/{project_id}/git/merge-remote", response_class=HTMLResponse)
def git_merge_remote(request: Request, project_id: int) -> HTMLResponse:
    return _git_action(request, project_id, github.merge_remote, None)


@app.post("/projects/{project_id}/git/github/create", response_class=HTMLResponse)
def github_create(request: Request, project_id: int, name: str = Form(""),
                  public: str = Form("")) -> HTMLResponse:
    """GH3: make a GitHub repo (private unless Public is ticked), link it, push."""
    return _git_action(request, project_id,
                       lambda folder: "Made the GitHub repo " + github.create_repo(
                           folder, name, public=bool(public)) + " and pushed this branch.", None,
                       hub_locked=True)


@app.post("/projects/{project_id}/git/github/link", response_class=HTMLResponse)
def github_link(request: Request, project_id: int, url: str = Form("")) -> HTMLResponse:
    return _git_action(request, project_id, lambda folder: github.link(folder, url),
                       "Linked. Push to send this branch to it.", hub_locked=True)


@app.get("/settings/github", response_class=HTMLResponse)
def github_settings(request: Request) -> HTMLResponse:
    """The GitHub line of Settings; loaded after the page, since gh asks GitHub."""
    return templates.TemplateResponse(request, "_github_settings.html",
                                      {"gh": github.cli_status(), "github_config": github.config()})


@app.get("/projects/{project_id}/git/prs", response_class=HTMLResponse)
def git_pulls(request: Request, project_id: int) -> HTMLResponse:
    """GH5: the Pull requests part of the Git panel; asks GitHub, so it is
    loaded on its own, after the panel."""
    return _git_action(request, project_id, None, None, view="pulls")


@app.post("/projects/{project_id}/git/prs/open", response_class=HTMLResponse)
def git_open_pull(request: Request, project_id: int, name: str = Form("")) -> HTMLResponse:
    return _git_action(request, project_id,
                       lambda folder: f"Opened a pull request: {pulls.open_pr(folder, name)}",
                       None, view="pulls")


@app.post("/projects/{project_id}/git/prs/delete-branch", response_class=HTMLResponse)
def git_delete_remote_branch(request: Request, project_id: int, name: str = Form(""),
                             number: int = Form(0), oid: str = Form("")) -> HTMLResponse:
    """GH5: delete a branch on GitHub whose pull request was merged, as the
    list showed it (pull request number and commit)."""
    return _git_action(request, project_id,
                       lambda folder: pulls.delete_remote_branch(folder, name, number, oid),
                       f"Deleted {name} on GitHub. Your local branch is untouched.", view="pulls")


def _git_action(request: Request, project_id: int, action, notice: str | None,
                view: str = "git", hub_locked: bool = False) -> HTMLResponse:
    """Do `action(folder)` unless the project is busy, show `notice` (or,
    with no `notice`, the message `action` returns), then draw the panel.
    Runs commit to the checked-out branch, so the branch never moves while
    one is in progress. Actions come only from the
    panel's own htmx buttons, never a cross-site form."""
    if action is not None and not _htmx(request):
        raise HTTPException(status_code=403, detail="Use the Git panel's buttons.")
    # Read, check and claim in one step under the lock; while claimed,
    # _busy() is true, so no run starts and the project isn't removed.
    with _admission, closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        context = {"project": project, "error": None, "notice": None, "git": None, "conflicts": [],
                   "remote": None,
                   "busy": _busy(conn, project_id)}
        # M3: Hub Maintenance stays on hub/maintenance, and its remotes are the hub's own.
        locked = hub_locked and project["type"] == hub_project.TYPE
        claimed = action is not None and not context["busy"] and not locked
        if claimed:
            _claimed.add(project_id)
    folder = Path(project["path"])
    if locked:
        context["error"] = hub_project.BRANCH_LOCKED
    elif action is not None and not claimed:
        context["error"] = "A run, plan, pipeline or git action is in progress. Wait for it to finish."
    elif claimed:
        try:
            result = action(folder)
            context["notice"] = notice if notice is not None else result
        except gitops.GitError as exc:
            context["error"] = str(exc)
            context["conflicts"] = getattr(exc, "files", [])     # a merge conflict (GH2)
        finally:
            with _admission:
                _claimed.discard(project_id)
    try:
        context["git"] = gitops.status(folder)
        if view == "pulls":     # GH5: the Pull requests section alone
            context["pulls"] = pulls.list_prs(folder)
            return templates.TemplateResponse(request, "_pulls.html", context)
        context["remote"] = github.remote_state(folder)
        context["repo_name"] = github.suggested_name(folder)
        context["github_public"] = github.config()["public"]
    except gitops.GitError as exc:
        context["error"] = context["error"] or f"Could not read git for this folder: {exc}"
    return templates.TemplateResponse(request, "_pulls.html" if view == "pulls" else "_git.html",
                                      context)


@app.get("/manifest.webmanifest")
def web_manifest() -> FileResponse:
    """The home-screen manifest (PA3), with the type browsers expect."""
    return FileResponse(WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/favicon.ico")
def favicon() -> FileResponse:
    path = WEB_DIR / "icons" / "agent-hub.ico"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Favicon not found")
    return FileResponse(path, media_type="image/x-icon")


@app.get("/sidebar", response_class=HTMLResponse)
def sidebar(request: Request, current: int | None = None) -> HTMLResponse:
    """The projects sidebar alone; every page refreshes it now and then."""
    return templates.TemplateResponse(request, "_sidebar.html", _sidebar_context(current))


@app.post("/projects/{project_id}/pin", response_class=HTMLResponse)
def pin_project(
    request: Request, project_id: int, pinned: str = Form(""), current: str = Form("")
) -> HTMLResponse:
    """Pin or unpin a project, then return the sidebar."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        set_pinned(conn, project_id, pinned == "1", uid=project["uid"])
    context = _sidebar_context(int(current) if current.isdigit() else None)
    return templates.TemplateResponse(request, "_sidebar.html", context)


@app.post("/usage/refresh", response_class=HTMLResponse)
def usage_refresh(request: Request) -> HTMLResponse:
    """The panel's Refresh: ask Claude Code for its quota (free, a few
    seconds; skipped if an ask is already going), then re-read every gauge."""
    problem = claude_quota.refresh(CAPABILITIES_FILE, wait=False)
    return usage_panel(request, refresh=True, problem=problem)


@app.get("/usage", response_class=HTMLResponse)
def usage_panel(request: Request, refresh: bool = False, problem: str | None = None) -> HTMLResponse:
    """The usage strip under the header; it reloads itself every minute.
    Never runs Claude Code itself: that is POST /usage/refresh."""
    readings = current_usage(force=refresh)
    # What the gauges draw (web/gauges/): each reading plus the health check.
    gauge_data = {
        agent: usage.to_json() | {"available": health.get(agent, False)}
        for agent, usage in readings.items()
    }
    context = {"usage": readings, "gauge_data": gauge_data,
               "usage_problem": f"Claude's quota wasn't refreshed: {problem}" if problem else None}
    return templates.TemplateResponse(request, "_usage.html", context)


@app.get("/value", response_class=HTMLResponse)
def value_page(request: Request, days: int = value.DEFAULT_DAYS) -> HTMLResponse:
    """RV9: what the tokens bought, per project and per agent."""
    if days not in value.PERIODS:
        days = value.DEFAULT_DAYS
    with closing(connect(settings.db_path)) as conn:
        report = value.report(conn, adapters, days)
    return _page(request, "value.html", {"report": report, "days": days, "periods": value.PERIODS})


@app.post("/health/recheck", response_class=HTMLResponse)
def recheck_health(request: Request) -> HTMLResponse:
    """Run the adapter and tool checks again, then return the header list for htmx."""
    global tools, tool_health
    health.update(check_health(adapters, CAPABILITIES_FILE))
    # recipes.yaml edits apply on Recheck: a whole new registry and health,
    # swapped in together, so a request never sees half of either.
    reloaded = reload_recipes(tools, CAPABILITIES_FILE)
    tools, tool_health = reloaded, check_tools(reloaded)
    context = {"health": health, "tool_health": tool_health}
    return templates.TemplateResponse(request, "_health.html", context)


SETTINGS_TABS = {"general": "General", "agents": "Agents and tools", "tools": "Tools & disk",
                 "backups": "Backups", "diagnostics": "Diagnostics",
                 "project": "This project"}


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, tab: str = "general", project: str = "",
                  gdrive: str = "") -> HTMLResponse:
    """The hub's settings (v0.4 L3), in tabs: General, Agents and tools, and
    This project (Agent tools, Delete) when opened from a project."""
    row = None
    if project:                         # the project's uid, like every project link
        with closing(connect(settings.db_path)) as conn:
            row = get_project_by_uid(conn, project)
    tabs = {key: label for key, label in SETTINGS_TABS.items() if key != "project" or row is not None}
    if tab not in tabs:
        tab = "general"
    context = {"tab": tab, "tabs": tabs, "project": row,
               "current_project_id": row["id"] if row else None,
               "close_with_browser_saved": _close_with_browser_saved(), "hub_url_saved": hub_url()}
    if tab == "agents":
        context |= {"gdrive_status": drive().status(), "gdrive_message": gdrive,
                    "gdrive_client_file": drive().client_file, "gdrive_folder": drive().folder}
    if tab == "tools":
        context |= _inventory_context()
    if tab == "backups":
        context |= _backups_context()
    if tab == "diagnostics":
        context |= {"report": _diagnostics(), "log_file": hub_log.path_for(settings.db_path)}
    if tab == "general":
        context |= _scan_roots_context() | {"reports": reports.load(REPORTS_FILE)}
    if tab == "project" and not row["watch_only"]:
        context |= _agent_tools_context(row)
        context["standing"] = is_standing(load_types(TYPES_DIR).get(row["type"]))
    return _page(request, "settings.html", context)


def _diagnostics() -> str:
    """RV14 (app/diagnostics.py)."""
    newest = next(iter(backup.backups(settings.db_path)), None)
    with closing(connect(settings.db_path)) as conn:
        return diagnostics.report(
            conn, settings.db_path, instance.code_version(), dict(health), dict(tool_health),
            f"{newest.made:%Y-%m-%d %H:%M} ({newest.label}, {newest.mb})" if newest else "")


# --- Backups (RV2, app/backup.py) -------------------------------------------------

def _backups_context(error: str = "", notice: str = "") -> dict:
    return {"backups": backup.backups(settings.db_path), "backup_folder": backup.folder_for(settings.db_path),
            "backup_keep": backup.load_config()[1], "last_restore": backup.last_restore(settings.db_path),
            "backup_error": error, "backup_notice": notice}


@app.post("/settings/backups/make", response_class=HTMLResponse)
def make_backup(request: Request) -> HTMLResponse:
    try:
        made = backup.make(settings.db_path, "manual")
        context = _backups_context(notice=f"Backed up ({made.mb}).")
    except backup.BackupError as exc:
        context = _backups_context(error=str(exc))
    return templates.TemplateResponse(request, "_backups.html", context)


@app.post("/settings/backups/restore", response_class=HTMLResponse)
def restore_backup(request: Request, name: str = Form(""), with_settings: str = Form("")) -> HTMLResponse:
    """Stop the hub, put the backup in place, start it again (app/restart.py);
    refused during work, like a restart."""
    if not _htmx(request):
        raise HTTPException(status_code=403, detail="Use the Restore button.")
    try:
        chosen = backup.find(settings.db_path, name)
    except backup.BackupError as exc:
        return HTMLResponse(escape(str(exc)))
    return _restart(request, backup.restore_command(settings.db_path, chosen.path, with_settings == "1", restart.command()))


# --- Google Drive (S3 step M1, Dan 2026-12-02) ----------------------------------

_drive = None


def drive() -> gdrive.Drive:
    """The hub's Drive helper; one per process, so a sign-in's state survives
    until Google sends the browser back."""
    global _drive
    data_dir = settings.db_path.parent / "gdrive"
    if _drive is None or _drive.data_dir != data_dir:
        _drive = gdrive.Drive(data_dir, gdrive.folder_name())
    return _drive


@app.get("/settings/gdrive/connect")
def gdrive_connect(request: Request) -> Response:
    """Send the browser to Google to connect Drive; it comes back to the callback."""
    redirect = str(request.url_for("gdrive_callback"))
    try:
        url = drive().sign_in_url(redirect)
    except gdrive.DriveError as exc:
        return _gdrive_back(str(exc))
    return Response(status_code=303, headers={"Location": url})


@app.get("/settings/gdrive/callback", name="gdrive_callback")
def gdrive_callback(state: str = "", code: str = "", error: str = "") -> Response:
    if error or not code:
        return _gdrive_back(f"Google Drive was not connected ({error or 'no code'}).")
    try:
        drive().finish_sign_in(state, code)
    except gdrive.DriveError as exc:
        return _gdrive_back(str(exc))
    return _gdrive_back("Google Drive is connected.")


@app.post("/settings/gdrive/disconnect")
def gdrive_disconnect() -> Response:
    drive().disconnect()
    return _gdrive_back("Google Drive is disconnected. Files already shared stay on Drive.")


def _gdrive_back(message: str) -> Response:
    query = urllib.parse.urlencode({"tab": "agents", "gdrive": message})
    return Response(status_code=303, headers={"Location": f"/settings?{query}#gdrive"})


_settings_lock = threading.Lock()     # a save and the running hub's copy change together


def _not_saved(exc: ValueError | OSError) -> HTMLResponse:
    why = getattr(exc, "strerror", None) or str(exc)
    return HTMLResponse(f'<span class="error" role="alert">Not saved: {escape(why)}</span>')


@app.post("/settings/close-with-browser", response_class=HTMLResponse)
def set_close_with_browser(on: str = Form("")) -> HTMLResponse:
    """Save the switch; the server reads it when it starts."""
    try:
        save_close_with_browser(on == "1", SETTINGS_FILE)
    except (ValueError, OSError) as exc:
        return _not_saved(exc)
    return HTMLResponse('<span class="muted">Saved. It takes effect when the hub starts again.</span>')


@app.post("/settings/hub-url", response_class=HTMLResponse)
def set_hub_url(url: str = Form("")) -> HTMLResponse:
    """Save the phone address (PA2); links use it at once, no restart."""
    global settings
    url, error = clean_hub_url(url)
    if error:
        return HTMLResponse(f'<span class="error">{escape(error)}</span>')
    try:
        with _settings_lock:
            save_hub_url(url, SETTINGS_FILE)
            settings = dataclasses.replace(settings, hub_url=url)
    except (ValueError, OSError) as exc:
        return _not_saved(exc)
    return HTMLResponse('<span class="muted">Saved.</span>' if url
                        else '<span class="muted">Cleared: phone messages get no links, and the phone can no longer open the hub.</span>')


def hub_url() -> str:
    """The `hub_url` setting: read at start, changed by the Settings page.
    Kept in memory, so the same-origin check never reads a half-written file."""
    return settings.hub_url


def _close_with_browser_saved() -> bool:
    try:
        return load_settings(SETTINGS_FILE).close_with_browser
    except (OSError, KeyError, TypeError, yaml.YAMLError):
        return settings.close_with_browser


@app.post("/settings/theme")
def set_theme(theme: str = Form("")) -> Response:
    """Save the theme picked in the header; the page swaps its own stylesheet."""
    global settings
    if theme not in _themes():
        raise HTTPException(status_code=400, detail="Unknown theme")
    try:
        with _settings_lock:
            save_theme(theme, SETTINGS_FILE)
            settings = dataclasses.replace(settings, default_theme=theme)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return Response(status_code=204)


@app.post("/settings/quality")
def set_quality(position: str = Form("")) -> Response:
    """Save the Quality picked in the header (v0.4 step 6b)."""
    if position not in quality.POSITIONS:
        raise HTTPException(status_code=400, detail="Unknown quality position")
    try:
        quality.save_default(position, QUALITY_FILE)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return Response(status_code=204)


@app.post("/settings/reports", response_class=HTMLResponse)
def set_reports(key: str = Form(""), value: str = Form("")) -> HTMLResponse:
    """Save Report style or Ask first (R1) from Settings > General."""
    if value not in {"style": reports.STYLES, "ask_first": reports.ASK_FIRST}.get(key, ()):
        raise HTTPException(status_code=400, detail="Unknown report setting")
    try:
        reports.save(key, value, REPORTS_FILE)
    except (ValueError, OSError) as exc:
        return _not_saved(exc)
    return HTMLResponse('<span class="muted">Saved.</span>')


@app.post("/window/open")
def window_opened() -> Response:
    """A hub page was opened in the browser (web/autoclose.js)."""
    presence.opened()
    return Response(status_code=204)


@app.post("/window/close")
def window_closed() -> Response:
    presence.closed()
    return Response(status_code=204)


@app.get("/hub/instance")
def hub_instance() -> dict:
    """Who this hub is, for a second start to find (app/desktop.py)."""
    return instance.info(busy=_run_in_progress())


@app.post("/hub/quit")
def hub_quit(request: Request) -> Response:
    """Stop this hub, for a newer start; never during a run."""
    if request.url.hostname not in instance.LOOPBACK:      # DNS rebinding
        return Response(status_code=403)
    if request.headers.get(instance.QUIT_HEADER) != str(os.getpid()):
        return Response(status_code=403)        # no header, or meant for another hub
    if not instance.begin_quit():       # from now on _busy() refuses new runs
        return Response(status_code=202)    # already stopping: that stop decides
    try:
        busy = _run_in_progress()
        if not busy:
            threading.Timer(0.3, _quit_if_idle).start()    # answer first, then stop
    except BaseException:
        instance.cancel_quit()
        raise
    if busy:
        instance.cancel_quit()
        return Response(status_code=409)
    return Response(status_code=202)


@app.post("/hub/restart", response_class=HTMLResponse)
def hub_restart(request: Request, expect: str = Form("")) -> HTMLResponse:
    """M4c: Restart hub, from its button only (after Merge into the hub):
    stop this hub when nothing runs, and a helper (app/restart.py) starts
    it again the way it was started. Never on its own, never during work.
    `expect`: the commit the update just made; after an update the restart
    happens only if the hub's checkout is still exactly there."""
    if not _htmx(request):
        raise HTTPException(status_code=403, detail="Use the Restart hub button.")
    if expect:
        try:
            now = hub_merge.full_head(hub_project.HUB_ROOT)
        except ProjectError:
            now = ""
        if now != expect:
            return HTMLResponse("The hub's code changed after the update, so it didn't restart. "
                                "Look again before restarting.")
    return _restart(request)


def _restart(request: Request, again: list[str] | None = None) -> HTMLResponse:
    """Stop when nothing runs; the helper then runs `again` (None: the
    command this hub was started with)."""
    if not instance.claim("restart"):           # from now on no new runs start
        return HTMLResponse("Agent Hub is already stopping or restarting.")
    try:
        busy = _hub_working() or bool(_claimed)
    except BaseException:
        instance.release("restart")
        raise
    if busy:
        instance.release("restart")
        return HTMLResponse("Something is running (a run, plan, pipeline, the hub's tests or a git action). "
                            "Restart when it has finished.")
    stop = functools.partial(_restart_if_idle, again) if again else _restart_if_idle
    threading.Timer(0.3, stop).start()      # answer first, then stop
    return templates.TemplateResponse(request, "_restarting.html", {"pid": os.getpid()})


def _restart_if_idle(again: list[str] | None = None) -> None:
    """Like _quit_if_idle(), with the helper started just before the stop."""
    try:
        if idle_after_starts(timeout_s=10) and not _hub_working():
            port = int(os.environ.get("HUB_PORT", "8000"))
            host = os.environ.get("HUB_HOST", "127.0.0.1")
            host = "127.0.0.1" if host in ("0.0.0.0", "") else host       # where to look, not where to bind
            restart.start_helper(os.getpid(), host, port, again or restart.command(),
                                 settings.db_path.parent / "hub-restart.log")
            instance.request_quit()
            return
        log.warning("not restarting: something started meanwhile.")
    except Exception as exc:        # noqa: BLE001 (a timer thread: report, don't stay half-stopped)
        log.warning(f"could not restart: {exc}")
    instance.release("restart")


def _quit_if_idle() -> None:
    """Stop, unless a run was let in just before the quit was accepted: wait
    until every request that may be starting one has finished, then look."""
    try:
        if idle_after_starts(timeout_s=10):
            instance.request_quit()
            return
    except Exception as exc:        # noqa: BLE001 (a timer thread: report, don't stay half-stopped)
        log.warning(f"could not stop: {exc}")
    instance.cancel_quit()


def idle_after_starts(timeout_s: float) -> bool:
    """With `instance.quitting` set (no new runs): True once every request
    that may be starting one has finished and nothing is running. Also used
    by the desktop window before it closes."""
    return instance.wait_for_posts(timeout_s) and not _run_in_progress()


def watch_browser(interval_s: float = 1.0):
    """Browser mode: stop once the last hub page is closed, through the same
    gate as /hub/quit, so a run let in just before it keeps the hub up."""
    return autoclose.watch(presence, _run_in_progress, stop=instance.request_quit,
                           interval_s=interval_s,
                           begin=lambda: instance.claim("autoclose"),
                           cancel=lambda: instance.release("autoclose"),
                           settle=lambda: idle_after_starts(timeout_s=10))


def _themes() -> list[str]:
    return sorted(path.stem for path in THEMES_DIR.glob("*.css"))


def _run_in_progress() -> bool:
    """A run, plan or pipeline, or a Git panel action or removal (_claimed)."""
    if _claimed or pipeline.any_active() or plans.any_active():
        return True
    with closing(connect(settings.db_path)) as conn:
        return any_run_in_progress(conn)


# Starting a run, plan or pipeline, and claiming a project for a Git panel
# action, happen under this lock: each checks _busy() and starts (or claims)
# before the next may check (GH1). Held only for that quick step, never
# through a run or a git command, so async routes never wait long on it.
_admission = threading.Lock()
_claimed: set[int] = set()         # project ids held by a Git panel action or a removal
BUSY_ERROR = "This project already has a run in progress. Wait for it to finish."


def _hub_working() -> bool:
    """A run in progress, a plan or pipeline running, or the hub's own tests
    after a Hub Maintenance run (keep-awake, PA7)."""
    with closing(connect(settings.db_path)) as conn:
        running = any_run_in_progress(conn)
    return running or plans.any_active() or pipeline.any_active() or hub_tests.busy()


def _busy(conn, project_id: int) -> bool:
    """A run in progress, a pipeline or plan between two of its steps, or a
    Git panel action (it may be moving the branch) or a removal; always,
    once the hub has agreed to stop (/hub/quit)."""
    return (instance.quitting.is_set() or project_is_busy(conn, project_id) or pipeline.is_active(project_id)
            or plans.is_active(project_id) or project_id in _claimed)


def _page(request: Request, template: str, context: dict) -> HTMLResponse:
    context["disk_low"] = _disk_low()
    context["theme"] = settings.default_theme
    context["backup_problem"] = backup.problem()
    context["asset_version"] = ASSET_VERSION
    context["themes"] = _themes()
    context["close_with_browser"] = settings.close_with_browser
    context["desktop"] = instance.is_desktop()
    context["health"] = health
    context["tool_health"] = tool_health
    context["quality_positions"] = quality.POSITIONS
    context["quality_default"] = quality.load(QUALITY_FILE).default
    context |= _sidebar_context(context.get("current_project_id"))
    return templates.TemplateResponse(request, template, context)


def _sidebar_context(current: int | None) -> dict:
    with closing(connect(settings.db_path)) as conn:
        rows = sidebar_projects(conn)
    return {"sidebar": rows, "bar": workbench.bar(rows, load_types(TYPES_DIR)),
            "current_project_id": current,
            "current_project_uid": next((row["uid"] for row in rows if row["id"] == current), None)}


def _projects_fragment(request: Request, context: dict) -> HTMLResponse:
    """The projects section, plus an htmx event that refreshes the sidebar."""
    response = templates.TemplateResponse(request, "_projects.html", context)
    response.headers["HX-Trigger"] = "projects-changed"
    return response


def _still_there(conn, project) -> None:
    """At run admission: the project read earlier still exists and is the
    same one: same uid (SQLite may give a removed project's id to a new one;
    a uid is never reused) and folder. Otherwise 404, never a run in the
    wrong place."""
    now = get_project(conn, project["id"])
    if now is None or now["uid"] is None or (now["uid"], now["path"]) != (project["uid"], project["path"]):
        raise HTTPException(status_code=404, detail="Project not found")


def _project_or_404(conn, project_id: int):
    project = get_project(conn, project_id)
    asked = uid_paths.asked_uid.get()
    if project is None or (asked is not None and project["uid"] != asked):
        raise HTTPException(status_code=404, detail="Project not found")    # gone, or its id reused
    return project


def _projects_context(conn, form: dict | None = None, error: str | None = None) -> dict:
    return {
        "has_projects": bool(list_projects(conn)),
        "created": None,
        "types": addable_types(load_types(TYPES_DIR)),
        "form": form or {},
        "error": error,
        "import_form": {},
        "import_error": None,
        "github_public": github.config()["public"],     # GH4: the Public box's default
    }


def _task_context(form: dict, project) -> dict:
    allowed = [name for name in tools if _tool_allowed(project, name)]
    return {
        "form": form,
        "task_types": TASK_TYPES,
        "agents": [AUTO, *adapters],
        "tools": allowed,
        "nudge": _tool_nudge(form, project, allowed),
        "quality_positions": quality.POSITIONS,
        "quality_default": quality.load(QUALITY_FILE).default,
        **_model_field_context(form.get("agent", AUTO), form.get("model", "")),
    }


def _tool_nudge(form: dict, project, allowed: list[str]) -> dict | None:
    """With the agent on auto, a hint when the planner's keyword rules say
    the task looks like a job for a tool this project may run, and it is up:
    {"tool", "word"}. Only a tool the hub may run (as on the preview). Only
    a hint; nothing switches by itself."""
    if form.get("agent", AUTO) != AUTO:
        return None
    text = form.get("title", "") + "\n" + form.get("description", "")
    rules = planner.load_config().rules_for(project["type"])
    usable = [rule for rule in rules if rule.worker in allowed and tool_health.get(rule.worker)
              and "hub" in _drivers(project, rule.worker)]
    found = planner.suggest_worker(text, usable)
    return {"tool": found[0], "word": found[1]} if found else None


def _model_field_context(agent: str, chosen: str) -> dict:
    """What the Model list shows: the agent's models, its default, the pick."""
    if agent not in adapters:
        return {"model_agent": None, "models": [], "default_model": None, "chosen_model": ""}
    return {
        "model_agent": agent,
        "models": model_choices(agent, CAPABILITIES_FILE),
        "default_model": run_model(agent, CAPABILITIES_FILE),
        "chosen_model": chosen,
    }


def _quality_model(agent: str, position: str) -> str | None:
    """The model an agent uses at this quality position: the position's
    model when it is in the agent's list, else the agent's default."""
    model = quality.load(QUALITY_FILE).model(agent, position)
    if model and model in model_choices(agent, CAPABILITIES_FILE):
        return model
    return run_model(agent, CAPABILITIES_FILE)


def _pick_model(form: dict, route) -> tuple[str | None, list[str], str | None]:
    """The model for the run: (model or None for the CLI default, notes, error).

    A model picked on the form belongs to the agent picked on the form. If the
    router had to fall back to another agent, that agent uses its own default.
    With none picked, the quality setting picks (v0.4 step 6b).
    """
    chosen = form.get("model", "").strip()
    if not chosen:
        return _quality_model(route.agent, quality.load(QUALITY_FILE).pick(form.get("quality"))), [], None
    asked = form["agent"]
    if asked not in adapters:
        return None, [], "Pick an agent to choose its model."
    if chosen not in model_choices(asked, CAPABILITIES_FILE):
        return None, [], f"{chosen} is not in the model list for {asked} (config/capabilities.yaml)."
    if route.agent == asked:
        return chosen, [], None
    default = run_model(route.agent, CAPABILITIES_FILE)
    note = f"{chosen} is a {asked} model, so {route.agent} uses {default or 'its CLI default'}"
    return default, [note], None


def _task_health(form: dict) -> dict[str, bool]:
    """`health`, except that a model picked on the form is checked itself:
    ollama's health asks for its default model, so a missing default must not
    send a task with an installed pick to another agent, nor a healthy default
    send one with a missing pick to ollama (which would try to download it)."""
    agent, chosen = form["agent"], form.get("model", "").strip()
    if (not chosen or agent not in adapters
            or not getattr(adapters[agent], "health_checks_model", False)):
        return health
    probe = copy.copy(adapters[agent])
    probe.model = chosen
    return {**health, agent: probe.available()}


def _resting() -> dict[str, str]:
    """Agents resting after an "out of usage" reply (app/limits.py), with
    the local time each may run again, for the router."""
    return {agent: until.astimezone().strftime("%H:%M") for agent, until in limits.resting().items()}


def _quota() -> dict[str, tuple[str, float]]:
    """Each agent's fullest usage window, for the router (agents with a known
    percent only)."""
    quota = {}
    for agent, reading in current_usage().items():
        tight = reading.tightest
        if tight is not None:
            quota[agent] = (tight.name, tight.pct_used)
    return quota


def _plan_task(conn, project, form: dict) -> dict:
    """Pick the agent and model and pack the brief.

    Returns route, brief, model, model_notes and error (None when it worked).
    """
    plan = {
        "route": None, "brief": None, "model": None, "model_notes": [], "error": None,
        "followed": None, "command": None, "params": "",
        "quality": quality.load(QUALITY_FILE).pick(form.get("quality")),
    }
    followed, error = _followed_run(conn, project["id"], form.get("follows", ""))
    plan["followed"] = followed
    if followed is not None:
        form["follows_title"] = followed["title"]
        form["previous_params"] = _previous_params(project, followed)
    if error:
        return plan | {"error": error}
    hub_error = _hub_why_not(project)
    if hub_error:
        return plan | {"error": hub_error}
    folder = Path(project["path"])
    if not form["title"].strip():
        return plan | {"error": "Give the task a title."}
    if form["type"] not in TASK_TYPES:
        return plan | {"error": "Pick a task type."}
    if not folder.is_dir():
        return plan | {"error": f"The project folder is missing: {folder}"}
    if form["agent"] in tools:
        if not _tool_allowed(project, form["agent"]):
            return plan | {"error": f"{form['agent']} is a recipe this project's type doesn't list "
                                    "(add it to the type's tools: to use it here)."}
        return plan | _plan_tool(form, folder, plan["quality"])
    project_type = load_types(TYPES_DIR).get(project["type"], {})
    route = pick_agent(form["agent"], form["type"], project_type, load_routing(ROUTING_FILE),
                       _task_health(form), _quota(), resting=_resting())
    plan["route"] = route
    if project["type"] == IDEAS_TYPE and form["agent"] == "ollama" and route.agent != "ollama":
        # Ask Qwen / Reply promise no tokens: never fall through to a paid agent.
        return plan | {"error": QWEN_DOWN_ERROR}
    if route.agent is None:
        reason = route.reason if "usage limit" in route.reason else "No agent is available"
        return plan | {"error": f"{reason[:1].upper()}{reason[1:]}. Check the CLIs, then press Recheck."}
    model, notes, error = _pick_model(form, route)
    if error:
        return plan | {"error": error}
    # A fix (app/fixretry.py) runs unattended: it never stops to ask.
    may_ask = not form.get("no_ask") and _may_ask(route.agent, followed)
    brief = build_brief(
        form["title"],
        form["description"],
        folder,
        list_assets(conn, project["id"]),
        budget_for(route.agent, CAPABILITIES_FILE),
        thread_for(conn, followed["id"], THREAD_RUNS) if followed is not None else (),
        _output_rules(route.agent, may_ask),
        project_type.get("checklist") if route.agent != "ollama" else (),     # Ollama only writes text
        tool_guides(tools, project_type.get("tools"), f"{form['title']}\n{form['description']}")
        if route.agent != "ollama" else None,
    )
    return plan | {"brief": brief, "model": model, "model_notes": notes, "may_ask": may_ask}


def _may_ask(agent: str, followed=None) -> bool:
    """Ask first is When unclear (R3), the agent can work (not Ollama), and
    this is not the answer to the followed run's questions: a task asks once."""
    return (agent != "ollama" and reports.load(REPORTS_FILE).ask_first == "when_unclear"
            and not (followed is not None and followed["task_status"] == QUESTIONS))


def _output_rules(agent: str, may_ask: bool = False) -> str:
    """A single task's output rules: the agent's own, plus the SUMMARY block
    when Report style is Summary (R2), plus leave to ask first (R3). Never
    for Ollama: it only writes text."""
    rules = adapters[agent].output_rules or OUTPUT_RULES
    if agent == "ollama":
        return rules
    if reports.load(REPORTS_FILE).style == "summary":
        rules = reports.with_summary(rules)
    return reports.with_ask(rules) if may_ask else rules


def _plan_tool(form: dict, folder: Path, position: str) -> dict:
    """The plan for a task sent to a hub tool: no brief, no model, just the
    command it would run (the description holds name=value parameters, and
    the quality setting adds its own for names the description leaves out)."""
    name = form["agent"]
    route = pick_tool(name, tool_health, can_drive(name, CAPABILITIES_FILE))
    if route.agent is None:
        return {"route": route, "error": route.reason[0].upper() + route.reason[1:] + "."}
    # A retry (app/fixretry.py) replays the failed run's own parameters
    # exactly, as checked for signing: the quality setting adds nothing now.
    params = (form["description"] if form.get("exact_params") else
              quality.load(QUALITY_FILE).tool_params(name, form["description"], position))
    try:
        command = tools[name].command_line(params, folder)
    except ParamError as exc:
        if not tool_rewrite.is_params(form["description"]) and _qwen_up():
            return {"route": route, "rewrite": True,
                    "error": f"The description isn't name=value lines. Qwen can turn your words into "
                             f"{name}'s parameters (free, on this computer): press Rewrite with Qwen, "
                             "check the result, then send it."}
        return {"route": route, "error": f"{exc}. Write one name=value per line in the description."}
    return {"route": route, "command": command, "params": params}


def _ask_qwen(brief: str, folder: Path):
    """Qwen's answer to a brief, run here and now (it waits for the
    one-heavy-job lock). Not a run: nothing is recorded or committed."""
    qwen = copy.copy(adapters["ollama"])
    qwen.model = run_model("ollama", CAPABILITIES_FILE)
    qwen.run_timeout_s = run_timeout_s("ollama", CAPABILITIES_FILE)
    return run_with_lock(qwen, brief, folder)


def _qwen_up() -> bool:
    return bool(health.get("ollama")) and "ollama" in adapters


def _previous_params(project, run) -> str:
    """The parameters a tool run used (its brief file), for a follow-up of it."""
    if run is None or run["agent"] not in tools or not run["brief_path"]:
        return ""
    try:
        text = (Path(project["path"]) / run["brief_path"]).read_text(encoding="utf-8")
    except OSError:
        return ""
    return tool_rewrite.previous_params(text)


def _pipeline_context(project, form: dict | None = None) -> dict:
    """The project type's pipeline steps for the project page; empty for a
    type without one."""
    project_type = load_types(TYPES_DIR).get(project["type"], {})
    steps = pipeline.load_steps(project_type, tools, tool_health, lambda tool: _drivers(project, tool))
    return {"pipeline_steps": steps, "pipeline_form": form or {}, "pipeline_error": None}


def _has_printer(project) -> bool:
    """A project whose type lists the printer, and the printer tool exists."""
    return "printer" in tools and "printer" in (load_types(TYPES_DIR).get(project["type"], {}).get("tools") or [])


def _grant_access(adapter, agent: str, project) -> None:
    """Give the run the project's extra folders and commands (config/access.yaml)."""
    adapter.run_args = access.extend(agent, adapter.run_args, access.for_project(project["name"], project_folder=Path(project["path"])))


def _agent_tools_on(folder: Path) -> bool:
    try:
        return mcp_config.is_enabled(folder)
    except (OSError, ValueError):
        return False


def _agent_tools_context(project) -> dict:
    """The Agent tools panel: on or off, and which tools each agent gets."""
    names = [name for name, tool in tools.items() if not getattr(tool, "hub_only", False)]
    drivers = {name: _drivers(project, name) for name in names}
    per_agent = {agent: [name for name in names if agent in drivers[name]]
                 for agent in adapters if mcp_config.agent_args(agent, Path(project["path"]))}
    return {"agent_tools_on": _agent_tools_on(Path(project["path"])),
            "agent_tools": per_agent, "agent_tools_error": None}


def _pipeline_error(conn, project, all_steps, steps: list[tuple[str, str]]) -> str | None:
    """Why the pipeline can't start, or None."""
    if not all_steps:
        return "This project type has no pipeline."
    blocked = [f"{step.tool}: {step.reason}" for step in all_steps if step.state == "blocked"]
    if blocked:
        return "Can't run the pipeline. " + "; ".join(blocked) + "."
    if not steps:
        return "No step of this pipeline has a tool yet."
    if _busy(conn, project["id"]):
        return "This project already has a run in progress. Wait for it to finish."
    folder = Path(project["path"])
    if not folder.is_dir():
        return f"The project folder is missing: {folder}"
    for index, (tool, params) in enumerate(steps):
        try:
            # The first step must be able to run now. Later steps work on what
            # earlier ones make, so only their parameters are checked here.
            if index == 0:
                tools[tool].command_line(params, folder)
            else:
                parse_params(params)
        except ParamError as exc:
            return f"{tool}: {exc}"
    return None


def _tool_for_run(name: str):
    """A copy of the tool with its time limit, so a run's settings never leak."""
    tool = copy.copy(tools[name])
    tool.run_timeout_s = timeout_s(name, CAPABILITIES_FILE)
    return tool


def _rescan(project_id: int, folder: Path) -> None:
    with closing(connect(settings.db_path)) as conn:
        if folder.is_dir():
            scan_project(conn, project_id, folder)


def _followed_run(conn, project_id: int, value: str):
    """The run a follow-up continues: (run or None, error or None)."""
    if not value.strip():
        return None, None
    run = get_run(conn, int(value)) if value.strip().isdigit() else None
    if run is None or run["project_id"] != project_id:
        return None, "The run this follows up on is not in this project any more."
    return run, None


def _run_and_rescan(run_id: int, project_id: int, adapter, brief: str, folder: Path, note: str,
                    announce: bool = True) -> None:
    """The background job: do the run, then bring the asset index up to date.
    `announce` False: a step of a whole plan (M2's fix and retry), which
    announces itself once."""
    execute_run(settings.db_path, run_id, adapter, brief, folder, note, announce=announce)
    with closing(connect(settings.db_path)) as conn:
        plans.rest_if_limited(get_run(conn, run_id), load_routing(ROUTING_FILE)["rest_minutes"])
        if folder.is_dir():
            scan_project(conn, project_id, folder)
    _auto_fix(run_id)


def _run_context(run_id: int, with_thread: bool = True, with_diff: bool = False) -> dict:
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id, diff=with_diff)
        next_runs = followed_by(conn, run_id) if run is not None else []
        answered_by = answering_run(conn, run_id) if run is not None and run["task_status"] == QUESTIONS else None
        limited = run is not None and _limited(run)
        retried = retried_as(conn, run) if limited else None
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        brief_file = Path(run["project_path"]) / "runs" / f"{run_id}-brief.md"
        brief = brief_file.read_text(encoding="utf-8")
    except OSError:
        brief = ""
    is_tool = _is_tool(run)
    fix_why_not = _fix_why_not(run, is_tool)
    style = reports.load(REPORTS_FILE).style
    summary = questions = None      # R2, R3: only an agent's finished run
    if run["finished_at"] is not None and not is_tool:
        if run["task_status"] == QUESTIONS:     # set only when the hub let it ask, and it did
            questions = reports.parse_questions(run["stdout"])
        if questions is None and style == "summary":
            summary = reports.parse_summary(run["stdout"])
    turns, earlier = [], None
    if with_thread:     # C1: the thread as a chat (the page and its poll only)
        with closing(connect(settings.db_path)) as conn:
            turns, earlier = chat.thread(conn, run_id, style, _is_tool)
    return {
        "run": run,
        "brief": brief,
        "is_tool": is_tool,
        "stopping": stopping.asked(run_id),
        "in_plan": plans.is_active(run["project_id"]),
        "can_judge": _can_judge(run),
        "sends": run["title"].startswith("Schedule ") and run["title"].endswith(" in Metricool"),
        "files_changed": json.loads(run["files_changed"] or "[]"),
        "next_runs": next_runs,
        # Out of usage: send the same task to another agent (Dan, 2026-12-01).
        "limited": limited,
        "retried": retried,
        "retry_agents": _retry_agents(run["agent"]) if limited and retried is None and not _hub_only(run) else [],
        "hub_only": _hub_only(run),
        "plan_id": run_id if plans.plan_path(Path(run["project_path"]), run_id).is_file() else None,
        # Keep polling after this run ends while its pipeline starts the next step.
        "pipeline_running": pipeline.is_active(run["project_id"]),
        # R2: the agent's own Done / Needs you / Next, shown on top; the rest folds.
        "summary": summary,
        "questions": questions,
        # R4: answering plans again. None: no brief to tell by.
        "is_planner": brief.startswith(planner.HEADING) if brief else None,
        "answered_by": answered_by,
        "turns": turns,
        "earlier": earlier,
        # W2: a captured idea goes to an agent only by the Ideas page's own button;
        # a tool run (a sketch, a build) has its own buttons, and no agent to talk to.
        "can_reply": run["agent"] != ideas.NOTE_AGENT and not is_tool,
        "is_sketch": run["project_path"] is not None and _is_sketch(run),
        # M1: a failed tool run can go to an agent, then run again.
        "fix_why_not": fix_why_not,
        "can_fix": fix_why_not is None,
        "failed_tool": is_tool and run["finished_at"] is not None and run["exit_code"] != 0,
        # M5: a failure that is the hub's own goes to Hub Maintenance, not the project's agent.
        "hub_report_uid": _hub_report_uid(run),
        # M4a: Run the hub's tests, on Hub Maintenance's runs (button only).
        "hub_run": run["finished_at"] is not None and _project_type(run) == hub_project.TYPE,
    }


def _project_type(run) -> str | None:
    with closing(connect(settings.db_path)) as conn:
        row = get_project(conn, run["project_id"])
    return row["type"] if row is not None else None


def _hub_report_form(conn, hub_id: int, run_id: int) -> dict:
    """M5: the task form, written from a run that failed on the hub's side
    in another project; empty if that isn't what the run is."""
    run = get_run(conn, run_id)
    if run is None or run["project_id"] == hub_id or not hub_report.is_hub_side(run):
        return {}
    return {"title": hub_report.title(run), "description": hub_report.description(run),
            "type": "code", "report": str(run_id)}


def _hub_side(run) -> bool:
    """M5: a failure that is the hub's own (hub_report.is_hub_side), outside
    Hub Maintenance: never the project's agent's to fix."""
    return hub_report.is_hub_side(run) and _project_type(run) != hub_project.TYPE


def _hub_report_uid(run) -> str | None:
    """M5: Hub Maintenance's uid when this run's failure is the hub's own
    and it happened in another project; else None (no link)."""
    if not hub_report.is_hub_side(run):
        return None
    with closing(connect(settings.db_path)) as conn:
        row = conn.execute("SELECT id, uid FROM projects WHERE type = ?", (hub_project.TYPE,)).fetchone()
    if row is None or row["id"] == run["project_id"]:
        return None
    return row["uid"]


def _is_sketch(run) -> bool:
    """A Sketchbook run: its picture lives in that project's gallery."""
    with closing(connect(settings.db_path)) as conn:
        row = get_project(conn, run["project_id"])
    return row is not None and row["type"] == SKETCHBOOK_TYPE


def _is_tool(run) -> bool:
    """A run the hub did with a tool, not an agent."""
    return run["agent"] in tools or bool(run["command"])


@app.post("/runs/{run_id}/reply", response_class=HTMLResponse)
def reply(background: BackgroundTasks, run_id: int, message: str = Form(""),
          project: str = Form("")) -> Response:
    """The run page's chat bar (C1): the answers if the run asked, else a
    follow-up started at once. `project` is the page's project uid."""
    new_id, error = reply_run(background, run_id, project, message)
    if new_id is None:
        return HTMLResponse(escape(error))
    return Response(headers={"HX-Redirect": f"/runs/{new_id}"})


def reply_run(background, run_id: int, project_uid: str, message: str) -> tuple[int | None, str | None]:
    """Reply to a run: answer its questions (`answer_run()`), or start a
    follow-up with the same agent and model (auto if it is resting or was a
    tool), `message` as its request. (run id, None) or (None, why not)."""
    if not message.strip():
        return None, "Write a message first."
    context = _run_context(run_id, with_thread=False)
    run = context["run"]
    if project_uid != run["project_uid"]:       # a run id SQLite gave to another project's run
        return None, "This page is out of date: open the run again."
    if run["agent"] == ideas.NOTE_AGENT:
        return None, "This is a captured idea: use Give to agent on the Ideas page."
    if context["is_tool"]:
        return None, f"{run['agent']} is a tool, not an agent: start it again from its own page."
    if context["questions"]:
        return answer_run(background, run_id, project_uid, message)
    if run["finished_at"] is None:
        return None, "This run is still going: wait for it to finish."
    with closing(connect(settings.db_path)) as conn:
        row = _project_or_404(conn, run["project_id"])
    if row["uid"] != project_uid:
        return None, "This page is out of date: open the run again."
    agent = AUTO if run["agent"] in limits.resting() else run["agent"]
    model = run["model"] if agent != AUTO and run["model"] in model_choices(agent, CAPABILITIES_FILE) else ""
    form = task_form("Follow-up: " + run["title"].removeprefix("Follow-up: "), message.strip(),
                     run["task_type"], agent, model, str(run_id))
    # The bar names the agent: never send it to another one quietly.
    new_id, plan = _start_task(background, row, form, expect_agent=None if agent == AUTO else agent)
    return new_id, plan["error"]


# --- Fix and retry (M1, Dan 2026-12-11; app/fixretry.py) --------------------------

def _chain(run, limit: int = 12) -> list[dict]:
    """The run, then the run it follows, and so on back (at most `limit`)."""
    chain, seen = [], set()
    with closing(connect(settings.db_path)) as conn:
        while run is not None and run["id"] not in seen and len(chain) < limit:
            seen.add(run["id"])
            chain.append({"id": run["id"], "title": run["title"]})
            run = get_run(conn, run["follows_run_id"]) if run["follows_run_id"] else None
    return chain


def _fix_why_not(run, is_tool: bool) -> str | None:
    """Why the page won't offer Fix and retry, and the route refuses it."""
    why = fixretry.why_not(run, is_tool, _chain(run), fixretry.load_config().max_attempts)
    if why is None and _hub_side(run):
        why = ("The hub itself failed here (a traceback in its own code), not the project: "
               "report it to Hub Maintenance instead.")
    if why is None and _saved_params(run) is None:
        why = "This run's parameters can't be read (runs/<id>-brief.md), so it can't be run again the same way."
    return why


def _saved_params(run) -> str | None:
    """A tool run's parameters from its brief file; None if the file is missing or unreadable."""
    if not run["brief_path"] or not run["project_path"]:
        return None
    try:
        text = (Path(run["project_path"]) / run["brief_path"]).read_text(encoding="utf-8")
    except OSError:
        return None
    return tool_rewrite.previous_params(text)


@app.post("/runs/{run_id}/fix", response_class=HTMLResponse)
def fix_and_retry(background: BackgroundTasks, run_id: int, project: str = Form("")) -> Response:
    """Fix and retry a failed tool run: an agent fixes the project, then the
    hub runs the same tool again. `project` is the page's project uid."""
    new_id, error = fix_run(background, run_id, project)
    if new_id is None:
        return HTMLResponse(escape(error))
    return Response(headers={"HX-Redirect": f"/runs/{new_id}"})


class _Then:
    """`add_task()` that runs `after(run id)` once a run's job is done, on the
    same thread (`_schedule()` passes the run id first)."""

    def __init__(self, background, after):
        self.background, self.after = background, after

    def add_task(self, fn, *args) -> None:
        def both():
            try:
                fn(*args)
            finally:
                self.after(args[0])
        self.background.add_task(both)


class _Now:
    """`add_task()` that runs the job here and now (for a caller already in a background job)."""

    def add_task(self, fn, *args) -> None:
        fn(*args)


_fixing = threading.Lock()      # one fix per failed run, even pressed twice


def fix_run(background, run_id: int, project_uid: str) -> tuple[int | None, str | None]:
    """Start the fix of a failed tool run (app/fixretry.py): an agent follow-up
    that never asks first; when it worked and changed files, the same tool
    runs again with the same parameters, following the fix.
    (fix run id, None) or (None, why not)."""
    with _fixing:
        context = _run_context(run_id, with_thread=False)
        run = context["run"]
        if project_uid != run["project_uid"]:
            return None, "This page is out of date: open the run again."
        if context["fix_why_not"]:
            return None, context["fix_why_not"]
        if context["next_runs"]:
            return None, "This run already has a follow-up: open it below."
        with closing(connect(settings.db_path)) as conn:
            row = _project_or_404(conn, run["project_id"])
        params = _saved_params(run)
        if params is None:      # gone since the page was drawn
            return None, "This run's parameters can't be read (runs/<id>-brief.md), so it can't be run again the same way."
        form = task_form(fixretry.fix_title(run["title"]),
                         fixretry.fix_description(run["agent"], params, run["exit_code"], run["stdout"], run["stderr"]),
                         "code", AUTO, "", str(run_id))
        form["no_ask"] = True
        tool, title, task_type = run["agent"], run["title"], run["task_type"]

        def retry(fix_id: int) -> None:
            with closing(connect(settings.db_path)) as conn:
                done = get_run(conn, fix_id)
                current = get_project(conn, row["id"])
            if not fixretry.should_retry(done) or fixretry.signs(tool, params) or stopping.asked(fix_id):
                return
            if current is None or current["uid"] != row["uid"]:
                return
            if tool not in tools:       # a recipe removed meanwhile: never let routing pick an agent
                with closing(connect(settings.db_path)) as conn:
                    add_note(conn, fix_id, f"Fix and retry: {tool} was not run again: it is no longer a tool.")
                return
            again = task_form(fixretry.retry_title(title), params, task_type, tool, "", str(fix_id))
            again["exact_params"] = True        # exactly what signs() checked
            new_id, plan = _start_task(_Now(), current, again)
            if new_id is None:      # shown on the fix's page, not lost in the console
                with closing(connect(settings.db_path)) as conn:
                    add_note(conn, fix_id, f"Fix and retry: {tool} was not run again: {plan['error']}")

        new_id, plan = _start_task(_Then(background, retry), row, form)
        return new_id, plan["error"]


def _auto_fix(run_id: int) -> None:
    """M2: a tool run that just failed starts its own fix and retry, on its
    own thread, unless fixretry.auto_why_not() says no. A failed retry comes
    back here, so the cap in fixretry stops the chain. Never raises: it runs
    at the end of a run's job."""
    try:
        with closing(connect(settings.db_path)) as conn:
            run = get_run(conn, run_id)
        if run is None or run["exit_code"] in (0, None) or not _is_tool(run) or stopping.asked(run_id):
            return
        if plans.is_active(run["project_id"]):      # a plan fixes its own steps (_fix_plan_step)
            return
        config = fixretry.load_config()
        chain = _chain(run)
        if fixretry.auto_why_not(run, True, chain, config) is not None or _hub_side(run):
            if config.auto and fixretry.attempts(chain) >= config.max_attempts > 0:
                with closing(connect(settings.db_path)) as conn:
                    add_note(conn, run_id, f"Fix and retry stopped after {config.max_attempts} fixes: "
                                           "look at the attempts above, then fix it by hand.")
            return
        new_id, error = fix_run(_Threads(), run_id, run["project_uid"])
        if new_id is None:
            with closing(connect(settings.db_path)) as conn:
                add_note(conn, run_id, f"Automatic fix and retry didn't start: {error}")
    except Exception as exc:
        log.warning(f"automatic fix of run {run_id} failed: {exc}")


@app.post("/runs/{run_id}/hub-tests", response_class=HTMLResponse)
def run_hub_tests(background: BackgroundTasks, run_id: int, project: str = Form("")) -> HTMLResponse:
    """M4a, button only (Dan, 2026-12-13): the hub's whole test suite on
    Hub Maintenance's branch as it is now, run with Dan's own permissions,
    so only after Dan has read the changes. The result is a note on this
    run. `project` is the page's project uid."""
    with _admission:        # never while a merge changes the hub's files; reserved before it ends
        return _reserve_hub_tests(background, run_id, project)


def _reserve_hub_tests(background: BackgroundTasks, run_id: int, project: str,
                       expected: str | None = None) -> HTMLResponse:
    """`expected`: the commit the page showed (the update panel); the suite
    runs only if the branch is still there."""
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
        row = get_project(conn, run["project_id"]) if run is not None else None
    if run is None or row is None or row["uid"] != project:
        return HTMLResponse("This run is gone, or belongs to another project now.")
    if row["type"] != hub_project.TYPE:
        return HTMLResponse("Only Hub Maintenance runs the hub's tests.")
    why = _hub_why_not(row)
    if why:
        return HTMLResponse(escape(why))
    if instance.quitting.is_set():
        return HTMLResponse("Agent Hub is stopping.")
    folder = Path(row["path"])
    try:
        commit = hub_tests.head(folder)
    except (OSError, subprocess.SubprocessError) as exc:
        return HTMLResponse(escape(f"Couldn't read the branch: {exc}"))
    if expected is not None and commit != expected:
        return HTMLResponse("Hub Maintenance has new changes since this page was drawn: look again.")
    if not hub_tests.reserve(commit):
        return HTMLResponse("The hub's tests are already running; try again when they finish.")
    background.add_task(_hub_tests_job, run_id, folder, commit)
    return _hub_tests_status(run_id, row)


@app.get("/runs/{run_id}/hub-tests", response_class=HTMLResponse)
def hub_tests_status(run_id: int) -> HTMLResponse:
    """The run page's hub tests line: running since when, or the result for
    hub/maintenance's commit now, its failing tests and what to do next. It
    reloads itself every 15 seconds while a suite runs."""
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
        row = get_project(conn, run["project_id"]) if run is not None else None
    if row is None or row["type"] != hub_project.TYPE:
        return HTMLResponse("")
    return _hub_tests_status(run_id, row)


def _hub_tests_status(run_id: int, project) -> HTMLResponse:
    context = {"run_id": run_id, "project": project, "running": hub_tests.running(),
               "commit": None, "result": None, "failures": []}
    try:
        context["commit"] = hub_tests.head(Path(project["path"]))
    except (OSError, subprocess.SubprocessError):
        pass
    if context["commit"]:
        context["result"] = hub_tests.tested(_hub_test_results(), Path(project["path"]), context["commit"])
        context["failures"] = hub_tests.failures(context["result"])
    return HTMLResponse(templates.get_template("_hub_tests_status.html").render(context))


@app.get("/projects/{project_id}/hub-merge", response_class=HTMLResponse)
def hub_merge_panel(request: Request, project_id: int) -> HTMLResponse:
    return _hub_merge_action(request, project_id, None)


@app.post("/projects/{project_id}/hub-merge", response_class=HTMLResponse)
def hub_merge_now(request: Request, project_id: int, commit: str = Form(""), target: str = Form(""),
                  tip: str = Form("")) -> HTMLResponse:
    """M4b: merge the confirmed hub/maintenance commit into the confirmed
    running branch, still at the confirmed tip."""
    return _hub_merge_action(request, project_id, "merge", (commit, target, tip))


@app.post("/projects/{project_id}/hub-merge/bring-in", response_class=HTMLResponse)
def hub_merge_bring_in(request: Request, project_id: int, target: str = Form(""),
                       tip: str = Form("")) -> HTMLResponse:
    """M4b: the running hub's branch, at the tip the page showed, into
    hub/maintenance, so it can be tested and merged."""
    return _hub_merge_action(request, project_id, "bring_in", ("", target, tip))


@app.post("/projects/{project_id}/hub-merge/test", response_class=HTMLResponse)
def hub_merge_test(request: Request, background: BackgroundTasks, project_id: int,
                   commit: str = Form("")) -> HTMLResponse:
    """Test the changes, from the update panel: the same suite as the run
    page's button, noted on Hub Maintenance's latest finished run, and only
    on the commit the panel showed (`commit`)."""
    if not _htmx(request):
        raise HTTPException(status_code=403, detail="Use the panel's buttons.")
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        latest = conn.execute("SELECT runs.id FROM runs JOIN tasks ON tasks.id = runs.task_id "
                              "WHERE tasks.project_id = ? AND runs.finished_at IS NOT NULL "
                              "ORDER BY runs.id DESC LIMIT 1", (project["id"],)).fetchone()
    problem = "Hub Maintenance has no finished run yet." if latest is None else None
    if latest is not None:
        with _admission:
            answer = _reserve_hub_tests(background, latest[0], project["uid"], expected=commit)
        if hub_tests.running() is None:
            problem = answer.body.decode("utf-8", "replace")
    return _hub_merge_action(request, project_id, None, problem=problem)


def _hub_merge_action(request: Request, project_id: int, action: str | None,
                      confirmed: tuple[str, str, str] = ("", "", ""), problem: str | None = None) -> HTMLResponse:
    """Draw Hub Maintenance's Merge into the hub panel, after `action` if any.
    Merging changes the running hub's own files, so it waits until nothing
    runs anywhere, and holds the admission lock so nothing starts meanwhile.
    Bringing in only touches Hub Maintenance's worktree: it waits for that
    project alone. Actions come only from the panel's htmx buttons."""
    if action is not None and not _htmx(request):
        raise HTTPException(status_code=403, detail="Use the panel's buttons.")
    context = {"error": problem, "notice": None, "merge": None, "running": None, "merged": False}
    with _admission, closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        if project["type"] != hub_project.TYPE:
            raise HTTPException(status_code=404, detail="Only Hub Maintenance merges into the hub.")
        context["project"] = project
        why = _hub_why_not(project)
        busy = _busy(conn, project_id)
        if action is not None and why:
            context["error"] = why
        elif action == "merge":
            if busy or _hub_working() or any(_claimed):
                context["error"] = ("Something is running (a run, plan, pipeline, the hub's tests or a git "
                                    "action): merging changes the hub's own files, so wait for it to finish.")
            else:
                try:
                    context["notice"] = hub_merge.merge(hub_project.HUB_ROOT, _hub_test_results(), *confirmed)
                    context["merged"] = hub_merge.full_head(hub_project.HUB_ROOT)   # restart only onto this
                except ProjectError as exc:
                    context["error"] = str(exc)
        elif action == "bring_in":
            if busy:
                context["error"] = "A run, plan, pipeline or git action is in progress here. Wait for it to finish."
            else:
                _claimed.add(project_id)
    if action == "bring_in" and project_id in _claimed and context["error"] is None:
        try:
            context["notice"] = hub_merge.bring_in(Path(project["path"]), hub_project.HUB_ROOT, *confirmed[1:])
        except ProjectError as exc:
            context["error"] = str(exc)
        finally:
            with _admission:
                _claimed.discard(project_id)
    try:
        if why is None:
            context["merge"] = hub_merge.state(hub_project.HUB_ROOT, _hub_test_results())
            context["merge"]["failures"] = hub_tests.failures(context["merge"]["tests"])
            context["running"] = _running_code()
        else:
            context["error"] = context["error"] or why
    except ProjectError as exc:
        context["error"] = context["error"] or str(exc)
    context["testing"] = hub_tests.running()
    return templates.TemplateResponse(request, "_hub_merge.html", context)


def _running_code() -> dict:
    """M4c: the code this hub started with, and whether its branch has moved
    on since (Restart hub is offered then)."""
    started = instance.code_version()                   # "branch (abc1234)", read at startup
    try:
        now = hub_merge.short_head(hub_project.HUB_ROOT)
    except ProjectError:
        now = ""
    return {"started": started, "now": now, "stale": bool(now) and f"({now})" not in started}


def _hub_test_results() -> Path:
    """M4a's results, in the hub's data folder: never where an agent writes."""
    return settings.db_path.parent / "hub-tests"


def _hub_tests_job(run_id: int, folder: Path, commit: str) -> None:
    """Holds the reservation made by the button until the result is noted."""
    try:
        _note_hub_tests(run_id, folder, commit)
    finally:
        hub_tests.release()


def _note_hub_tests(run_id: int, folder: Path, commit: str) -> None:
    try:
        line = hub_tests.note(hub_tests.run_tests(folder, commit, _hub_test_results()))
    except hub_tests.Stopped:
        line = "Hub tests stopped: the hub closed during them."
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        line = f"Hub tests didn't run: {exc}"
    with closing(connect(settings.db_path)) as conn:
        add_note(conn, run_id, line)


def _fix_plan_step(project, run_id: int, still_running, announce: bool) -> tuple[int | None, list[str]]:
    """M2 in a plan: fix a failed tool step and run it again, here and now,
    while the plan holds the project. (the id of the run that finally
    worked, or None: the step then fails as before; the agents that made
    fixes, so a review never goes to them). `still_running()` is checked
    before each fix and retry: a stopped plan starts neither. `announce`:
    False in a whole plan, which announces itself once. Never raises."""
    fixers: list[str] = []
    try:
        config = fixretry.load_config()
        while True:
            with closing(connect(settings.db_path)) as conn:
                run = get_run(conn, run_id)
                row = get_project(conn, project["id"])
            if run is None or row is None or run["exit_code"] == 0:
                return (None if run is None or row is None else run_id), fixers
            if (fixretry.auto_why_not(run, _is_tool(run), _chain(run), config) is not None or _hub_side(run)
                    or not still_running()):
                return None, fixers
            params = _saved_params(run)
            if params is None:
                return None, fixers
            tool = run["agent"]
            form = task_form(fixretry.fix_title(run["title"]),
                             fixretry.fix_description(tool, params, run["exit_code"], run["stdout"], run["stderr"]),
                             "code", AUTO, "", str(run_id))
            form["no_ask"], form["quiet"] = True, not announce
            fix_id, plan = _start_task(_Now(), row, form, plan_owned=True)
            if fix_id is None:
                with closing(connect(settings.db_path)) as conn:
                    add_note(conn, run_id, f"Automatic fix and retry didn't start: {plan['error']}")
                return None, fixers
            with closing(connect(settings.db_path)) as conn:
                fixed = get_run(conn, fix_id)
            if fixed is not None and fixed["agent"] not in fixers:
                fixers.append(fixed["agent"])
            if (not fixretry.should_retry(fixed) or fixretry.signs(tool, params) or tool not in tools
                    or not still_running()):
                return None, fixers
            again = task_form(fixretry.retry_title(run["title"]), params, run["task_type"], tool, "", str(fix_id))
            again["exact_params"], again["quiet"] = True, not announce
            retry_id, plan = _start_task(_Now(), row, again, plan_owned=True)
            if retry_id is None:
                with closing(connect(settings.db_path)) as conn:
                    add_note(conn, fix_id, f"Fix and retry: {tool} was not run again: {plan['error']}")
                return None, fixers
            run_id = retry_id
    except Exception as exc:
        log.warning(f"fixing plan step run {run_id} failed: {exc}")
        return None, fixers


_answering = threading.Lock()   # one answer per question run, even sent twice


@app.post("/runs/{run_id}/answer", response_class=HTMLResponse)
def answer_questions(background: BackgroundTasks, run_id: int, answers: str = Form(""),
                     project: str = Form("")) -> Response:
    """Answer a run's questions from its page (R3). `project` is the page's
    project uid. Sent again (a stale page, a retry), it goes to the run that
    answered."""
    new_id, error = answer_run(background, run_id, project, answers)
    if new_id is None:
        return HTMLResponse(escape(error))
    return Response(headers={"HX-Redirect": f"/runs/{new_id}"})


def answer_run(background, run_id: int, project_uid: str, answers: str) -> tuple[int | None, str | None]:
    """Answer a run's questions: the same task again, following this run,
    with the questions and answers in its description (R3), or the planner
    again (R4). It won't ask again. (run id, None): the answering run, new or
    the one that already answered; (None, why not). Shared by the run page
    and the phone bot (R6). Raises HTTPException(404) if the run is gone."""
    if not answers.strip():
        return None, "Write your answers first."
    with _answering:
        context = _run_context(run_id, with_thread=False)
        run, questions = context["run"], context["questions"]
        if project_uid != run["project_uid"]:       # a run id SQLite gave to another project's run
            return None, "This page is out of date: open the run again."
        if context["answered_by"] is not None:
            return context["answered_by"], None
        if not questions:
            return None, "This run has no questions to answer."
        if context["is_planner"] is None:       # can't tell a plan from a task: don't guess
            return None, "This run's brief can't be read, so it can't be answered here."
        with closing(connect(settings.db_path)) as conn:
            row = _project_or_404(conn, run["project_id"])
        if row["uid"] != project_uid:           # the project went and its id was given again
            return None, "This page is out of date: open the run again."
        description = reports.answered(run["description"] or "", questions, answers)
        if context["is_planner"]:       # R4: plan again with the answers
            return start_planner(background, row, description, answers=run_id)
        # A model picked with a named agent stays; on auto, routing and Quality pick again.
        named = run["asked_agent"] != AUTO and run["model"] in model_choices(run["asked_agent"], CAPABILITIES_FILE)
        form = task_form(run["title"], description, run["task_type"], run["asked_agent"],
                         run["model"] if named else "", str(run_id))
        new_id, plan = _start_task(background, row, form, answers=run_id)
        return new_id, plan["error"]


def _limited(run) -> bool:
    """True if this finished agent run failed because its agent is out of usage."""
    return (run["finished_at"] is not None and run["agent"] in adapters
            and limits.hit_limit(run["exit_code"], run["stdout"], run["stderr"]))


HUB_ONLY_TITLES = ("Trend brief ", "Scripts from ", "Rewrite script ", "Make content ", "Results check ")


def _hub_only(run) -> bool:
    """A run only the hub can redo with its tool limits and its own follow-up
    (trend brief, scripts, results check, schedule run): never offered to another agent as an
    ordinary task."""
    title = run["title"] or ""
    return title.startswith(HUB_ONLY_TITLES) or (title.startswith("Schedule ") and title.endswith(" in Metricool"))


def _retry_agents(spent: str) -> list[str]:
    """The agents a usage-limited run can be sent to instead: up, not
    resting, not the one that ran out (never Ollama: it can't edit files)."""
    resting = limits.resting()
    return [name for name in _agents_up() if name != spent and name not in resting]


# --- plans (v0.4) -------------------------------------------------------------

def _plans_context(project) -> dict:
    """The Plans tab and the Make a plan form: the project's plans, newest first."""
    folder = Path(project["path"])
    ids = plans.plan_ids(folder)
    return {**_plan_rows(project, ids), "plan_count": len(ids),
            "plan_error": None, "plan_description": ""}


@app.get("/projects/{project_id}/plans", response_class=HTMLResponse)
def older_plans(request: Request, project_id: int, before: int) -> HTMLResponse:
    """RV12: the next page of the Plans tab, as table rows."""
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
    ids = [number for number in plans.plan_ids(Path(project["path"])) if number < before]
    return templates.TemplateResponse(request, "_plan_rows.html", {"project": project, **_plan_rows(project, ids)})


def _plan_rows(project, ids: list[int]) -> dict:
    """The first page of these plans: only those are read. `older_plans`: where the next page starts."""
    page = ids[:ROWS_PAGE]
    return {"plans": plans.list_plans(Path(project["path"]), project["id"], page),
            "older_plans": page[-1] if len(ids) > len(page) else None}


def _plan_or_404(project, plan_id: int) -> dict:
    plan = plans.read_plan(Path(project["path"]), plan_id, project["id"])
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found")
    return plan


def _hub_tools(project=None) -> dict[str, list[str]]:
    """Each tool's can_drive, for plans; with a project, a recipe its type
    doesn't list gets none, so plans can't run it there. A tool kept out of
    plans (`in_plans = False`, the installer) gets none either."""
    return {name: [] if not getattr(tool, "in_plans", True)
            else can_drive(name, CAPABILITIES_FILE) if project is None else _drivers(project, name)
            for name, tool in tools.items()}


def _drivers(project, name: str) -> list[str]:
    """Who may run the tool in this project: its can_drive, or nobody for a
    recipe the project's type doesn't list."""
    return can_drive(name, CAPABILITIES_FILE) if _tool_allowed(project, name) else []


def _tool_allowed(project, name: str) -> bool:
    """A recipe may run the project's own scripts, so it is offered only in
    projects whose type lists it in `tools:`. Python tools: always."""
    if not getattr(tools.get(name), "is_recipe", False):
        return True
    return name in (load_types(TYPES_DIR).get(project["type"], {}).get("tools") or [])


def _plan_workers(project_type: dict) -> dict[str, str]:
    """The tools a plan may use, with what each does (its module docstring):
    the hub-run tools the project type lists (all of them when it lists none)."""
    listed = set(project_type.get("tools") or [n for n in tools if not getattr(tools[n], "is_recipe", False)])
    drivers = _hub_tools()
    return {name: help_text(tool)
            for name, tool in tools.items() if name in listed and "hub" in drivers[name]}


def _plan_checker(project):
    """check_plan with this hub's tools, health and the type's rules."""
    config = planner.load_config()
    rules = config.rules_for(project["type"])
    drivers = _hub_tools(project)

    def check(raw: list[dict]) -> list:
        steps = planner.check_plan(raw, tool_health, drivers, health.get("ollama", False),
                                   config.max_steps, rules, config.capabilities)
        routed = _route_installed(steps, raw, Path(project["path"]), drivers)
        if routed is not None:      # a needed tool is installed now: check those steps as its steps
            routed_raw, uses = routed
            steps = planner.check_plan(routed_raw, tool_health, drivers, health.get("ollama", False),
                                       config.max_steps, rules, config.capabilities)
            for step in steps:      # kept, so a recheck starts again from what was asked
                if step.number in uses:
                    step.uses, step.given_input = uses[step.number]
        _add_finder_notes(steps, Path(project["path"]), drivers)
        return steps
    return check


def _needs_finder(folder: Path):
    """(catalog, finder settings, workflow_found) for a project's needs steps."""
    comfyui = tools.get("comfyui")
    folders = [folder / "workflows", *getattr(comfyui, "workflow_dirs", [])]

    def workflow_found(name: str) -> bool:
        return comfyui is not None and any(toolfinder.is_file(f / f"{name}.json") for f in folders)
    return toolfinder.load_catalog(), toolfinder.load_settings(), workflow_found


def _installed_route(found, drivers: dict) -> tuple[str, str] | None:
    """(worker, parameters) when the catalog option for a need is installed,
    ready, and what it `becomes` is a tool that is up and the hub may run."""
    if found.kind != toolfinder.INSTALLED or found.option.not_ready or found.missing_workflow:
        return None
    worker, params = toolfinder.becomes_of(found.option)
    if worker not in tools or not tool_health.get(worker) or "hub" not in drivers.get(worker, []):
        return None
    return worker, params


def _param_line(line: str) -> bool:
    """A `name=value` line, by the tools' own rule (app/tools/base.parse_params)."""
    name, sep, _ = line.strip().partition("=")
    name = name.strip()
    return bool(sep and name and name.replace("_", "").isalnum())


def _with_params(params: str, given: str) -> str:
    """The option's parameters, then the step's own; the step's win. A step
    written as plain text (the planner describes a `needs` step in words,
    G6) gives that text as the prompt."""
    if given.strip() and not any(_param_line(line) for line in given.splitlines()):
        given = "prompt=" + " ".join(given.split())
    names = {line.split("=", 1)[0].strip() for line in given.splitlines() if "=" in line}
    extra = [line for line in params.splitlines() if line.split("=", 1)[0].strip() not in names]
    return "\n".join([*extra, given] if given else extra)


def _route_installed(steps: list, raw: list[dict], folder: Path,
                     drivers: dict) -> tuple[list[dict], dict[int, tuple[str, str]]] | None:
    """raw with each `needs` step whose tool is now installed given to that
    tool (G3b), and for each such step number (option id, its own input);
    None if there is none."""
    needing = [s for s in steps if s.verdict == planner.NEEDS and s.needs and s.number <= len(raw)]
    if not needing:
        return None
    catalog, finder, workflow_found = _needs_finder(folder)
    routed, uses = [dict(entry) for entry in raw], {}
    for step in needing:
        found = toolfinder.resolve(step.needs, catalog, finder, toolfinder.machine, workflow_found)
        route = _installed_route(found, drivers)
        if route is not None:
            entry = routed[step.number - 1]
            given = str(entry.get("input") or "")
            entry["worker"], entry["input"] = route[0], _with_params(route[1], given)
            uses[step.number] = (found.option.id, given)
    return (routed, uses) if uses else None


def _auto_reasons(found, drivers: dict, workflow_found) -> list[str]:
    """Why the hub won't install a need's free option by itself (G3b); empty
    when it will: it fits, passes every `auto_install` rule, the installer
    is up, and what it `becomes` could then run here."""
    if found.kind != toolfinder.FREE_FIT:
        return ["no free option fits this machine"]
    reasons = toolfinder.auto_reasons(found.option, toolfinder.load_auto_rules(), toolfinder.load_settings())
    if not tool_health.get("installer"):
        reasons.append("the installer isn't up")
    worker, _ = toolfinder.becomes_of(found.option)
    if worker not in tools or not tool_health.get(worker) or "hub" not in drivers.get(worker, []):
        reasons.append(f"{worker or 'the tool it becomes'} isn't up or isn't allowed in this project")
    workflow = toolfinder.workflow_of(found.option)
    if workflow and not workflow_found(workflow):
        reasons.append(f"its workflow {workflow} isn't in ComfyUI's workflow folders")
    return reasons


def _auto_option(found, drivers: dict, workflow_found):
    """The option the hub installs by itself for a need (G3b), or None."""
    return None if _auto_reasons(found, drivers, workflow_found) else found.option


def _install_offers(plan: dict) -> dict[int, dict]:
    """For each pending `needs tool` step with a free catalog option that fits
    this machine: the Install button (G3) and why it isn't automatic."""
    needing = [s for s in plan["steps"] if s["verdict"] == planner.NEEDS and s.get("needs")
               and s["status"] == plans.PENDING]
    if not needing or not tool_health.get("installer"):
        return {}
    catalog, finder_settings = toolfinder.load_catalog(), toolfinder.load_settings()
    rules = toolfinder.load_auto_rules()
    offers = {}
    for step in needing:
        found = toolfinder.resolve(step["needs"], catalog, finder_settings, toolfinder.machine)
        if found.kind == toolfinder.FREE_FIT:
            option = found.option
            offers[step["number"]] = {
                "id": option.id,
                "label": f"Install {option.id} (free, {option.size_gb:g} GB, {option.licence or 'licence unknown'})",
                "why": toolfinder.auto_reasons(option, rules, finder_settings),
            }
    return offers


def _declinable(plan: dict) -> dict[int, str]:
    """For each pending `needs tool` step that blocks the plan because a free
    option fits (or is installed but can't run yet), and not declined: that
    option's id, for Go on without it (G5). The installer's health doesn't
    matter: declining needs no install."""
    catalog, finder = toolfinder.load_catalog(), toolfinder.load_settings()
    offers = {}
    for step in plan["steps"]:
        if (step["verdict"] == planner.NEEDS and step.get("needs") and step["status"] == plans.PENDING
                and not _fails_with_advice(plan, step)):
            found = toolfinder.resolve(step["needs"], catalog, finder, toolfinder.machine)
            if found.kind in (toolfinder.FREE_FIT, toolfinder.INSTALLED):
                offers[step["number"]] = found.option.id
    return offers


def _research_offers(plan: dict) -> dict[int, str]:
    """For each pending `needs tool` step whose catalog has no free option
    that fits or is installed: what an agent could look for (G4). Only
    while Claude Code, the agent that can search the web, is up."""
    if research.AGENT not in _agents_up():
        return {}
    catalog, finder = toolfinder.load_catalog(), toolfinder.load_settings()
    offers = {}
    for step in plan["steps"]:
        if step["verdict"] == planner.NEEDS and step.get("needs") and step["status"] == plans.PENDING:
            found = toolfinder.resolve(step["needs"], catalog, finder, toolfinder.machine)
            if found.kind in (toolfinder.NONE, toolfinder.NO_FIT):
                offers[step["number"]] = step["needs"]
    return offers


def _proposal_offers(project, plan: dict) -> dict[int, list[dict]]:
    """For each pending `needs tool` step: the proposals in the project's
    notes for what it needs, not in the catalog yet, each with its problems."""
    needing = {s["number"]: s["needs"] for s in plan["steps"]
               if s["verdict"] == planner.NEEDS and s.get("needs") and s["status"] == plans.PENDING}
    if not needing:
        return {}
    found = proposals.read_notes(Path(project["path"]) / research.NOTES)
    if not found:
        return {}
    catalog = toolfinder.load_catalog()
    known = {option.id for options in catalog.values() for option in options}
    offers = {}
    for number, capability in needing.items():
        for proposal in found:
            entry = proposal.entry
            if proposal.capability != capability or entry.get("id") in known:
                continue
            files = entry.get("files") if isinstance(entry.get("files"), list) else []
            size = sum(f["size_gb"] for f in files if isinstance(f, dict)
                       and proposals.is_number(f.get("size_gb")) and f["size_gb"] > 0)
            offers.setdefault(number, []).append({
                "key": proposal.key, "id": str(entry.get("id")), "capability": capability, "entry": entry,
                "what": str(entry.get("what") or ""), "licence": str(entry.get("licence") or "unknown"),
                "source": str(entry.get("source") or ""), "size_gb": size, "run_id": proposal.run_id,
                "problems": proposals.check(entry, catalog),
            })
    return offers


def _start_research(background: BackgroundTasks, project, capability: str) -> tuple[int | None, str | None]:
    """Start a G4 research run in the project: (run id, None) or (None, why not)."""
    adapter = adapters.get(research.AGENT)
    if adapter is None or research.AGENT not in _agents_up():
        return None, "Claude Code isn't available now, and it is the agent that can search the web."
    finder, rules = toolfinder.load_settings(), toolfinder.load_auto_rules()
    model = research.load_settings().model
    folder = Path(project["path"])
    catalog = toolfinder.load_catalog()
    text = research.brief(capability, toolfinder.machine(finder.comfyui_models), finder.min_free_gb,
                          rules.licences, catalog)
    with _admission, closing(connect(settings.db_path)) as conn:
        _still_there(conn, project)
        if _busy(conn, project["id"]):
            return None, BUSY_ERROR
        task_id = create_task(conn, project["id"], f"Look for a free tool: {capability}",
                              f"G4 research for {capability}", "other", research.AGENT, None)
        run_id = start_run(conn, task_id, research.AGENT, model)
    runner = research.adapter_for(adapter, model, run_timeout_s(research.AGENT, CAPABILITIES_FILE))
    background.add_task(_research_and_record, run_id, runner, text, folder, capability)
    return run_id, None


def _research_and_record(run_id: int, runner, text: str, folder: Path, capability: str) -> None:
    """The background job: the research run, then its proposals in the notes."""
    execute_run(settings.db_path, run_id, runner, text, folder,
                f"G4 research for {capability}: web search and fetch only, no file edits")
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
        if run is not None:
            plans.rest_if_limited(run, load_routing(ROUTING_FILE)["rest_minutes"])
    if run is not None and run["exit_code"] == 0 and folder.is_dir():
        research.record(run["stdout"] or "", capability, run_id, toolfinder.load_catalog(),
                        folder / research.NOTES, plans.now())


def _add_finder_notes(steps: list, folder: Path, drivers: dict) -> None:
    """A step that needs a tool nobody here has gets what the catalog says
    (G2): installed already, a free option to install, why the free ones
    don't fit, or the paid ones. Advice only; nothing is installed."""
    needing = [s for s in steps if s.verdict == planner.NEEDS and s.needs]
    if not needing:
        return
    catalog, finder_settings, workflow_found = _needs_finder(folder)
    for step in needing:
        found = toolfinder.resolve(step.needs, catalog, finder_settings, toolfinder.machine, workflow_found)
        step.note += f" Catalog: {found.note(step.needs)}."
        step.no_free = found.kind in (toolfinder.NONE, toolfinder.NO_FIT)
        auto = _auto_option(found, drivers, workflow_found)
        if auto is not None:
            step.install = auto.id
            step.note += f" The hub installs {auto.id} by itself when this step runs ({auto.size_gb:g} GB, free)."
        target = _disk_short_target(found, catalog.get(step.needs, []), finder_settings)
        if target is not None:
            freeable = inventory.freeable_gb(inventory.load(_inventory_file())[1], on=target)
            if freeable >= 0.1:
                step.note += (f" Removing the unused, superseded and orphan items in Settings >"
                              f" Tools & disk would free {freeable:.1f} GB.")


def _disk_short_target(found, options: list, finder_settings) -> Path | None:
    """The install folder of the first free option that doesn't fit only
    because of disk space (None if none does, or it has no folder)."""
    if found.kind != toolfinder.NO_FIT:
        return None
    for option in options:
        folder = toolfinder.target(option, finder_settings) if option.free else None
        if folder is None:
            continue
        reasons = toolfinder.fits(option, toolfinder.machine(folder), finder_settings.min_free_gb)
        if reasons and all("kept free" in why for why in reasons):
            return folder
    return None


def _route_agent_step(project, task_type: str, exclude: frozenset | set = frozenset(),
                      given: dict | None = None):
    """The router's pick for an agent step: never Ollama (it can't edit
    files), never an agent in `exclude`; `given` counts the plan's steps
    each agent already has, so a plan spreads its work."""
    project_type = load_types(TYPES_DIR).get(project["type"], {})
    up = {name: ok and name != "ollama" and name not in exclude for name, ok in health.items()}
    return pick_agent(AUTO, task_type, project_type, load_routing(ROUTING_FILE), up, _quota(), given,
                      _resting())


def _plan_agents(conn, plan: dict) -> dict[str, int]:
    """How many of the plan's steps each agent has run so far."""
    given: dict[str, int] = {}
    for step in plan["steps"]:
        run = get_run(conn, step["run_id"]) if step.get("run_id") else None
        if run is not None and run["agent"] in adapters and run["agent"] != "ollama":
            given[run["agent"]] = given.get(run["agent"], 0) + 1
        for fixer in step.get("fixed_by", ()):       # M2: it changed the project too
            if fixer in adapters and fixer != "ollama":
                given[fixer] = given.get(fixer, 0) + 1
    return given


NO_REVIEWER = "Every available agent worked on this plan"


def _agents_up() -> list[str]:
    """Agents that can take a step now (never Ollama)."""
    return [name for name, ok in health.items() if ok and name != "ollama" and name in adapters]


def _chosen_agent(name: str):
    """The agent (or reviewer) picked on the plan page, if it is available."""
    up = set(_agents_up())
    return pick_agent(name, "review", {}, {"defaults": {}, "fallback": []}, {n: n in up for n in health})


def _final_review_input(step: dict, plan: dict, given: dict) -> str:
    """The final review's instructions plus what the plan did, so the
    reviewer knows where to look (each run is its own commit)."""
    lines = [step["input"], "", f"The plan: {plan['description']}", "", "Its steps (hub run commits):"]
    for other in plan["steps"]:
        if other is step or other["status"] not in ("done", plans.SKIPPED):
            continue
        run = f", run {other['run_id']}" if other.get("run_id") else ""
        lines.append(f"- {other['number']}. {other['title']} ({other['worker']}{run}, {other['status']})")
    return "\n".join(lines)


def _rows_from_form(form: dict) -> list[dict]:
    """The plan page's step rows (field_<n>) plus the empty new row (field_new)."""
    keys = sorted({key.rsplit("_", 1)[1] for key in form if key.startswith("title_")},
                  key=lambda k: (k == "new", int(k) if k.isdigit() else 0))
    rows = []
    for key in keys:
        title = form.get(f"title_{key}", "").strip()
        if key == "new" and not title:
            continue
        after = [int(n) for n in form.get(f"after_{key}", "").replace(",", " ").split() if n.isdigit()]
        rows.append({
            "number": int(key) if key.isdigit() else None,
            "title": title,
            "worker": form.get(f"worker_{key}", ""),
            "input": form.get(f"input_{key}", ""),
            "reason": form.get(f"reason_{key}", ""),
            "after": after,
            "file": form.get(f"file_{key}", ""),
            "task_type": form.get(f"task_type_{key}", ""),
            "final": form.get(f"final_{key}") == "1",
            "agent": form.get(f"agent_{key}", ""),
            "needs": form.get(f"needs_{key}", ""),
            "check": form.get(f"check_{key}") == "1",       # CK3: stop for Dan's check
            "delete": bool(form.get(f"delete_{key}")),
        })
    return rows


def _htmx(request: Request) -> bool:
    """A request from the hub's own page (htmx), not a cross-site form."""
    return request.headers.get("HX-Request") == "true"


def _answer_check(background, project, plan_id: int, step: dict, action: str, form: dict,
                  htmx: bool) -> str | None:
    """CK2: Looks good (`ok`) or Change it (`change`) on a step waiting for
    Dan's check. `seen` is the run he looked at; `change` his notes (an
    agent or Qwen step) or `input` a tool step's new name=value lines. Then
    the plan carries on: a running plan picks it up itself, a settled one
    starts again if anything can run (or it can settle), a draft runs only a
    changed step again. The page's fields carry the step's number
    (`check_change_<n>`, `check_input_<n>`): a draft's form posts every row.
    Why not, or None."""
    number = step["number"]
    seen = form.get("seen", "")
    if not seen.isdecimal():       # not isdigit(): "²" is a digit int() refuses
        return "Which try did you look at? Reload the page."
    change, new_input, picked = None, None, None
    if action == "choose":      # IP2: one of the pictures or videos that try made
        picked = form.get("picked", "")
        if picked not in [o.path for o in check_choices(project, int(seen))]:
            return "That file isn't one this step made. Reload the page."
    if action == "change":
        if step["worker"] in plans.TEXT_WORKERS:
            change = form.get(f"check_change_{number}", form.get("change", ""))
        else:
            new_input = form.get(f"check_input_{number}", form.get("input", ""))
            try:
                parse_params(new_input)
            except ParamError as exc:
                return str(exc)
    error, plan = plans.answer_check(Path(project["path"]), plan_id, project["id"], step["number"],
                                     int(seen), change, new_input, picked)
    if not error:
        _judge_at_check(project["id"], int(seen), action != "change", change or "")
    if error or plan["status"] == plans.RUNNING:
        return error
    draft = plan["status"] == plans.DRAFT
    if (draft and action != "change") or (not draft and not plans.can_carry_on(plan)):
        return None     # nothing to run: another check or a failed step still holds the rest
    error = _start_plan(background, project, plan_id, plan, single=number if draft else None, htmx=htmx,
                        read_as=plans.fingerprint(plan))
    if not error:
        return None
    # The answer is saved either way: a draft's step waits for its Run, a plan for Carry on (CK3).
    then = f"Press Run on step {number}." if draft else "Press Carry on."
    return f"Your answer is saved, but the step didn't start: {error} {then}"


def _judge_at_check(project_id: int, run_id: int, accepted: bool, reason: str) -> None:
    """RV9: his answer at a check is his word on that run too (RV8). One he
    gave on the run's page stays, reason and all, unless this one differs.
    The plan goes on even if this can't be saved: the run's page has the
    buttons."""
    try:
        with closing(connect(settings.db_path)) as conn:
            run = get_run(conn, run_id)
            if (run is not None and run["project_id"] == project_id and _can_judge(run)
                    and run["accepted"] != int(accepted)):
                judge(conn, run_id, accepted, reason, run["accepted"])
    except sqlite3.Error as exc:
        log.warning(f"the answer at the check was not kept on run {run_id}: {exc}")


def check_choices(project, run_id: int) -> list:
    """IP2: the pictures and videos run `run_id` made that a check can pick one of
    (outputs.Output items; none for a run that isn't this project's)."""
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
    if run is None or run["project_id"] != project["id"]:
        return []
    return outputs.choices(Path(project["path"]), json.loads(run["files_changed"] or "[]"))


def _run_one_step(background: BackgroundTasks, project, plan_id: int, plan: dict,
                  number: int, htmx: bool) -> str | None:
    """Run one step of a draft (v0.4 W4): checked again first, and only
    once the steps it waits for are done. Why not, or None."""
    if plan["status"] != plans.DRAFT:
        return "Only a step of a draft runs on its own; this plan is approved."
    read_as = plans.fingerprint(plan)
    try:   # tools may have stopped or started since the plan was saved
        plans.recheck(plan, plans.raw_steps(plan), _plan_checker(project))
    except planner.PlanError as exc:
        return str(exc)
    if not plans.write_keeping_declined(Path(project["path"]), plan_id, project["id"], plan, read_as):
        return DRAFT_CHANGED
    read_as = plans.fingerprint(plan)       # as just written
    step = next((s for s in plan["steps"] if s["number"] == number), None)
    waits = plans.can_run_alone(plan, step) if step else []
    if waits:
        return f"Step {number} waits for step {', '.join(map(str, waits))}. Run that first."
    if waits is not None:
        note = f": {step['note']}" if step and step["verdict"] in (planner.BLOCKED, planner.NEEDS) else ""
        return f"Step {number} can't run now{note}."
    step["status"] = plans.PENDING
    step.pop("install_tried", None)
    return _start_plan(background, project, plan_id, plan, single=number, htmx=htmx, read_as=read_as)


def _start_plan(background: BackgroundTasks, project, plan_id: int, plan: dict,
                single: int | None = None, htmx: bool = False, expect: str | None = None,
                read_as: str | None = None) -> str | None:
    """Mark the plan running and start it in the background; why not, or
    None. `read_as` (the web) or `expect` (the phone): the fingerprint of the
    plan as read; it starts only if the saved plan is still that one. With `single`, only that step runs and the plan stays a draft.
    A step that installs a tool by itself (G3b) starts only from the plan
    page (`htmx`), never from a cross-site form."""
    folder = Path(project["path"])
    installs = [s for s in plan["steps"] if s.get("install") and s["status"] == plans.PENDING
                and (single is None or s["number"] == single)]
    if installs and not htmx:
        return "A step here installs a tool by itself: start it from the plan page."
    with _admission:
        if instance.quitting.is_set():      # under the lock, like _busy()
            return "Agent Hub is stopping."
        hub_error = _hub_why_not(project)       # M3: before the plan claims the project
        if hub_error:
            return hub_error
        with closing(connect(settings.db_path)) as conn:
            _still_there(conn, project)
            if (project_is_busy(conn, project["id"]) or pipeline.is_active(project["id"])
                    or project["id"] in _claimed):
                return BUSY_ERROR
        if not plans.claim(project["id"]):
            return "This project is already running a plan."
    plan["status"] = plans.RUNNING
    plan.pop("summary_run", None)       # R5: a run again gets its own summary, or none
    plan.pop("summarizing", None)
    if single is not None:
        plan["single"] = single
    if not plans.start_unchanged(folder, plan_id, project["id"], plan, expect if expect is not None else read_as):
        return "The plan changed meanwhile (approved, edited or a free tool declined). Check it and start it again."
    background.add_task(plans.finish, settings.db_path, project["id"], folder, plan_id,
                        lambda step, plan: _prepare_step(project, step, plan),
                        lambda: _rescan(project["id"], folder),
                        load_routing(ROUTING_FILE)["rest_minutes"],
                        lambda settled: _summarize_plan(project, folder, plan_id, settled),
                        lambda failed_run, still_running, announce:
                            _fix_plan_step(project, failed_run, still_running, announce))
    return None


def _summarize_plan(project, folder: Path, plan_id: int, plan: dict) -> int | None:
    """R5: in Summary style, one short run on the planner's (cheap) model sums
    up a settled plan from its steps' reports. Its run id, or None (Detailed
    style, no agent, or anything going wrong: the plan page then shows the
    steps as before). Never raises; runs on the plan's own thread."""
    run_id = None
    try:
        if reports.load(REPORTS_FILE).style != "summary":
            return None
        # The steps' output is in the brief: only an agent that can run with
        # no way to change anything may read it.
        no_read_only = {name for name, adapter in adapters.items() if adapter.read_only_args is None}
        route = _route_agent_step(project, "docs", no_read_only)
        if route.agent is None:
            return None
        config = planner.load_config()
        model = config.models.get(route.agent)
        if model not in model_choices(route.agent, CAPABILITIES_FILE):
            model = run_model(route.agent, CAPABILITIES_FILE)
        with closing(connect(settings.db_path)) as conn:
            steps = []
            for step in plan["steps"]:
                run = get_run(conn, step["run_id"]) if step.get("run_id") else None
                steps.append({"number": step["number"], "title": step["title"], "worker": step["worker"],
                              "status": step["status"], "note": step.get("note", ""),
                              "report": reports.step_report(run["stdout"]) if run is not None else ""})
            brief = reports.plan_summary_brief(plan.get("description", ""), plan["status"], steps)
            if adapters[route.agent].extra_rule:
                brief = "\n\n".join([brief, adapters[route.agent].extra_rule])
            adapter = copy.copy(adapters[route.agent])
            adapter.run_args = list(adapter.read_only_args)
            adapter.run_timeout_s = run_timeout_s(route.agent, CAPABILITIES_FILE)
            adapter.model = model
            task_id = create_task(conn, project["id"], f"Plan {plan_id}: summary", plans.summary(plan),
                                  "docs", AUTO, plan.get("last_run_id"))
            run_id = start_run(conn, task_id, route.agent, model)
        execute_run(settings.db_path, run_id, adapter, brief, folder,
                    f"sums up plan {plan_id}, read-only; {route.reason}", announce=False)
        return run_id
    except Exception as exc:    # a summary is a nicety: never let it stop the plan settling
        log.warning(f"plan {plan_id}'s summary failed: {exc}")
        if run_id is not None:      # recorded but never finished: don't leave the project busy
            try:
                with closing(connect(settings.db_path)) as conn:
                    if get_run(conn, run_id)["finished_at"] is None:
                        fail_run(conn, run_id, f"the plan summary failed ({exc})")
            except Exception:
                pass
        return None


def _prepare_step(project, step: dict, plan: dict):
    """What runs a plan step: (runner, text, asked, agent, model, note)."""
    folder = Path(project["path"])
    worker = step["worker"]
    if worker == planner.NO_WORKER and step.get("needs"):
        return _prepare_needs_step(project, step, plan)
    settings_quality = quality.load(QUALITY_FILE)
    position = settings_quality.pick(plan.get("quality"))
    if worker not in (planner.AGENT, planner.OLLAMA) and worker not in tools:
        # A tool step never falls through to an agent (that would spend tokens).
        raise plans.StepError(f"{worker} is not a hub tool any more (recipes.yaml changed?); press Recheck")
    if worker in tools:
        route = pick_tool(worker, tool_health, _drivers(project, worker))
        if route.agent is None:
            raise plans.StepError(route.reason)
        params = settings_quality.tool_params(worker, step_pictures(project, step["input"], plan), position)
        return _tool_for_run(worker), params, worker, worker, None, f"{route.reason}; quality: {position}"
    with closing(connect(settings.db_path)) as conn:
        assets = list_assets(conn, project["id"])
        if worker == "ollama":
            return _prepare_qwen_step(step, folder, assets, plan)
        given = _plan_agents(conn, plan)
        # A review never goes to the agent that wrote what it reviews; the
        # plan's final review, to none that worked on the plan (W2).
        authors = set()
        if step.get("final"):
            authors = set(given)
        elif step["task_type"] == "review":
            for other in plan["steps"]:
                if other["number"] in step["after"]:
                    authors.update(other.get("fixed_by", ()))     # M2: a fix wrote part of it
                if other["number"] in step["after"] and other.get("run_id"):
                    run = get_run(conn, other["run_id"])
                    if run is not None:
                        authors.add(run["agent"])
    picked = step.get("agent") or (step.get("reviewer") if step.get("final") else None)
    route = _chosen_agent(picked) if picked else None
    if route is not None and route.agent is not None:
        authors = set()                 # you picked it, knowing who worked on the plan
    else:
        route = _route_agent_step(project, step["task_type"], authors, given)
        if picked:
            route.skipped.insert(0, f"{picked} (picked on the plan page) is unavailable")
    if route.agent is None:
        if "usage limit" in route.reason:
            raise plans.StepError(f"{route.reason[:1].upper()}{route.reason[1:]}: Retry with one below.")
        if step.get("final") and authors and _agents_up():
            raise plans.StepError(f"{NO_REVIEWER} ({', '.join(sorted(authors))}). "
                                  "Pick who reviews it below.")
        extra = f" other than {', '.join(sorted(authors))}" if authors else ""
        raise plans.StepError(f"No agent{extra} is available. Check the CLIs, then press Recheck.")
    model = _quality_model(route.agent, position)
    text = _final_review_input(step, plan, given) if step.get("final") else step["input"]
    text += _change_request(step) + picks_for(step, plan)
    # The plan's last runs: what came just before; for a change (CK2), the try Dan checked and its own thread.
    follows = step.get("redo_of") or plan.get("last_run_id")
    with closing(connect(settings.db_path)) as conn:
        thread = thread_for(conn, follows, PLAN_THREAD_RUNS) if follows else []
    project_type = load_types(TYPES_DIR).get(project["type"], {})
    brief = build_brief(step["title"], text, folder, assets,
                        budget_for(route.agent, CAPABILITIES_FILE), thread,
                        _output_rules(route.agent),     # R5: in Summary style, each step sums itself up
                        project_type.get("checklist"),
                        tool_guides(tools, project_type.get("tools"), f"{step['title']}\n{text}"))
    adapter = copy.copy(adapters[route.agent])
    adapter.run_timeout_s = run_timeout_s(route.agent, CAPABILITIES_FILE)
    adapter.model = model
    if _agent_tools_on(folder):
        mcp_config.refresh(folder)
        adapter.run_args = [*adapter.run_args, *mcp_config.agent_args(route.agent, folder)]
    _grant_access(adapter, route.agent, project)
    notes = [route.reason, *route.skipped, f"quality: {position}"]
    if authors and step.get("final"):
        notes.append(f"not {', '.join(sorted(authors))}: they worked on this plan")
    elif authors:
        notes.append(f"not {', '.join(sorted(authors))}: it wrote what this reviews")
    elif picked == route.agent:
        notes.append(f"{'reviewer' if step.get('final') else route.agent} picked on the plan page")
    return adapter, brief.text, AUTO, route.agent, model, "; ".join(notes)


def _declined(plan: dict, step: dict) -> bool:
    """Dan chose to go on without the free option for what this step needs (G5)."""
    return bool(step.get("needs")) and step["needs"] in plan.get("declined", [])


def _fails_with_advice(plan: dict, step: dict) -> bool:
    """A `needs tool` step that will fail with paid-service advice (G5), not block."""
    return bool(step.get("no_free")) or _declined(plan, step)


def _prepare_needs_step(project, step: dict, plan: dict):
    """A step that needs a tool (G3b): if its catalog option is installed and
    ready, it becomes that tool's step; else, once per run of the plan, the
    installer runs first (the rules are checked again now), and the step is
    prepared again after it."""
    catalog, finder, workflow_found = _needs_finder(Path(project["path"]))
    found = toolfinder.resolve(step["needs"], catalog, finder, toolfinder.machine, workflow_found)
    drivers = _hub_tools(project)
    route = _installed_route(found, drivers)
    if route is not None:
        step["uses"], step["given_input"] = found.option.id, step["input"]
        step["worker"], step["input"] = route[0], _with_params(route[1], step["input"])
        step["verdict"], step["note"] = planner.OK, f"uses {found.option.id}, installed"
        return _prepare_step(project, step, plan)
    if step.get("install_tried"):
        raise plans.StepError(f"{step['install_tried']} was installed, but this step still has no worker: "
                              f"{found.note(step['needs'])}")
    declined = _declined(plan, step)
    if declined or found.kind in (toolfinder.NONE, toolfinder.NO_FIT):     # G5: no free way
        raise plans.StepError(toolfinder.paid_advice(step["needs"], found, declined))
    reasons = _auto_reasons(found, drivers, workflow_found)
    if not reasons and found.option.id != step.get("install"):
        reasons = [f"the catalog now offers {found.option.id}, not {step.get('install') or 'an install'}"]
    if reasons:
        why = ", ".join(reasons) if found.kind == toolfinder.FREE_FIT else found.note(step["needs"])
        raise plans.StepError(f"needs a tool for {step['needs']}, and it can't be installed by itself now: "
                              f"{why}. Install it from the plan page, or pick a worker")
    option = found.option
    step["phase"], step["install_tried"] = "install", option.id
    # action=auto: the installer checks the rules again under its lock (the day's limit may have filled)
    return (_tool_for_run("installer"), f"id={option.id}\naction=auto", "installer", "installer", None,
            f"installs {option.id} first (automatic install, {option.size_gb:g} GB, free)")


CHANGE_ANSWER_CHARS = 4000      # CK2: how much of Qwen's last answer goes into its redo


def picks_for(step: dict, plan: dict) -> str:
    """IP2: the pictures and videos Dan picked at the checks of the steps this one
    waits for, directly or through others, for its brief ("" if none)."""
    by_number = {s["number"]: s for s in plan["steps"]}
    before, todo = set(), list(step.get("after") or ())
    while todo:
        number = todo.pop()
        if number not in before and number in by_number:
            before.add(number)
            todo.extend(by_number[number].get("after") or ())
    picked = [by_number[n] for n in sorted(before) if by_number[n].get("picked")]
    if not picked:
        return ""
    lines = "\n".join(f"- step {s['number']} ({s['title']}): {s['picked']}" for s in picked)
    return ("\n\nDan checked what these steps made and picked one file each. "
            f"Use the one he picked, not the others:\n{lines}")


def _change_request(step: dict, with_answer: bool = False) -> str:
    """CK2: what Dan asked to change after checking the step's last try, for
    the brief ("" if nothing). An agent sees that try in its thread; Qwen has
    no thread, so `with_answer` adds the try's answer (cut to
    CHANGE_ANSWER_CHARS)."""
    if not step.get("change") or not step.get("redo_of"):
        return ""
    previous = ""
    if with_answer:
        with closing(connect(settings.db_path)) as conn:
            run = get_run(conn, step["redo_of"])
        answer = plans.unfence((run["stdout"] if run else "") or "")
        if answer:
            cut = "\n[... cut here; the rest is as you wrote it]" if len(answer) > CHANGE_ANSWER_CHARS else ""
            previous = f"\n\nYour last answer was:\n{answer[:CHANGE_ANSWER_CHARS]}{cut}"
    return (f"{previous}\n\nDan checked what this step made (run #{step['redo_of']}) and wants changes:\n"
            f"{step['change']}\nChange what was made to match. Keep everything he didn't ask to change.")


def _prepare_qwen_step(step: dict, folder: Path, assets, plan: dict):
    """A Qwen step: Ollama answers; with `file`, the answer is written there."""
    if not health.get("ollama") or "ollama" not in adapters:
        raise plans.StepError("Ollama is not running; start it, or give this step to an agent (uses tokens)")
    adapter = copy.copy(adapters["ollama"])
    adapter.run_timeout_s = run_timeout_s("ollama", CAPABILITIES_FILE)
    adapter.model = run_model("ollama", CAPABILITIES_FILE)
    text = step["input"] + _change_request(step, with_answer=True) + picks_for(step, plan)
    if step.get("file"):
        text += f"\n\nReply with only the full text for {step['file']}: no path line, no fence."
    brief = build_brief(step["title"], text, folder, assets, budget_for("ollama", CAPABILITIES_FILE),
                        (), adapter.output_rules or OUTPUT_RULES)
    runner = plans.AfterRun(adapter, plans.write_answer(step["file"])) if step.get("file") else adapter
    return runner, brief.text, "ollama", "ollama", adapter.model, "Qwen, no tokens"


def _plan_page_context(project, plan_id: int) -> dict:
    """The plan page: its steps, what each will cost, and what can be done."""
    plan, summarizing = plans.read_summarizing(Path(project["path"]), plan_id, project["id"])
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found")
    settings_quality = quality.load(QUALITY_FILE)
    position = settings_quality.pick(plan.get("quality"))
    costs = {}
    with closing(connect(settings.db_path)) as conn:
        given = _plan_agents(conn, plan)
        going = run_in_progress(conn, project["id"]) if plans.is_active(project["id"]) else None
    for step in plan["steps"]:
        if step["worker"] == planner.NO_WORKER:
            if step.get("needs") and _fails_with_advice(plan, step):
                costs[step["number"]] = "no free tool: fails with paid-service advice (no tokens)"
            elif step.get("install"):
                costs[step["number"]] = f"will install {step['install']} first (free), then no tokens"
            else:
                costs[step["number"]] = "no worker yet"
            continue
        if step["worker"] != "agent":
            costs[step["number"]] = "no tokens"
            continue
        if step.get("run_id"):
            costs[step["number"]] = "uses tokens: see its run"
            continue                    # already ran: counted in `given`
        # What the router would pick now, counting earlier steps' picks,
        # so the page shows how the plan spreads.
        picked = step.get("agent") or (step.get("reviewer") if step.get("final") else None)
        route = _chosen_agent(picked) if picked else None
        if route is None or route.agent is None:        # not picked, or the pick is down
            final = step.get("final")
            route = _route_agent_step(project, "review" if final else step["task_type"],
                                      set(given) if final else frozenset(), given)
            if final and route.agent is None and given and _agents_up():
                costs[step["number"]] = ("uses tokens: every available agent will have worked on "
                                         "this plan, so it will stop and ask you who reviews it")
                continue
        if route.agent:
            given[route.agent] = given.get(route.agent, 0) + 1
        model = _quality_model(route.agent, position) if route.agent else None
        chosen = ", picked" if picked and route.agent == picked else ""
        costs[step["number"]] = (f"uses tokens: {route.agent} ({model or 'its default model'}){chosen}"
                                 if route.agent else "uses tokens: no agent is available now")
    finals = [s for s in plan["steps"] if s.get("final") and s["status"] != plans.DROPPED]
    summary = None      # R5: the plan's summary run, in Summary style
    if plan.get("summary_run") and reports.load(REPORTS_FILE).style == "summary":
        with closing(connect(settings.db_path)) as conn:
            run = get_run(conn, plan["summary_run"])
        if run is not None and run["project_id"] == project["id"] and run["exit_code"] == 0:
            summary = reports.parse_summary(run["stdout"])
    reply_to, reply_next = (None, []) if summarizing else _plan_reply_target(project, plan, plan_id)
    return {
        "project": project,
        "plan_id": plan_id,
        "plan": plan,
        "summary": summary,
        # Settled, its summary still being written (and not left over from a restart).
        "summarizing": summarizing,
        "costs": costs,
        "installs": _install_offers(plan),
        "declined": plan.get("declined", []),
        "declinable": _declinable(plan) if plan["status"] == plans.DRAFT else {},
        "research": _research_offers(plan) if plan["status"] == plans.DRAFT else {},
        "proposals": _proposal_offers(project, plan) if plan["status"] == plans.DRAFT else {},
        "agents_up": _agents_up(),
        "no_reviewer": NO_REVIEWER,
        "review_warning": (finals and plan["status"] == plans.DRAFT and len(_agents_up()) < 2),
        "waiting": {s["number"]: plans.waiting_on(plan, s) for s in plan["steps"]
                    if s["status"] == plans.PENDING},
        "run_alone": {s["number"]: plans.can_run_alone(plan, s) for s in plan["steps"]},
        "workers": ["agent", "ollama", *(name for name, d in _hub_tools(project).items() if "hub" in d)],
        "task_types": TASK_TYPES,
        "quality_positions": quality.POSITIONS,
        "quality_position": position,
        "quality_default": settings_quality.default,
        "plan_error": None,
        # C2: the plan as a chat; the bar replies to this run (see `_plan_reply_target`).
        "goal": chat.request_only(plan.get("description", "")),
        "reply_to": reply_to,
        "reply_next": reply_next,
        "step_running": _step_running(plan),
        "going": going,         # RV7: the run Stop ends now: the step's, its fix's or the summary's
        "stopping": going is not None and stopping.asked(going),
        "you_stopped": plans.was_stopped(plan),
        "carry_on": plans.can_carry_on(plan) and not plans.is_active(project["id"]),     # CK3
    }


def _plan_reply_target(project, plan: dict, plan_id: int) -> tuple[dict | None, list]:
    """(the run a reply to a settled plan follows up, the runs that already
    did): its summary run if that worked, else the step that ran last (the
    highest run id: steps can run out of order), as long as the run is this
    project's and finished. (None, []) while the plan is a draft or running,
    or a stopped plan's step is still finishing. The summary run is never
    shown as a reply to the step it follows."""
    if plan["status"] not in (plans.DONE, plans.ATTENTION, plans.STOPPED) or _step_running(plan):
        return None, []
    ran = sorted((s["run_id"] for s in plan["steps"] if s.get("run_id")), reverse=True)
    planner_run = plan_id           # no step ran: reply to the run that planned it
    summary_title = f"Plan {plan_id}: summary"     # as `_summarize_plan` names its task
    with closing(connect(settings.db_path)) as conn:
        for run_id in ([plan["summary_run"]] if plan.get("summary_run") else []) + ran + [planner_run]:
            run = get_run(conn, run_id) if run_id else None
            if (run is not None and run["project_id"] == project["id"] and run["finished_at"] is not None
                    and not _is_tool(run) and run["agent"] != ideas.NOTE_AGENT
                    and (run_id != plan.get("summary_run") or run["exit_code"] == 0)):
                # A summary run (even one that failed before it was saved) is no reply.
                after = [r for r in followed_by(conn, run_id)
                         if r["id"] != plan.get("summary_run") and r["title"] != summary_title]
                return dict(run), after
    return None, []


def _step_running(plan: dict) -> bool:
    """A step still going: after Stop, the plan says stopped while it finishes.
    A step whose run has ended (or was failed at a restart) no longer counts."""
    going = [s["run_id"] for s in plan["steps"] if s["status"] == plans.RUNNING and s.get("run_id")]
    if not going:
        return any(s["status"] == plans.RUNNING and not s.get("run_id") for s in plan["steps"]) \
            and plan["status"] == plans.RUNNING
    with closing(connect(settings.db_path)) as conn:
        return any((run := get_run(conn, run_id)) is not None and run["finished_at"] is None for run_id in going)


# --- Tools & disk (G7, Dan 2026-12-03) -----------------------------------------

_scan_lock = threading.Lock()


def _inventory_file() -> Path:
    return settings.db_path.parent / "inventory.json"


def _project_folders() -> dict[str, dict]:
    """Normalized folder -> project row, for every project."""
    with closing(connect(settings.db_path)) as conn:
        return {installer_cli._key(Path(row["path"])): row for row in list_projects(conn)}


def _inventory_sources() -> inventory.Sources:
    finder = toolfinder.load_settings()
    comfyui = tools.get("comfyui")
    projects = [Path(key) for key in _project_folders()]
    recipes = {name: tool.executable for name, tool in tools.items() if getattr(tool, "is_recipe", False)}
    types = {name: list(t.get("tools") or []) for name, t in load_types(TYPES_DIR).items()}
    return inventory.Sources(
        log=toolfinder.install_log(finder),
        comfy_models=finder.comfyui_models, tools_root=finder.tools_root, recipes=recipes,
        catalog=toolfinder.load_catalog(), ollama_list=inventory.ollama_list,
        workflow_dirs=[*getattr(comfyui, "workflow_dirs", []), *(p / "workflows" for p in projects)],
        type_tools=types, ollama_default=run_model("ollama", CAPABILITIES_FILE) or "",
        tool_sources=_tool_sources())


def _tool_sources() -> dict[str, str]:
    """Each hub tool's Python source: some build their ComfyUI graph in code
    and name the model files there (model3d)."""
    sources = {}
    for name, tool in tools.items():
        if getattr(tool, "is_recipe", False):
            continue
        try:
            sources[name] = Path(inspect.getsourcefile(type(tool)) or "").read_text(encoding="utf-8")
        except (OSError, TypeError, UnicodeDecodeError):
            continue
    return sources


def refresh_inventory() -> bool:
    """Scan, judge and cache (read-only, no tokens). False if a scan is
    already running."""
    if not _scan_lock.acquire(blocking=False):
        return False
    try:
        src = _inventory_sources()
        now = datetime.now(timezone.utc)
        items = inventory.scan(src)
        uses = inventory.usage(settings.db_path, [Path(k) for k in _project_folders()], src.ollama_default)
        finder = toolfinder.load_settings()
        installed = {o.id for options in src.catalog.values() for o in options if toolfinder.installed(o, finder)}
        inventory.judge(items, uses, installed, src.catalog, now, inventory.load_settings(SETTINGS_FILE).keep_days)
        inventory.save(_inventory_file(), items, now)
        return True
    finally:
        _scan_lock.release()


def _scan_loop() -> None:
    """Scan at startup and whenever the cache gets stale while the hub runs."""
    while True:
        try:
            _scan_if_stale()
        except Exception as exc:     # a scan must never stop the hub; try again later
            log.warning(f"the Tools & disk scan failed: {exc}")
        time.sleep(600)


def _scan_if_stale() -> None:
    """Scan when the cache is older than scan_hours, or older than the
    install log (an install or Remove happened since)."""
    scanned_at, _ = inventory.load(_inventory_file())
    hours = inventory.load_settings(SETTINGS_FILE).scan_hours
    log = toolfinder.install_log(toolfinder.load_settings())
    scanned = inventory.when(scanned_at)
    try:
        changed = log is not None and scanned is not None and (
            datetime.fromtimestamp(log.stat().st_mtime, timezone.utc) > scanned)
    except OSError:
        changed = False
    if changed or inventory.stale(scanned_at, datetime.now(timezone.utc), hours):
        refresh_inventory()


def _disk_folders() -> list[tuple[str, Path]]:
    finder = toolfinder.load_settings()
    return [(label, folder) for label, folder in (("ComfyUI models", finder.comfyui_models),
                                                  ("Hub tools", finder.tools_root)) if folder]


def _disk_low() -> str:
    """A header line when free disk where tools go is under min_free_gb."""
    keep = toolfinder.load_settings().min_free_gb
    for label, folder in _disk_folders():
        free = installer_cli._free_gb(folder)
        if free is not None and free < keep:
            return f"Disk low: {free:.0f} GB free at {label}, under the {keep:g} GB kept free."
    return ""


def _current_token(option_id: str) -> str:
    """The token of the files Remove would delete now (from the install log,
    not the cached scan); the installer checks it again under its locks."""
    log = toolfinder.install_log(toolfinder.load_settings())
    try:
        return installer_cli.confirm_token(log, option_id) if log else ""
    except installer_cli.InstallError:
        return ""


def _removal_blocked() -> str:
    """Why nothing may be removed now ("" when it may)."""
    if plans.any_active():
        return "a plan is running"
    with closing(connect(settings.db_path)) as conn:
        row = conn.execute("SELECT agent FROM runs WHERE finished_at IS NULL "
                           "AND agent IN ('comfyui', 'model3d', 'installer') LIMIT 1").fetchone()
    return f"a {row['agent']} run is in progress" if row else ""


def _inventory_context() -> dict:
    scanned_at, items = inventory.load(_inventory_file())
    folders = _project_folders()
    blocked = _removal_blocked()
    rows = []
    catalog = {o.id: o for options in toolfinder.load_catalog().values() for o in options}
    for item in sorted(items, key=lambda i: -i.size_bytes):
        project = folders.get(installer_cli._key(Path(item.project))) if item.project else None
        option = catalog.get(item.catalog_id)
        rows.append({"item": item, "project": project, "blocked": blocked,
                     "reinstall": (f"free to reinstall: {option.size_gb:g} GB, from the catalog"
                                   if option is not None and option.free else "")})
    keep = toolfinder.load_settings().min_free_gb
    disks = [(label, folder, installer_cli._free_gb(folder)) for label, folder in _disk_folders()]
    return {"inventory_rows": rows, "scanned_at": scanned_at[:16].replace("T", " "),
            "freeable_gb": inventory.freeable_gb(items), "disks": disks, "min_free_gb": keep,
            "scanning": _scan_lock.locked()}


@app.post("/settings/tools/scan", response_class=HTMLResponse)
def scan_tools(request: Request) -> HTMLResponse:
    """Scan now (htmx), then show the table again."""
    if request.headers.get("HX-Request") != "true":
        raise HTTPException(status_code=403, detail="Scan from the Settings page")
    note = "" if refresh_inventory() else "A scan is already running; this shows the last one."
    return templates.TemplateResponse(request, "_inventory.html", _inventory_context() | {"inventory_note": note})


@app.post("/settings/tools/remove/{option_id}")
def remove_tool(request: Request, background: BackgroundTasks, option_id: str,
                files: str = Form("")) -> Response:
    """Remove a hub-installed catalog option: an installer run (action
    uninstall) in the project that installed it. It deletes only the files
    its install logged, and only while they are unchanged."""
    if request.headers.get("HX-Request") != "true":    # only the panel's button, not a cross-site form
        raise HTTPException(status_code=403, detail="Remove from the Settings page")
    context = _inventory_context()
    row = next((r for r in context["inventory_rows"] if r["item"].hub and r["item"].catalog_id == option_id), None)
    error = ""
    if row is None:
        error = f"{option_id} isn't a tool the hub installed. Scan again."
    elif row["blocked"]:
        error = f"Not now: {row['blocked']}. Try again when it has finished."
    elif not re.fullmatch(r"[0-9a-f]{64}", files) or files != _current_token(option_id):
        error = (f"{option_id}'s files changed since this page was shown. Scan now, check what Remove "
                 "will delete, and try again.")
    elif row["project"] is None:
        error = (f"The project that installed {option_id} isn't known; run "
                 f"python app/install.py --id {option_id} --uninstall from that project's folder.")
    else:
        form = {"title": f"Remove {option_id}",
                "description": f"id={option_id}\naction=uninstall\nexpect={files}",
                "type": "other", "agent": "installer", "model": "", "follows": "", "quality": ""}
        run_id, started = _start_task(background, row["project"], form)
        if run_id is not None:
            return Response(headers={"HX-Redirect": f"/runs/{run_id}"})
        error = started["error"]
    return templates.TemplateResponse(request, "_inventory.html", context | {"inventory_note": error})
