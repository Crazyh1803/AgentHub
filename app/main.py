"""FastAPI routes."""

import json
from contextlib import asynccontextmanager, closing
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.adapters import check_health, load_adapters
from app.assets import list_assets, scan_project
from app.db import TASK_TYPES, connect, init_db
from app.packer import budget_for, build_brief
from app.projects import (
    ProjectError,
    create_project,
    get_project,
    list_projects,
    load_types,
)
from app.router import AUTO, load_routing, pick_agent
from app.runs import (
    create_task,
    execute_run,
    fail_unfinished_runs,
    get_run,
    list_runs,
    project_is_busy,
    start_run,
)
from app.settings import ROOT, ensure_folders, load_settings

WEB_DIR = ROOT / "web"
THEMES_DIR = ROOT / "themes"
TYPES_DIR = ROOT / "types"
CAPABILITIES_FILE = ROOT / "config" / "capabilities.yaml"
ROUTING_FILE = ROOT / "config" / "routing.yaml"

settings = load_settings()
templates = Jinja2Templates(directory=WEB_DIR / "templates")
adapters = load_adapters()
health: dict[str, bool] = {}    # adapter name -> available; filled at startup


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_folders(settings)
    with closing(connect(settings.db_path)) as conn:
        init_db(conn)
        fail_unfinished_runs(conn)
    health.update(check_health(adapters))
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
    background.add_task(
        _run_and_rescan, run_id, project_id, adapters[route.agent], brief.text, Path(project["path"]), note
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


@app.post("/health/recheck", response_class=HTMLResponse)
def recheck_health(request: Request) -> HTMLResponse:
    """Run the adapter checks again, then return the header list for htmx."""
    health.update(check_health(adapters))
    return templates.TemplateResponse(request, "_health.html", {"health": health})


def _page(request: Request, template: str, context: dict) -> HTMLResponse:
    context["theme"] = settings.default_theme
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
