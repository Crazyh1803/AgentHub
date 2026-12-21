"""The project pages: the home page and the workbench board, the sidebar, a
project's page and its folder (health, open, assets, rescan, upload), making,
importing, adopting and removing projects, and its notes and cadence (v0.1,
W1-W5, GH4)."""

from contextlib import closing
from html import escape
from pathlib import Path

import yaml
from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse

from app import core, engine, github, gitops, hub_project, hub_report, ideas, inbox, launch, limits, opener, plans, scanner, sketchbook, state, watch, workbench
from app.adapters import model_choices
from app.assets import asset_folder, asset_tree, count_assets, list_assets, save_upload, scan_project, UploadError
from app.db import connect
from app.projects import addable_types, create_project, delete_project, get_project, get_project_by_uid, import_project, is_standing, list_projects, load_types, ProjectError, set_pinned
from app.router import AUTO
from app.routes import make, planning
from app.runs import count_runs, get_run, judge, recent_runs, whole_runs

social = core.optional("app.routes.social")       # RV18: deletable

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    """Home (RV22): what needs Dan and what is running, then the workbench
    board, then the forms to add a project and the latest runs."""
    with closing(connect(core.settings.db_path)) as conn:
        context = (_projects_context(conn) | {"recent": recent_runs(conn)}
                   | _workbench_context(conn) | _inbox_context(conn))
    return core.page(request, "index.html", context)


def _inbox_context(conn) -> dict:
    standing = {name for name, kind in load_types(core.TYPES_DIR).items() if is_standing(kind)}
    items = inbox.needs_you(conn, set(core.tools), standing)
    return {"needs_you": items[:inbox.SHOWN], "needs_more": max(0, len(items) - inbox.SHOWN),
            "running": inbox.running(conn)}


def _inbox(request: Request, error: str = "") -> HTMLResponse:
    with closing(connect(core.settings.db_path)) as conn:
        context = _inbox_context(conn) | {"inbox_error": error}
    return core.templates.TemplateResponse(request, "_inbox.html", context)


@router.get("/home/inbox", response_class=HTMLResponse)
def home_inbox(request: Request) -> HTMLResponse:
    """Needs you and Running now, as they are: Home reloads it every 20 seconds."""
    return _inbox(request)


@router.post("/home/accept/{run_id}", response_class=HTMLResponse)
def home_accept(request: Request, run_id: int, project: str = Form("")) -> HTMLResponse:
    """Accept a result from Home, as its run page's Accept does (RV8)."""
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
        if run is None or run["project_uid"] != project or not engine._can_judge(run):
            return _inbox(request, "That result changed since Home was opened: open it to decide.")
        if run["accepted"] is None:
            judge(conn, run_id, True, "", None)
    return _inbox(request)


@router.post("/home/stop/{run_id}", response_class=HTMLResponse)
def home_stop(request: Request, run_id: int, project: str = Form("")) -> HTMLResponse:
    """Stop a run from Home, as its run page's Stop does (RV7)."""
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)

    def going() -> bool:
        with closing(connect(core.settings.db_path)) as conn:
            now = get_run(conn, run_id)
        return now is not None and now["finished_at"] is None

    if run is None or run["project_uid"] != project:
        return _inbox(request, "That run changed since Home was opened.")
    plans.stop_run(run["project_id"], run_id, going)
    return _inbox(request)


PARKING_IDEAS = 8       # W2: the newest open ideas, under Ideas in the project bar


def _workbench_context(conn, swap: dict | None = None, error: str | None = None,
                       squirrel_error: str | None = None) -> dict:
    """The board's columns, Workbench and Live; `swap` is a project waiting
    to come onto a full Workbench, shown with the Workbench projects it could
    swap with. Parked and On ice are in the project bar (B1)."""
    cap = workbench.load_cap()
    columns = [c for c in workbench.board(conn, load_types(core.TYPES_DIR))
               if c["key"] in workbench.ON_BOARD]
    return {"columns": columns, "cap": cap, "buckets": workbench.BUCKETS,
            "on_workbench": len(columns[0]["items"]), "swap": swap, "board_error": error,
            "squirrel_error": squirrel_error, "cadences": workbench.load_cadences()}


def _bar_ideas(conn) -> dict:
    """The Ideas project's newest open ideas, for its card in the project bar."""
    ideas_project = core.ideas_project(conn)
    open_ideas = []
    if ideas_project is not None:
        heads = conn.execute(
            "SELECT runs.id, tasks.title, tasks.follows_run_id FROM runs "
            "JOIN tasks ON tasks.id = runs.task_id WHERE tasks.project_id = ?",
            (ideas_project["id"],)).fetchall()
        open_ideas = ideas.open_ideas(ideas.threads(heads), ideas.promoted(Path(ideas_project["path"])))
    return {"ideas_project": ideas_project, "parking_ideas": open_ideas[:PARKING_IDEAS],
            "ideas_count": len(open_ideas)}


@router.post("/squirrel", response_class=HTMLResponse)
def squirrel(request: Request, text: str = Form("")) -> HTMLResponse:
    """The Squirrel bar (W2): save a quick idea into the Ideas project with
    no agent call, then return the board; the project bar shows it under Ideas."""
    with closing(connect(core.settings.db_path)) as conn:
        ideas_project = core.ideas_project(conn)
        error = None
        if ideas_project is None:
            error = "There is no Ideas project; restart the hub to create it."
        else:
            try:
                ideas.capture(conn, ideas_project["id"], text)
            except ValueError as exc:
                error = str(exc)
        context = _workbench_context(conn, squirrel_error=error)
    response = core.templates.TemplateResponse(request, "_workbench.html", context)
    if not error:
        # The Squirrel bar clears its draft; the project bar shows the new idea.
        response.headers["HX-Trigger"] = "squirrel-saved, parking-changed"
    return response


def _workbench_fragment(request: Request, swap: dict | None = None,
                        error: str | None = None, moved: bool = False) -> HTMLResponse:
    """The board alone, for htmx swaps. After a move the project bar reloads
    too, since a project may have gone to the Parking lot or On ice."""
    with closing(connect(core.settings.db_path)) as conn:
        context = _workbench_context(conn, swap, error)
    response = core.templates.TemplateResponse(request, "_workbench.html", context)
    if moved:
        response.headers["HX-Trigger"] = "parking-changed"
    return response


@router.get("/workbench", response_class=HTMLResponse)
def workbench_board(request: Request) -> HTMLResponse:
    """The board alone; it reloads itself when a project is added."""
    return _workbench_fragment(request)


@router.post("/projects/{project_id}/bucket", response_class=HTMLResponse)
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
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        if swap_with.strip():           # a uid, like every project link
            other = get_project_by_uid(conn, swap_with.strip())
            if other is None:
                if from_bar:        # the card shows why its swap question went stale
                    return HTMLResponse('<span class="error" role="alert">That project is no longer '
                                        'in the hub. Open the card again to see the Workbench now.</span>')
                raise HTTPException(status_code=404, detail="That project is no longer in the hub")
            swap_id, swap_uid = other["id"], other["uid"]
        if is_standing(load_types(core.TYPES_DIR).get(project["type"])):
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
                return core.templates.TemplateResponse(request, "_bar_swap.html", {"swap": swap})
            return _workbench_fragment(request, swap=swap)
        except ValueError as error:
            if from_bar:
                return HTMLResponse(f'<span class="error" role="alert">{escape(str(error))}</span>')
            return _workbench_fragment(request, error=str(error))
    if from_bar:
        return HTMLResponse("", headers={"HX-Trigger": "projects-changed"})
    return _workbench_fragment(request, moved=True)


@router.get("/projects/{project_id}/bar", response_class=HTMLResponse)
def bar_card(request: Request, project_id: int) -> HTMLResponse:
    """A project opened in the project bar (B1): the Open project link, then
    its notes, folder line and move buttons. The Ideas project opens into
    its newest open ideas instead; the Sketchbook into its link alone."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        context = {"project": project, "item": dict(project), "standing": False,
                   "buckets": workbench.BUCKETS, "cap": workbench.load_cap(),
                   "on_workbench": len(workbench.on_workbench(conn))}
        if is_standing(load_types(core.TYPES_DIR).get(project["type"])):
            context["standing"] = True
            if project["type"] == core.IDEAS_TYPE:
                context |= _bar_ideas(conn)
    return core.templates.TemplateResponse(request, "_bar_card.html", context)


@router.get("/projects/{project_id}/health", response_class=HTMLResponse)
def folder_health(request: Request, project_id: int, fresh: str = "") -> HTMLResponse:
    """A card's folder line (W4): last change, kinds of work, git state,
    and the open-in buttons. Each card loads its own after the board."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    if fresh:
        scanner.forget(Path(project["path"]))
    found = scanner.health(Path(project["path"]))
    context = {"project": project, "found": found, "changed": scanner.ago(found["changed_at"]),
               "open_targets": opener.TARGETS, "can_open": opener.available()}
    return core.templates.TemplateResponse(request, "_folder_health.html", context)


@router.post("/projects/{project_id}/open", response_class=HTMLResponse)
def open_project_folder(project_id: int, target: str = Form(...)) -> HTMLResponse:
    """Open the project's own folder in Files, VS Code or a terminal (W4)."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    if target not in opener.TARGETS:
        raise HTTPException(status_code=400, detail="Unknown target")
    try:
        opener.open_folder(Path(project["path"]), target)
    except opener.OpenError as error:
        return HTMLResponse(f'<span class="error" role="alert">{escape(str(error))}</span>')
    return HTMLResponse(f'<span class="saved" role="status">Opened in {opener.TARGETS[target]}</span>')


@router.post("/projects/{project_id}/adopt")
def adopt_project(request: Request, project_id: int, type: str = Form("")) -> Response:
    """Make it a hub project (W5): import the watched folder, keep its card."""
    types = load_types(core.TYPES_DIR)
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        chosen = types.get(type)
        with core.admission:        # one adoption (or removal) of a project at a time
            core.still_there(conn, project)     # the same project (uid), not one that took its id
            claimed = project_id not in core.claimed
            if claimed:
                core.claimed.add(project_id)
        try:
            if not claimed:
                raise ProjectError("Something else is changing this project. Try again in a moment.")
            if chosen is None or is_standing(chosen):
                raise ProjectError("Pick a project type.")
            watch.adopt(conn, project_id, chosen)
            scan_project(conn, project_id, Path(project["path"]))
        except ProjectError as exc:
            context = {"project": project, "adopt_types": addable_types(types), "adopt_error": str(exc)}
            return core.templates.TemplateResponse(request, "_watch_only.html", context)
        finally:
            if claimed:
                with core.admission:
                    core.claimed.discard(project_id)
    return Response(headers={"HX-Redirect": f"/projects/{project['uid']}"})


@router.post("/projects/{project_id}/cadence", response_class=HTMLResponse)
def set_project_cadence(request: Request, project_id: int, days: str = Form("")) -> HTMLResponse:
    """A Live card's check-in interval (W3): days, or empty for none. Returns the board."""
    try:
        value = int(days) if days.strip() else None
    except ValueError:
        raise HTTPException(status_code=400, detail="days must be a number of days")
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        try:
            workbench.set_cadence(conn, project_id, value, workbench.load_cadences(), uid=project["uid"])
        except ValueError as error:
            return _workbench_fragment(request, error=str(error))
        except LookupError:
            raise HTTPException(status_code=404, detail="Project not found")
    return _workbench_fragment(request)


@router.post("/projects/{project_id}/checked", response_class=HTMLResponse)
def mark_project_checked(request: Request, project_id: int) -> HTMLResponse:
    """Checked today (W3): the project's check-in interval starts again."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        try:
            workbench.mark_checked(conn, project_id, uid=project["uid"])
        except LookupError:
            raise HTTPException(status_code=404, detail="Project not found")
    return _workbench_fragment(request)


@router.post("/projects/{project_id}/note", response_class=HTMLResponse)
def save_project_note(
    request: Request, project_id: int, field: str = Form(...), text: str = Form(""),
    preview: str = Form("0"),
) -> HTMLResponse:
    """Save a card's next action or breadcrumb as Dan types (on blur or
    Ctrl+Enter). Returns the small "Saved" flash, and for the next action
    a collapsed card's "Next:" line too (out of band; `preview=1`)."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        try:
            saved = workbench.save_note(conn, project_id, field, text, uid=project["uid"])
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error))
        except LookupError:
            raise HTTPException(status_code=404, detail="Project not found")
    flash = '<span class="saved" role="status">Saved</span>'
    if field != "next_action" or preview != "1":
        return HTMLResponse(flash)
    line = core.templates.get_template("_next_line.html").render(
        item={"id": project_id, "next_action": saved}, oob=True)
    return HTMLResponse(flash + line)


@router.post("/projects", response_class=HTMLResponse)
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
    types = load_types(core.TYPES_DIR)
    form = {"name": name, "type": type, "goal": goal, "github": bool(make_github),
            "public": bool(public)}
    error = created = None
    with closing(connect(core.settings.db_path)) as conn:
        try:
            if type not in types or is_standing(types[type]):     # the hub keeps those (M3)
                raise ProjectError("Pick a project type.")
            folder = create_project(conn, core.settings.projects_root, types[type], name, goal)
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


@router.post("/projects/import", response_class=HTMLResponse)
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
    types = load_types(core.TYPES_DIR)
    import_form = {"folder": folder, "type": type, "name": name, "goal": goal,
                   "github": bool(make_github), "public": bool(public)}
    import_error = created = None
    with closing(connect(core.settings.db_path)) as conn:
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
    if make_github and not core.htmx(request):
        raise HTTPException(status_code=403, detail="Use the hub's own form to create a GitHub repo.")


def _github_for_new_project(project_id: int, public: bool) -> dict:
    """GH4: make the GitHub repo of a project just added, named after its
    folder, claimed like any git action. A failure leaves the project as it
    is; the Git panel's Create GitHub repo button is there to try again."""
    retry = " The project is added; try again from its Git panel (Create GitHub repo)."
    with core.admission, closing(connect(core.settings.db_path)) as conn:
        project = get_project(conn, project_id)
        if project is None or core.busy(conn, project_id):
            return {"ok": False, "message": "No GitHub repo was made: the project is busy." + retry}
        core.claimed.add(project_id)
    try:
        folder = Path(project["path"])
        page = github.create_repo(folder, github.suggested_name(folder), public=public)
        return {"ok": True, "message": f"Made the GitHub repo {page} and pushed to it.", "url": page}
    except github.RepoMade as exc:      # made on GitHub; creating it again won't help
        return {"ok": False, "message": f"The project is added. {exc}"}
    except gitops.GitError as exc:
        return {"ok": False, "message": f"No GitHub repo was made: {exc}{retry}"}
    finally:
        with core.admission:
            core.claimed.discard(project_id)


@router.get("/projects/{project_id}", response_class=HTMLResponse)
def project_page(request: Request, project_id: int, follow: int | None = None,
                 from_idea: int = 0, report: int | None = None) -> HTMLResponse:
    """The project page. With ?follow=<run id> the task form starts as a
    follow-up of that run: same agent and model, linked to its thread.
    With ?from_idea=1 (a project just made from an idea) Make a plan starts
    with the project's goal. With ?report=<run id> on Hub Maintenance (M5)
    the task form starts as a report of that run's hub-side failure."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        if project["watch_only"]:       # W5: no tasks, plans or tools; only Make it a hub project
            context = {"project": project, "current_project_id": project_id,
                       "adopt_types": addable_types(load_types(core.TYPES_DIR)),
                       "adopt_error": None}
            return core.page(request, "project.html", context)
        form = {}
        followed, _ = engine._followed_run(conn, project_id, str(follow or ""))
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
                    followed["agent"], core.CAPABILITIES_FILE) else "",
                "spent_agent": followed["agent"] if spent else "",
                "follows": str(followed["id"]),
                "follows_title": followed["title"],
                "previous_params": engine._previous_params(project, followed),
            }
        elif report is not None and 0 < report < 2**63 and project["type"] == hub_project.TYPE:
            form = _hub_report_form(conn, project_id, report)
        context = {
            "project": project,
            "current_project_id": project_id,
            "asset_count": count_assets(conn, project_id),
            "run_count": count_runs(conn, project_id),
            **engine._task_context(form, project),
            **planning._pipeline_context(project),
            **planning._plans_context(project),
            "has_printer": make._has_printer(project),
            **_menus_context(project),
            # RV23: where it stands and what needs Dan, on top.
            "standing": state.summary(Path(project["path"])),
        }
        context["project_needs"] = inbox.for_project(conn, project, set(core.tools), context["plans"])
        if project["type"] == core.IDEAS_TYPE:
            context |= _ideas_context(conn, project)
        elif project["type"] == core.SKETCHBOOK_TYPE:
            context |= _sketchbook_context(conn, project)
        elif social is not None and project["type"] == social.SOCIAL_TYPE:
            context |= social.page_context(project)
    if from_idea:
        context["plan_description"] = ideas.plan_text(_project_goal(project))
    return core.page(request, "project.html", context)


def _ideas_context(conn, project) -> dict:
    """The Ideas page: its threads, and which became projects (name -> uid)."""
    made = ideas.promoted(Path(project["path"]))
    ids = {row["name"]: row["uid"] for row in list_projects(conn)}
    return {"idea_threads": ideas.threads(whole_runs(conn, project["id"])),
            "promoted": {root: (name, ids.get(name)) for root, name in made.items()},
            "qwen_up": core.health.get("ollama", False)}


def _sketchbook_context(conn, project) -> dict:
    others = [row for row in list_projects(conn)
              if not is_standing(load_types(core.TYPES_DIR).get(row["type"])) and not row["watch_only"]]
    return {"sketches": sketchbook.gallery(Path(project["path"])),
            "sketch_form": {"count": 1}, "sketch_error": None,
            "send_targets": sorted(others, key=lambda row: row["name"].lower()),
            "comfy_up": core.tool_health.get("comfyui", False), "qwen_up": engine._qwen_up()}


def _project_goal(project) -> str:
    try:
        data = yaml.safe_load((Path(project["path"]) / "project.yaml").read_text(encoding="utf-8"))
        return str((data or {}).get("goal") or "")
    except (OSError, yaml.YAMLError):
        return ""


def _menus_context(project) -> dict:
    """The Play menu, the Build menu (Android builds) and the app's version."""
    choices = make._play_choices(project)
    return {"play_choices": [c for c in choices if not launch.is_build(c.key)],
            "build_choices": [c for c in choices if launch.is_build(c.key)],
            "android_version": make._android_version(project, choices)}


@router.get("/projects/{project_id}/assets", response_class=HTMLResponse)
def assets_panel(request: Request, project_id: int) -> HTMLResponse:
    """RV12: the Assets tab, read when it is first shown."""
    with closing(connect(core.settings.db_path)) as conn:
        context = {"project": core.project_or_404(conn, project_id), "assets": list_assets(conn, project_id)}
    return core.templates.TemplateResponse(request, "_assets.html", context)


@router.get("/projects/{project_id}/assets/folder", response_class=HTMLResponse)
def assets_folder(request: Request, project_id: int, path: str = "", skip: int = 0) -> HTMLResponse:
    """RV12: one folder of the Assets tab, read when it is opened."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        folder = asset_folder(asset_tree(list_assets(conn, project_id, path)), path)
    if folder is None:
        return HTMLResponse('<p class="muted">This folder is gone. Press Rescan.</p>')
    context = {"project": project, "folder": folder, "skip": max(0, skip)}
    return core.templates.TemplateResponse(request, "_asset_folder.html", context)


@router.post("/projects/{project_id}/rescan", response_class=HTMLResponse)
def rescan(request: Request, project_id: int) -> HTMLResponse:
    """Rescan the project folder, then return the assets section for htmx."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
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
    return core.templates.TemplateResponse(request, "_assets.html", context)


@router.post("/projects/{project_id}/upload", response_class=HTMLResponse)
async def upload(
    request: Request,
    project_id: int,
    files: list[UploadFile] = File(default=[]),
    folder: str = Form("assets"),
) -> HTMLResponse:
    """Save files into the project folder, rescan, return the assets section."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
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
    return core.templates.TemplateResponse(request, "_assets.html", context)


@router.post("/projects/{project_id}/delete", response_class=HTMLResponse)
def remove_project(request: Request, project_id: int, delete_folder: str = Form("")) -> Response:
    """Remove the project from the hub, and its folder only if asked."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        error = None
        if is_standing(load_types(core.TYPES_DIR).get(project["type"])):
            error = f"{project['name']} is a standing project; the hub keeps it."
        else:
            with core.admission:        # check and claim together, as for the Git panel
                # Still the project this request read: never a new one that
                # took its id meanwhile (its folder would go with this confirm).
                core.still_there(conn, project)
                busy = core.busy(conn, project_id)
                if not busy:
                    core.claimed.add(project_id)
            if busy:
                error = "This project has a run in progress. Wait for it to finish."
            else:
                try:
                    delete_project(conn, project_id, core.settings.projects_root, bool(delete_folder))
                except ProjectError as exc:
                    error = str(exc)
                finally:
                    with core.admission:
                        core.claimed.discard(project_id)
    if error:
        return core.templates.TemplateResponse(
            request, "_delete.html", {"project": project, "error": error}
        )
    return Response(headers={"HX-Redirect": "/"})


@router.get("/sidebar", response_class=HTMLResponse)
def sidebar(request: Request, current: int | None = None) -> HTMLResponse:
    """The projects sidebar alone; every page refreshes it now and then."""
    return core.templates.TemplateResponse(request, "_sidebar.html", core.sidebar_context(current))


@router.post("/projects/{project_id}/pin", response_class=HTMLResponse)
def pin_project(
    request: Request, project_id: int, pinned: str = Form(""), current: str = Form("")
) -> HTMLResponse:
    """Pin or unpin a project, then return the sidebar."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        set_pinned(conn, project_id, pinned == "1", uid=project["uid"])
    context = core.sidebar_context(int(current) if current.isdigit() else None)
    return core.templates.TemplateResponse(request, "_sidebar.html", context)


def _projects_fragment(request: Request, context: dict) -> HTMLResponse:
    """The projects section, plus an htmx event that refreshes the sidebar."""
    response = core.templates.TemplateResponse(request, "_projects.html", context)
    response.headers["HX-Trigger"] = "projects-changed"
    return response


def _projects_context(conn, form: dict | None = None, error: str | None = None) -> dict:
    return {
        "has_projects": bool(list_projects(conn)),
        "created": None,
        "types": addable_types(load_types(core.TYPES_DIR)),
        "form": form or {},
        "error": error,
        "import_form": {},
        "import_error": None,
        "github_public": github.config()["public"],     # GH4: the Public box's default
    }


def _hub_report_form(conn, hub_id: int, run_id: int) -> dict:
    """M5: the task form, written from a run that failed on the hub's side
    in another project; empty if that isn't what the run is."""
    run = get_run(conn, run_id)
    if run is None or run["project_id"] == hub_id or not hub_report.is_hub_side(run):
        return {}
    return {"title": hub_report.title(run), "description": hub_report.description(run),
            "type": "code", "report": str(run_id)}
