"""FastAPI routes."""

from html import escape
import sqlite3
import threading
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

import yaml
from fastapi import (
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

from app import core, engine
from app.routes import planning
from app.routes import hub_settings
from app.routes import make
from app.routes import hub
from app.routes import drawer
from app.routes import sketches
from app.routes import runs
from app.routes import git
from app.routes import social
from app import autoclose, backup, github, gitops, ideas, launch, publish_record, sketchbook, social_post, limits, pipeline, planner, plans, toolfinder
from app import instance, keep_awake, same_origin
from app import claude_quota, crumbs, events, hub_project, hub_report, hub_tests, opener, scanner
from app import log as hub_log, tokens, uid_paths, watch, workbench
from app.phone import bot as phone_bot
from app.phone.commands import Hub as PhoneHub, Project as PhoneProject
from app.adapters import check_health, model_choices
from app.assets import UploadError, asset_folder, asset_tree, count_assets, list_assets, save_upload, scan_project
from app.db import NewerDatabase, connect, init_db
from app.log import log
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
    )
from app.router import AUTO
from app.runs import (
    LIST_QUERY,
    count_runs,
    fail_unfinished_runs,
    get_run,
    list_runs,
    recent_runs,
    whole_runs,
)
from app.settings import ensure_folders
from app.tools import check_tools


core.templates.env.filters["asset_tree"] = asset_tree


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


core.templates.env.filters["local_time"] = local_time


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


core.templates.env.filters["short_time"] = short_time


def run_tokens(run) -> str:
    """What an agent's run spent, or why that is unknown; "" for a tool run."""
    if run["finished_at"] is None or run["agent"] not in core.adapters:
        return ""
    return tokens.describe(run["agent"], run["exit_code"], run["tokens_in"], run["tokens_out"], run["tokens_cached"])


core.templates.env.filters["short_tokens"] = tokens.short
core.templates.env.filters["run_tokens"] = run_tokens
core.templates.env.filters["plan_summary"] = plans.summary


def _reread_usage() -> None:
    core.current_usage(force=True)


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
    ensure_folders(core.settings)
    instance.lock_database(core.settings.db_path)     # before failing "unfinished" runs
    hub_log.start(core.settings.db_path)              # it holds the database, so the log is its own
    global start_problem
    try:
        backup.before_start(core.settings.db_path)    # RV2: before new code changes the database
    except backup.BackupError as exc:
        start_problem = str(exc)                # for the desktop window's message
        instance.unlock_database()
        raise
    with closing(connect(core.settings.db_path)) as conn:
        try:
            init_db(conn)
        except (NewerDatabase, sqlite3.Error) as exc:       # RV13: a migration is whole or not at all
            start_problem = str(exc) if isinstance(exc, NewerDatabase) else MIGRATION_FAILED.format(exc)
            instance.unlock_database()
            raise
        fail_unfinished_runs(conn)
        # Ideas, Sketchbook and Hub Maintenance always exist (Dan, 2026-12-02; M3).
        for problem in ensure_standing(conn, core.settings.projects_root, load_types(core.TYPES_DIR), _prepare_standing):
            log.warning(f"could not create a standing project: {problem}")
        _check_hub_projects(conn)
    log.info(f"started: {instance.code_version() or 'code version unknown'}")      # the checkout this hub started from
    core.health.update(check_health(core.adapters, core.CAPABILITIES_FILE))
    core.tool_health.update(check_tools(core.tools))
    threading.Thread(target=toolfinder.warm, daemon=True).start()   # nvidia-smi, off the request path
    threading.Thread(target=hub_settings._scan_loop, daemon=True).start()         # Tools & disk (G7)
    if core.settings.close_with_browser:
        watch_browser()
    stop_awake = keep_awake.start(core.settings.keep_awake, core.hub_working)     # PA7
    try:
        stop_phone = phone_bot.start(lambda: core.hub_url(), hub=phone_hub())   # only with config/telegram.local.yaml (PA4-5)
        stop_crumbs = crumbs.start(core.settings.db_path)     # breadcrumbs after runs and plans
        # Claude's real quota (app/claude_quota.py): now, after Claude runs and when plans end.
        quota_listener = claude_quota.listener(core.CAPABILITIES_FILE, _reread_usage)
        events.subscribe(quota_listener)
        hub_tests.start()           # M4a: the hub's tests may run (button only)
        stop_backups = backup.start(core.settings.db_path)       # RV2: once a day
        stop_calendar = threading.Event()   # SP4: the social projects' weekly runs
        threading.Thread(target=social._calendar_loop, args=(stop_calendar,), daemon=True).start()
        claude_quota.in_background(core.CAPABILITIES_FILE, _reread_usage)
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
# Each feature's routes join the app's own list (not include_router, which
# nests them): the watch guard walks that list (app/watch.py).
for _feature in (planning, hub_settings, make, hub, drawer, sketches, runs, git, social):
    app.router.routes.extend(_feature.router.routes)
app.add_middleware(watch.Guard, db_path=lambda: core.settings.db_path,   # W5: watched folders stay untouched
                   routes=lambda: app.routes)
app.add_middleware(uid_paths.UidPaths, db_path=lambda: core.settings.db_path)   # links name the uid; outside the guard
app.add_middleware(instance.CountPosts)     # a quit waits for run starts in flight
app.add_middleware(same_origin.SameOrigin, hub_url=lambda: core.hub_url())   # no other sites (PA2)
app.mount("/static", StaticFiles(directory=core.WEB_DIR), name="static")
app.mount("/themes", StaticFiles(directory=core.THEMES_DIR), name="themes")


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    """Home: the workbench board, the forms to add a project, then the
    latest runs across all projects."""
    with closing(connect(core.settings.db_path)) as conn:
        context = (_projects_context(conn) | {"recent": recent_runs(conn)}
                   | _workbench_context(conn))
    return core.page(request, "index.html", context)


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


@app.post("/squirrel", response_class=HTMLResponse)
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


@app.get("/projects/{project_id}/bar", response_class=HTMLResponse)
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


@app.get("/projects/{project_id}/health", response_class=HTMLResponse)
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


@app.post("/projects/{project_id}/open", response_class=HTMLResponse)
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


# --- Discovery drawer and scan roots (W5) ----------------------------------------


@app.post("/projects/{project_id}/adopt")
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


@app.post("/projects/{project_id}/cadence", response_class=HTMLResponse)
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


@app.post("/projects/{project_id}/checked", response_class=HTMLResponse)
def mark_project_checked(request: Request, project_id: int) -> HTMLResponse:
    """Checked today (W3): the project's check-in interval starts again."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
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


@app.get("/projects/{project_id}", response_class=HTMLResponse)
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
        }
        if project["type"] == core.IDEAS_TYPE:
            context |= _ideas_context(conn, project)
        elif project["type"] == core.SKETCHBOOK_TYPE:
            context |= _sketchbook_context(conn, project)
        elif project["type"] == social.SOCIAL_TYPE:
            context["posts"] = [publish_record.row(p) for p in social_post.find(Path(project["path"]))]
            context |= social._board_context(project)
    if from_idea:
        context["plan_description"] = ideas.plan_text(_project_goal(project))
    return core.page(request, "project.html", context)


# --- Ideas (standing project, Dan 2026-12-02) -----------------------------------


def _ideas_context(conn, project) -> dict:
    """The Ideas page: its threads, and which became projects (name -> uid)."""
    made = ideas.promoted(Path(project["path"]))
    ids = {row["name"]: row["uid"] for row in list_projects(conn)}
    return {"idea_threads": ideas.threads(whole_runs(conn, project["id"])),
            "promoted": {root: (name, ids.get(name)) for root, name in made.items()},
            "qwen_up": core.health.get("ollama", False)}


# --- Sketchbook (standing project, Dan 2026-12-02) -------------------------------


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


# --- the phone bot's view of the hub (PA5) -------------------------------------
# The same functions the web pages use. Deleting app/phone/ means deleting this
# section, its import and the lifespan line.


def phone_hub() -> PhoneHub:
    def project(shown: PhoneProject):
        """The project the bot showed, or None if it is gone or its id now
        names another project (SQLite reuses ids; the uid never is)."""
        with closing(connect(core.settings.db_path)) as conn:
            row = get_project(conn, shown.id)
        if row is None or row["uid"] is None or (row["uid"], row["path"]) != (shown.uid, shown.path):
            return None
        return row

    def projects() -> list:
        with closing(connect(core.settings.db_path)) as conn:
            return [PhoneProject(row["id"], row["name"], row["uid"], row["path"])
                    for row in list_projects(conn) if not row["watch_only"]]     # W5: nothing to run there

    def installer_only(form: dict) -> str | None:
        if not getattr(core.tools.get(form["agent"]), "in_plans", True):
            return f"{form['agent']} runs only from the hub's own pages."
        return None

    def preview_task(shown: PhoneProject, form: dict):
        found = project(shown)
        if found is None:
            return None, core.PROJECT_GONE
        if error := installer_only(form):
            return None, error
        with closing(connect(core.settings.db_path)) as conn:
            plan = engine._plan_task(conn, found, dict(form))
            if not plan["error"] and core.busy(conn, found["id"]):
                plan["error"] = core.BUSY_ERROR
        agent = plan["route"].agent if plan["route"] is not None else form["agent"]
        return agent, plan["error"]

    def start_task(shown: PhoneProject, form: dict, expect_agent: str | None = None):
        found = project(shown)
        if found is None:
            return None, core.PROJECT_GONE
        if error := installer_only(form):
            return None, error
        try:
            run_id, plan = engine._start_task(engine._Threads(), found, dict(form), expect_agent)
        except HTTPException:
            return None, core.PROJECT_GONE
        return run_id, plan["error"]

    def preview_plan(shown: PhoneProject):
        found = project(shown)
        if found is None:
            return None, core.PROJECT_GONE
        if not Path(found["path"]).is_dir():
            return None, f"The project folder is missing: {found['path']}"
        with closing(connect(core.settings.db_path)) as conn:
            if core.busy(conn, found["id"]):
                return None, core.BUSY_ERROR
        route = engine._route_agent_step(found, planner.load_config().task_type)
        if route.agent is None:
            return None, "No agent is available to write the plan."
        return route.agent, None

    def start_plan(shown: PhoneProject, goal: str, expect_agent: str | None = None):
        found = project(shown)
        if found is None:
            return None, core.PROJECT_GONE
        try:
            return engine.start_planner(engine._Threads(), found, goal, expect_agent)
        except HTTPException:
            return None, core.PROJECT_GONE

    def status() -> list[str]:
        with closing(connect(core.settings.db_path)) as conn:
            running = conn.execute(LIST_QUERY + "WHERE runs.finished_at IS NULL ORDER BY runs.id").fetchall()
            names = {row["id"]: row["name"] for row in list_projects(conn)}
        lines = [f"Run {r['id']} running: {r['title']} ({r['project_name']}, {r['agent']})" for r in running]
        busy = {r["project_id"] for r in running}
        lines += [f"{name}: a plan or pipeline is running" for pid, name in names.items()
                  if pid not in busy and (plans.is_active(pid) or pipeline.is_active(pid))]
        return lines

    def runs(project_id: int | None, count: int) -> list[dict]:
        with closing(connect(core.settings.db_path)) as conn:
            rows = recent_runs(conn, count) if project_id is None else list_runs(conn, project_id, count)
        return [dict(row) for row in rows]

    def run(run_id: int) -> dict | None:
        with closing(connect(core.settings.db_path)) as conn:
            row = get_run(conn, run_id)
        return dict(row) if row is not None else None

    def plan_fingerprint(shown: PhoneProject, plan_id: int) -> str | None:
        found = project(shown)
        plan = plans.read_plan(Path(found["path"]), plan_id, found["id"]) if found else None
        return plans.fingerprint(plan) if plan else None

    def plan_approve(shown: PhoneProject, plan_id: int, expect: str) -> str | None:
        found = project(shown)
        if found is None:
            return core.PROJECT_GONE
        try:
            return planning.approve_plan(engine._Threads(), found, plan_id, expect=expect)
        except HTTPException:
            return "that plan is gone."

    def step_action(shown: PhoneProject, plan_id: int, number: int, action: str, expect: str) -> str | None:
        found = project(shown)
        if found is None:
            return core.PROJECT_GONE
        if action not in ("retry", "skip"):
            return "That button isn't for the phone."
        try:
            error = planning.plan_step(engine._Threads(), found, plan_id, number, action, {}, expect=expect)
            return planning.PLAN_CHANGED if error and error.startswith("The plan changed meanwhile") else error
        except HTTPException:
            return "that plan or step is gone."

    def check(shown: PhoneProject, plan_id: int, number: int, action: str, seen: int, text: str) -> str | None:
        """CK5: Looks good or Change it on a step check, as the plan page does."""
        found = project(shown)
        if found is None:
            return core.PROJECT_GONE
        form = {"seen": str(seen), f"check_change_{number}": text, f"check_input_{number}": text,
                "picked": text}     # IP2: `choose` names one of the pictures
        try:
            return planning.plan_step(engine._Threads(), found, plan_id, number, action, form)
        except HTTPException:
            return "that plan or step is gone."

    def answer(shown: PhoneProject, run_id: int, answers: str):
        """R6: answer a run's questions from the phone, as its page would."""
        found = project(shown)
        if found is None:
            return None, core.PROJECT_GONE
        try:
            return engine.answer_run(engine._Threads(), run_id, found["uid"], answers)
        except HTTPException:
            return None, f"run {run_id} is gone."

    def card_answer(shown: PhoneProject, name: str, action: str, stage: str, seen: str, media: str,
                    note: str) -> str | None:
        """SP8: OK or changes for a script or made content, as the board does."""
        found = project(shown)
        if found is None or found["type"] != social.SOCIAL_TYPE:
            return core.PROJECT_GONE
        if watch.is_watch_only(found):          # the phone doesn't pass through watch.Guard
            return core.WATCH_ONLY_ERROR
        try:
            if action == "change":
                start, args = social._changes_start(found, name, seen, note, media)
                run_id, error = social._admit_social(found, *start)
                if not error:
                    error = engine._schedule(engine._Threads(), run_id, social._rewrite_run, run_id, found["id"],
                                      Path(found["path"]), *args)
            elif stage == "script":
                error = social._move_card(found, name, seen, lambda c: "script_ok" if c.stage == "script" else "(not a script)",
                                   "approved", "from the phone")
            else:
                error = social._move_card(found, name, seen, social._content_ok(found["id"], name, media), "content approved",
                                   "from the phone")
        except HTTPException:
            return f"{name} is gone."
        if error and "since this page was opened" in error:
            return f"{name} changed since this message. Look at it on the Content board."
        return error or None

    return PhoneHub(projects, preview_task, start_task, preview_plan, start_plan, status, runs, run,
                    engine.task_form, plan_fingerprint=plan_fingerprint, approve_plan=plan_approve,
                    plan_step=step_action, plan_check=check, answer=answer, card_answer=card_answer)


FILES_PAGE = 200
SHOWN_CHARS = 100_000
# Read at each use: a template that is imported keeps the globals it first saw.
core.templates.env.globals.update(files_page=lambda: FILES_PAGE, shown_chars=lambda: SHOWN_CHARS)


@app.get("/projects/{project_id}/assets", response_class=HTMLResponse)
def assets_panel(request: Request, project_id: int) -> HTMLResponse:
    """RV12: the Assets tab, read when it is first shown."""
    with closing(connect(core.settings.db_path)) as conn:
        context = {"project": core.project_or_404(conn, project_id), "assets": list_assets(conn, project_id)}
    return core.templates.TemplateResponse(request, "_assets.html", context)


@app.get("/projects/{project_id}/assets/folder", response_class=HTMLResponse)
def assets_folder(request: Request, project_id: int, path: str = "", skip: int = 0) -> HTMLResponse:
    """RV12: one folder of the Assets tab, read when it is opened."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        folder = asset_folder(asset_tree(list_assets(conn, project_id, path)), path)
    if folder is None:
        return HTMLResponse('<p class="muted">This folder is gone. Press Rescan.</p>')
    context = {"project": project, "folder": folder, "skip": max(0, skip)}
    return core.templates.TemplateResponse(request, "_asset_folder.html", context)


@app.post("/projects/{project_id}/rescan", response_class=HTMLResponse)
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


@app.post("/projects/{project_id}/upload", response_class=HTMLResponse)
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


@app.post("/projects/{project_id}/delete", response_class=HTMLResponse)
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


@app.get("/sidebar", response_class=HTMLResponse)
def sidebar(request: Request, current: int | None = None) -> HTMLResponse:
    """The projects sidebar alone; every page refreshes it now and then."""
    return core.templates.TemplateResponse(request, "_sidebar.html", core.sidebar_context(current))


@app.post("/projects/{project_id}/pin", response_class=HTMLResponse)
def pin_project(
    request: Request, project_id: int, pinned: str = Form(""), current: str = Form("")
) -> HTMLResponse:
    """Pin or unpin a project, then return the sidebar."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        set_pinned(conn, project_id, pinned == "1", uid=project["uid"])
    context = core.sidebar_context(int(current) if current.isdigit() else None)
    return core.templates.TemplateResponse(request, "_sidebar.html", context)


# --- Backups (RV2, app/backup.py) -------------------------------------------------


# --- Google Drive (S3 step M1, Dan 2026-12-02) ----------------------------------


def watch_browser(interval_s: float = 1.0):
    """Browser mode: stop once the last hub page is closed, through the same
    gate as /hub/quit, so a run let in just before it keeps the hub up."""
    return autoclose.watch(core.presence, core.runs_going, stop=instance.request_quit,
                           interval_s=interval_s,
                           begin=lambda: instance.claim("autoclose"),
                           cancel=lambda: instance.release("autoclose"),
                           settle=lambda: core.idle_after_starts(timeout_s=10))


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


# --- Fix and retry (M1, Dan 2026-12-11; app/fixretry.py) --------------------------


# --- plans (v0.4) -------------------------------------------------------------


# --- Tools & disk (G7, Dan 2026-12-03) -----------------------------------------


