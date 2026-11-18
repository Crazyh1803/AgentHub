"""FastAPI routes."""

import copy
import dataclasses
import json
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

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
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import autoclose
from app.adapters import check_health, load_adapters, run_model, run_timeout_s
from app.assets import UploadError, asset_tree, list_assets, save_upload, scan_project
from app.db import TASK_TYPES, connect, init_db
from app.packer import budget_for, build_brief
from app.projects import (
    ProjectError,
    create_project,
    delete_project,
    get_project,
    list_projects,
    load_types,
)
from app.router import AUTO, load_routing, pick_agent
from app.runs import (
    any_run_in_progress,
    create_task,
    execute_run,
    fail_unfinished_runs,
    get_run,
    list_runs,
    project_is_busy,
    start_run,
)
from app.settings import ROOT, SETTINGS_FILE, ensure_folders, load_settings, save_theme

WEB_DIR = ROOT / "web"
THEMES_DIR = ROOT / "themes"
TYPES_DIR = ROOT / "types"
CAPABILITIES_FILE = ROOT / "config" / "capabilities.yaml"
ROUTING_FILE = ROOT / "config" / "routing.yaml"

settings = load_settings()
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
adapters = load_adapters()
health: dict[str, bool] = {}    # adapter name -> available; filled at startup
presence = autoclose.Presence()  # which hub pages are open in the browser


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_folders(settings)
    with closing(connect(settings.db_path)) as conn:
        init_db(conn)
        fail_unfinished_runs(conn)
    health.update(check_health(adapters))
    if settings.close_with_browser:
        autoclose.watch(presence, _run_in_progress)
    yield


app = FastAPI(title="Agent Hub", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
app.mount("/themes", StaticFiles(directory=THEMES_DIR), name="themes")


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    with closing(connect(settings.db_path)) as conn:
        context = _projects_context(conn)
    return _page(request, "index.html", context)


@app.post("/projects", response_class=HTMLResponse)
def new_project(
    request: Request,
    name: str = Form(""),
    type: str = Form(""),
    goal: str = Form(""),
) -> HTMLResponse:
    """Create a project, then return the projects section for htmx to swap in."""
    types = load_types(TYPES_DIR)
    form = {"name": name, "type": type, "goal": goal}
    error = None
    with closing(connect(settings.db_path)) as conn:
        try:
            if type not in types:
                raise ProjectError("Pick a project type.")
            folder = create_project(conn, settings.projects_root, types[type], name, goal)
            project_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            scan_project(conn, project_id, folder)
            form = {}
        except ProjectError as exc:
            error = str(exc)
        context = _projects_context(conn, form=form, error=error)
    return templates.TemplateResponse(request, "_projects.html", context)


@app.get("/projects/{project_id}", response_class=HTMLResponse)
def project_page(request: Request, project_id: int) -> HTMLResponse:
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        context = {
            "project": project,
            "assets": list_assets(conn, project_id),
            "runs": list_runs(conn, project_id),
            **_task_context({}),
        }
    return _page(request, "project.html", context)


@app.post("/projects/{project_id}/brief", response_class=HTMLResponse)
def preview_brief(
    request: Request,
    project_id: int,
    title: str = Form(""),
    description: str = Form(""),
    type: str = Form("code"),
    agent: str = Form(AUTO),
) -> HTMLResponse:
    """Route and pack a task without sending it; htmx swaps in the preview."""
    form = {"title": title, "description": description, "type": type, "agent": agent}
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        route, brief, error = _plan_task(conn, project, form)
    context = {"project": project, "route": route, "brief": brief, "error": error, **_task_context(form)}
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
) -> Response:
    """Create the task, start its run in the background, go to the run page."""
    form = {"title": title, "description": description, "type": type, "agent": agent}
    with closing(connect(settings.db_path)) as conn:
        project = _project_or_404(conn, project_id)
        route, brief, error = _plan_task(conn, project, form)
        if not error and project_is_busy(conn, project_id):
            error = "This project already has a run in progress. Wait for it to finish."
        if error:
            context = {"project": project, "route": route, "error": error, **_task_context(form)}
            return templates.TemplateResponse(request, "_task.html", context)
        task_id = create_task(conn, project_id, title, description, type, agent)
        run_id = start_run(conn, task_id, route.agent)
    note = "; ".join([route.reason, *route.skipped])
    # A copy, so the time limit set for this run never leaks into another.
    adapter = copy.copy(adapters[route.agent])
    adapter.run_timeout_s = run_timeout_s(route.agent, CAPABILITIES_FILE)
    adapter.model = run_model(route.agent, CAPABILITIES_FILE)
    if adapter.model:
        note += f"; model {adapter.model}"
    background.add_task(
        _run_and_rescan, run_id, project_id, adapter, brief.text, Path(project["path"]), note
    )
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


@app.get("/runs/{run_id}", response_class=HTMLResponse)
def run_page(request: Request, run_id: int) -> HTMLResponse:
    return _page(request, "run.html", _run_context(run_id))


@app.get("/runs/{run_id}/status", response_class=HTMLResponse)
def run_status(request: Request, run_id: int) -> HTMLResponse:
    """The run section alone; the page polls this while the run is going."""
    return templates.TemplateResponse(request, "_run.html", _run_context(run_id))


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
        if project_is_busy(conn, project_id):
            error = "This project has a run in progress. Wait for it to finish."
        else:
            try:
                delete_project(conn, project_id, settings.projects_root, bool(delete_folder))
            except ProjectError as exc:
                error = str(exc)
    if error:
        return templates.TemplateResponse(
            request, "_delete.html", {"project": project, "error": error}
        )
    return Response(headers={"HX-Redirect": "/"})


@app.post("/health/recheck", response_class=HTMLResponse)
def recheck_health(request: Request) -> HTMLResponse:
    """Run the adapter checks again, then return the header list for htmx."""
    health.update(check_health(adapters))
    return templates.TemplateResponse(request, "_health.html", {"health": health})


@app.post("/settings/theme")
def set_theme(theme: str = Form("")) -> Response:
    """Save the theme picked in the header; the page swaps its own stylesheet."""
    global settings
    if theme not in _themes():
        raise HTTPException(status_code=400, detail="Unknown theme")
    save_theme(theme, SETTINGS_FILE)
    settings = dataclasses.replace(settings, default_theme=theme)
    return Response(status_code=204)


@app.post("/window/open")
def window_opened() -> Response:
    """A hub page was opened in the browser (web/autoclose.js)."""
    presence.opened()
    return Response(status_code=204)


@app.post("/window/close")
def window_closed() -> Response:
    presence.closed()
    return Response(status_code=204)


def _themes() -> list[str]:
    return sorted(path.stem for path in THEMES_DIR.glob("*.css"))


def _run_in_progress() -> bool:
    with closing(connect(settings.db_path)) as conn:
        return any_run_in_progress(conn)


def _page(request: Request, template: str, context: dict) -> HTMLResponse:
    context["theme"] = settings.default_theme
    context["themes"] = _themes()
    context["close_with_browser"] = settings.close_with_browser
    context["health"] = health
    return templates.TemplateResponse(request, template, context)


def _project_or_404(conn, project_id: int):
    project = get_project(conn, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _projects_context(conn, form: dict | None = None, error: str | None = None) -> dict:
    return {
        "projects": list_projects(conn),
        "types": load_types(TYPES_DIR).values(),
        "form": form or {},
        "error": error,
    }


def _task_context(form: dict) -> dict:
    return {
        "form": form,
        "task_types": TASK_TYPES,
        "agents": [AUTO, *adapters],
    }


def _plan_task(conn, project, form: dict):
    """Pick the agent and pack the brief. Returns (route, brief, error)."""
    folder = Path(project["path"])
    if not form["title"].strip():
        return None, None, "Give the task a title."
    if form["type"] not in TASK_TYPES:
        return None, None, "Pick a task type."
    if not folder.is_dir():
        return None, None, f"The project folder is missing: {folder}"
    project_type = load_types(TYPES_DIR).get(project["type"], {})
    route = pick_agent(form["agent"], form["type"], project_type, load_routing(ROUTING_FILE), health)
    if route.agent is None:
        return route, None, "No agent is available. Check the CLIs, then press Recheck."
    brief = build_brief(
        form["title"],
        form["description"],
        folder,
        list_assets(conn, project["id"]),
        budget_for(route.agent, CAPABILITIES_FILE),
    )
    return route, brief, None


def _run_and_rescan(run_id: int, project_id: int, adapter, brief: str, folder: Path, note: str) -> None:
    """The background job: do the run, then bring the asset index up to date."""
    execute_run(settings.db_path, run_id, adapter, brief, folder, note)
    with closing(connect(settings.db_path)) as conn:
        if folder.is_dir():
            scan_project(conn, project_id, folder)


def _run_context(run_id: int) -> dict:
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        brief_file = Path(run["project_path"]) / "runs" / f"{run_id}-brief.md"
        brief = brief_file.read_text(encoding="utf-8")
    except OSError:
        brief = ""
    return {
        "run": run,
        "brief": brief,
        "files_changed": json.loads(run["files_changed"] or "[]"),
    }
