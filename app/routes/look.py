"""The locked look (AC2): lock a picture as the project's approved look, see
the looks, stop using one."""
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from app import core, look
from app.db import connect

router = APIRouter()
CHANGED = {"HX-Trigger": "look-changed"}        # the Assets tab's list reads itself again


def _project(project_id: int):
    with closing(connect(core.settings.db_path)) as conn:
        return core.project_or_404(conn, project_id)


def _panel(request: Request, project, error: str | None = None, headers: dict | None = None) -> HTMLResponse:
    context = {"project": project, "looks": look.looks(Path(project["path"])), "error": error}
    return core.templates.TemplateResponse(request, "_look.html", context, headers=headers)


@router.get("/projects/{project_id}/look", response_class=HTMLResponse)
def look_panel(request: Request, project_id: int) -> HTMLResponse:
    return _panel(request, _project(project_id))


@router.post("/projects/{project_id}/look", response_class=HTMLResponse)
def lock_look(request: Request, project_id: int, path: str = Form(""), name: str = Form("")) -> HTMLResponse:
    """Lock `path` as the look `name`; answers in place of the button's form."""
    project = _project(project_id)
    context = {"project": project, "path": path, "name": name}
    try:
        context["locked"], context["replaced"] = look.lock(Path(project["path"]), path, name)
    except look.LookError as exc:
        return core.templates.TemplateResponse(request, "_lock_look.html", context | {"error": str(exc)})
    return core.templates.TemplateResponse(request, "_lock_look.html", context, headers=CHANGED)


@router.post("/projects/{project_id}/look/remove", response_class=HTMLResponse)
def remove_look(request: Request, project_id: int, name: str = Form("")) -> HTMLResponse:
    project = _project(project_id)
    try:
        look.unlock(Path(project["path"]), name)
    except look.LookError as exc:
        return _panel(request, project, str(exc))
    return _panel(request, project)
