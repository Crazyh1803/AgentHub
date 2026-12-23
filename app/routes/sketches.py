"""The Sketchbook and Ideas standing projects: drawing, editing and sending
sketches, and promoting an idea to a project of its own (Dan 2026-12-02)."""

from contextlib import closing
from html import escape
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from app import core, engine, ideas, sketchbook, tool_rewrite
from app.assets import scan_project
from app.db import connect
from app.projects import addable_types, create_project, get_project_by_uid, load_types, ProjectError
from app.runs import whole_runs
from app.tools import help_text
from app.tools.base import ParamError

router = APIRouter()


@router.get("/projects/{project_id}/ideas/{root}/promote", response_class=HTMLResponse)
def promote_form(request: Request, project_id: int, root: int) -> HTMLResponse:
    """Make this a project: the form, prefilled from the idea."""
    with closing(connect(core.settings.db_path)) as conn:
        project, thread = _idea_or_404(conn, project_id, root)
    form = ideas.defaults(thread, load_types(core.TYPES_DIR), core.settings.projects_root)
    return _promote_response(request, project, thread, form)


@router.post("/projects/{project_id}/ideas/{root}/promote", response_class=HTMLResponse)
def promote_idea(request: Request, project_id: int, root: int, name: str = Form(""),
                 type: str = Form(""), goal: str = Form("")) -> Response:
    """Create the project with the thread in notes/idea.md, mark the idea,
    and open the new project with Make a plan prefilled."""
    types = load_types(core.TYPES_DIR)
    form = {"name": name, "type": type, "goal": goal}
    with closing(connect(core.settings.db_path)) as conn:
        project, thread = _idea_or_404(conn, project_id, root)
        try:
            if type not in {t["name"] for t in addable_types(types)}:
                raise ProjectError("Pick a project type.")
            folder = create_project(conn, core.settings.projects_root, types[type], name, goal,
                                    files={"notes/idea.md": ideas.transcript(thread)})
            new_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            new_uid = conn.execute("SELECT uid FROM projects WHERE id = ?", (new_id,)).fetchone()[0]
            scan_project(conn, new_id, folder)
        except ProjectError as exc:
            return _promote_response(request, project, thread, form, str(exc))
    ideas.mark_promoted(Path(project["path"]), root, name.strip())
    return Response(headers={"HX-Redirect": f"/projects/{new_uid}?from_idea=1"})


def _idea_or_404(conn, project_id: int, root: int):
    project = core.project_or_404(conn, project_id)
    thread = ideas.find(whole_runs(conn, project_id), root)
    if project["type"] != core.IDEAS_TYPE or thread is None:
        raise HTTPException(status_code=404, detail="Idea not found")
    return project, thread


def _promote_response(request, project, thread, form: dict, error: str | None = None) -> HTMLResponse:
    context = {"project": project, "thread": thread, "promote": form, "error": error,
               "types": addable_types(load_types(core.TYPES_DIR))}
    return core.templates.TemplateResponse(request, "_promote.html", context)


@router.post("/projects/{project_id}/sketches", response_class=HTMLResponse)
def draw_sketch(request: Request, background: BackgroundTasks, project_id: int,
                prompt: str = Form(""), count: int = Form(1), based_on: str = Form("")) -> Response:
    """Draw: a ComfyUI run into sketches/, then the run page."""
    form = {"prompt": prompt, "count": count, "based_on": based_on}
    project = _sketchbook_or_404(project_id)
    return _draw(request, background, project, form, prompt, count)


@router.post("/projects/{project_id}/sketches/again", response_class=HTMLResponse)
def sketch_again(request: Request, background: BackgroundTasks, project_id: int,
                 image: str = Form("")) -> Response:
    """Again: the same prompt and workflow, a new seed. (No quality choice:
    config/quality.yaml has nothing for ComfyUI yet, so it would change nothing.)"""
    project = _sketchbook_or_404(project_id)
    sketch = _sketch_or_404(project, image)
    form = {"prompt": sketch["prompt"], "count": 1, "based_on": image}
    return _draw(request, background, project, form, sketch["prompt"], 1, sketch["workflow"])


@router.get("/projects/{project_id}/sketches/edit", response_class=HTMLResponse)
def edit_sketch(request: Request, project_id: int, image: str = "") -> HTMLResponse:
    """The sketch form, starting from one image's prompt."""
    project = _sketchbook_or_404(project_id)
    sketch = _sketch_or_404(project, image)
    form = {"prompt": sketch["prompt"], "count": 1, "based_on": image,
            "based_prompt": sketch["prompt"]}
    return _sketch_form(request, project, form)


@router.post("/projects/{project_id}/sketches/rewrite", response_class=HTMLResponse)
def rewrite_sketch(request: Request, project_id: int, prompt: str = Form(""), count: int = Form(1),
                   based_on: str = Form("")) -> HTMLResponse:
    """Rewrite with Qwen: plain words (a change to the image it's based on,
    or a rough idea) to an image prompt. Nothing is drawn."""
    project = _sketchbook_or_404(project_id)
    based = sketchbook.find(Path(project["path"]), based_on) if based_on else None
    form = {"prompt": prompt, "count": count, "based_on": based_on if based else "",
            "based_prompt": based["prompt"] if based else ""}
    error = None
    if not engine._qwen_up():
        error = "Ollama is not running, so Qwen can't rewrite this. Write the prompt yourself."
    elif not prompt.strip():
        error = "Write what you want first."
    else:
        previous = f"prompt={sketchbook.one_line(based['prompt'])}" if based else ""
        tool_help = help_text(core.tools["comfyui"])
        brief = tool_rewrite.rewrite_brief("comfyui", tool_help, previous, prompt)
        result = engine._ask_qwen(brief, Path(project["path"]))
        new_prompt = sketchbook.prompt_of(result.stdout)
        if result.exit_code != 0:
            error = f"Qwen failed (exit code {result.exit_code}): {result.stderr.strip()[:300]}"
        elif not new_prompt:
            error = "Qwen's answer had no prompt= line. Try again, or write the prompt yourself."
        else:
            form["prompt"] = new_prompt
            form["rewritten"] = True
    return _sketch_form(request, project, form, error)


@router.post("/projects/{project_id}/sketches/delete", response_class=HTMLResponse)
def delete_sketch(project_id: int, image: str = Form("")) -> Response:
    """Delete a sketch for good (the page asks first): its image and, once
    empty, its sidecar; then the asset index and the page catch up."""
    project = _sketchbook_or_404(project_id)
    sketch = _sketch_or_404(project, image)         # only a sketch in sketches/, never another file
    sketchbook.delete(Path(project["path"]), sketch)
    with closing(connect(core.settings.db_path)) as conn:
        scan_project(conn, project_id, Path(project["path"]))
    return Response(headers={"HX-Refresh": "true"})


@router.post("/projects/{project_id}/sketches/send", response_class=HTMLResponse)
def send_sketch(project_id: int, image: str = Form(""), target: str = Form("")) -> HTMLResponse:
    """Send to project: copy the image and its sidecar into the other
    project's assets/generated/sketchbook/ (never assets/final/)."""
    project = _sketchbook_or_404(project_id)
    sketch = _sketch_or_404(project, image)
    with closing(connect(core.settings.db_path)) as conn:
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
    run_id, plan = engine._start_task(background, project, task)
    if run_id is None:
        return _sketch_form(request, project, form, plan["error"])
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _sketch_form(request, project, form: dict, error: str | None = None) -> HTMLResponse:
    context = {"project": project, "sketch_form": form, "sketch_error": error,
               "comfy_up": core.tool_health.get("comfyui", False), "qwen_up": engine._qwen_up()}
    return core.templates.TemplateResponse(request, "_sketch_form.html", context)


def _sketchbook_or_404(project_id: int):
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    if project["type"] != core.SKETCHBOOK_TYPE:
        raise HTTPException(status_code=404, detail="Not the Sketchbook")
    return project


def _sketch_or_404(project, image: str) -> dict:
    sketch = sketchbook.find(Path(project["path"]), image)
    if sketch is None:
        raise HTTPException(status_code=404, detail="No such sketch")
    return sketch
