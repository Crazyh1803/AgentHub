"""FastAPI routes."""

import sqlite3
import threading
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

from fastapi import (
    FastAPI,
    HTTPException,
)
from fastapi.staticfiles import StaticFiles

from app import core, engine
from app.routes import project_pages
from app.routes import planning
from app.routes import hub_settings
from app.routes import make
from app.routes import hub
from app.routes import drawer
from app.routes import sketches
from app.routes import runs
from app.routes import git
from app.routes import social
from app import autoclose, backup, pipeline, planner, plans, toolfinder
from app import instance, keep_awake, same_origin
from app import claude_quota, crumbs, events, hub_project, hub_tests
from app import log as hub_log, tokens, uid_paths, watch
from app.phone import bot as phone_bot
from app.phone.commands import Hub as PhoneHub, Project as PhoneProject
from app.adapters import check_health
from app.assets import asset_tree
from app.db import NewerDatabase, connect, init_db
from app.log import log
from app.projects import (
    ProjectError,
    ensure_standing,
    get_project,
    list_projects,
    load_types,
)
from app.runs import (
    LIST_QUERY,
    fail_unfinished_runs,
    get_run,
    list_runs,
    recent_runs,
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
for _feature in (project_pages, planning, hub_settings, make, hub, drawer, sketches, runs, git, social):
    app.router.routes.extend(_feature.router.routes)
app.add_middleware(watch.Guard, db_path=lambda: core.settings.db_path,   # W5: watched folders stay untouched
                   routes=lambda: app.routes)
app.add_middleware(uid_paths.UidPaths, db_path=lambda: core.settings.db_path)   # links name the uid; outside the guard
app.add_middleware(instance.CountPosts)     # a quit waits for run starts in flight
app.add_middleware(same_origin.SameOrigin, hub_url=lambda: core.hub_url())   # no other sites (PA2)
app.mount("/static", StaticFiles(directory=core.WEB_DIR), name="static")
app.mount("/themes", StaticFiles(directory=core.THEMES_DIR), name="themes")


# --- Discovery drawer and scan roots (W5) ----------------------------------------


# --- Ideas (standing project, Dan 2026-12-02) -----------------------------------


# --- Sketchbook (standing project, Dan 2026-12-02) -------------------------------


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


# --- Fix and retry (M1, Dan 2026-12-11; app/fixretry.py) --------------------------


# --- plans (v0.4) -------------------------------------------------------------


# --- Tools & disk (G7, Dan 2026-12-03) -----------------------------------------


