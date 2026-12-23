"""Hub Maintenance's update panel: bring in, test and merge the hub's own
branch (M3-M5)."""

from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from app import core, engine, hub_merge, hub_project, hub_tests, instance
from app.db import connect
from app.projects import ProjectError

router = APIRouter()


@router.get("/projects/{project_id}/hub-merge", response_class=HTMLResponse)
def hub_merge_panel(request: Request, project_id: int) -> HTMLResponse:
    return _hub_merge_action(request, project_id, None)


@router.post("/projects/{project_id}/hub-merge", response_class=HTMLResponse)
def hub_merge_now(request: Request, project_id: int, commit: str = Form(""), target: str = Form(""),
                  tip: str = Form("")) -> HTMLResponse:
    """M4b: merge the confirmed hub/maintenance commit into the confirmed
    running branch, still at the confirmed tip."""
    return _hub_merge_action(request, project_id, "merge", (commit, target, tip))


@router.post("/projects/{project_id}/hub-merge/bring-in", response_class=HTMLResponse)
def hub_merge_bring_in(request: Request, project_id: int, target: str = Form(""),
                       tip: str = Form("")) -> HTMLResponse:
    """M4b: the running hub's branch, at the tip the page showed, into
    hub/maintenance, so it can be tested and merged."""
    return _hub_merge_action(request, project_id, "bring_in", ("", target, tip))


@router.post("/projects/{project_id}/hub-merge/test", response_class=HTMLResponse)
def hub_merge_test(request: Request, background: BackgroundTasks, project_id: int,
                   commit: str = Form("")) -> HTMLResponse:
    """Test the changes, from the update panel: the same suite as the run
    page's button, noted on Hub Maintenance's latest finished run, and only
    on the commit the panel showed (`commit`)."""
    if not core.htmx(request):
        raise HTTPException(status_code=403, detail="Use the panel's buttons.")
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        latest = conn.execute("SELECT runs.id FROM runs JOIN tasks ON tasks.id = runs.task_id "
                              "WHERE tasks.project_id = ? AND runs.finished_at IS NOT NULL "
                              "ORDER BY runs.id DESC LIMIT 1", (project["id"],)).fetchone()
    problem = "Hub Maintenance has no finished run yet." if latest is None else None
    if latest is not None:
        with core.admission:
            answer = engine._reserve_hub_tests(background, latest[0], project["uid"], expected=commit)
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
    if action is not None and not core.htmx(request):
        raise HTTPException(status_code=403, detail="Use the panel's buttons.")
    context = {"error": problem, "notice": None, "merge": None, "running": None, "merged": False}
    with core.admission, closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        if project["type"] != hub_project.TYPE:
            raise HTTPException(status_code=404, detail="Only Hub Maintenance merges into the hub.")
        context["project"] = project
        why = core.hub_why_not(project)
        busy = core.busy(conn, project_id)
        if action is not None and why:
            context["error"] = why
        elif action == "merge":
            if busy or core.hub_working() or any(core.claimed):
                context["error"] = ("Something is running (a run, plan, pipeline, the hub's tests or a git "
                                    "action): merging changes the hub's own files, so wait for it to finish.")
            else:
                try:
                    context["notice"] = hub_merge.merge(hub_project.HUB_ROOT, engine._hub_test_results(), *confirmed)
                    context["merged"] = hub_merge.full_head(hub_project.HUB_ROOT)   # restart only onto this
                except ProjectError as exc:
                    context["error"] = str(exc)
        elif action == "bring_in":
            if busy:
                context["error"] = "A run, plan, pipeline or git action is in progress here. Wait for it to finish."
            else:
                core.claimed.add(project_id)
    if action == "bring_in" and project_id in core.claimed and context["error"] is None:
        try:
            context["notice"] = hub_merge.bring_in(Path(project["path"]), hub_project.HUB_ROOT, *confirmed[1:])
        except ProjectError as exc:
            context["error"] = str(exc)
        finally:
            with core.admission:
                core.claimed.discard(project_id)
    try:
        if why is None:
            context["merge"] = hub_merge.state(hub_project.HUB_ROOT, engine._hub_test_results())
            context["merge"]["failures"] = hub_tests.failures(context["merge"]["tests"])
            context["running"] = _running_code()
        else:
            context["error"] = context["error"] or why
    except ProjectError as exc:
        context["error"] = context["error"] or str(exc)
    context["testing"] = hub_tests.running()
    return core.templates.TemplateResponse(request, "_hub_merge.html", context)


def _running_code() -> dict:
    """M4c: the code this hub started with, and whether its branch has moved
    on since (Restart hub is offered then)."""
    started = instance.code_version()                   # "branch (abc1234)", read at startup
    try:
        now = hub_merge.short_head(hub_project.HUB_ROOT)
    except ProjectError:
        now = ""
    return {"started": started, "now": now, "stale": bool(now) and f"({now})" not in started}
