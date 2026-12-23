"""The web app: startup and shutdown, the middleware, and the route modules
(app/routes/) joined into one app. What they share is in app/core.py; starting
runs is app/engine.py's."""

import sqlite3
import threading
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import (autoclose, backup, claude_quota, core, crumbs, events, hub_project, hub_tests, instance, keep_awake, look,
                 log as hub_log, plans, same_origin, tokens, toolfinder, uid_paths, watch)
from app.adapters import check_health, check_logins
from app.assets import asset_tree
from app.db import NewerDatabase, connect, init_db
from app.log import log
from app.projects import ProjectError, ensure_standing, load_types
from app.routes import drawer, git, hub, hub_settings, look as look_routes, make, planning, project_pages, runs, sketches

# RV18: deletable. Without app/routes/social.py (and app/social_*.py), or
# without app/phone/ and app/phone_view.py, the hub runs without them.
social = core.optional("app.routes.social")
phone_bot = core.optional("app.phone.bot")
phone_view = core.optional("app.phone_view")
# RV25: search and the Ctrl+K palette; its routes only with its module (either file may be deleted).
search = core.optional("app.routes.search") if core.optional("app.search") is not None else None
# The Log in / Start buttons (config/fixes.yaml), as deletable.
fixes = core.optional("app.fixes")
fix_routes = core.optional("app.routes.fixes") if fixes is not None else None
from app.runs import fail_unfinished_runs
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
    last days or the coming ones (a quota's reset), else "2026-12-03 15:14"."""
    text = local_time(stamp)
    try:
        moment = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text
    days = (datetime.now().date() - moment.date()).days
    if days == 0:
        return moment.strftime("%H:%M")
    return moment.strftime("%a %H:%M") if 0 < abs(days) < 7 else text[:16]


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
    core.logged_out = check_logins(core.adapters, core.health)
    core.tool_health.update(check_tools(core.tools))
    if fix_routes:
        threading.Thread(target=fixes.check_services, daemon=True).start()      # gh asks GitHub, off the start
    threading.Thread(target=toolfinder.warm, daemon=True).start()   # nvidia-smi, off the request path
    threading.Thread(target=hub_settings._scan_loop, daemon=True).start()         # Tools & disk (G7)
    if core.settings.close_with_browser:
        watch_browser()
    stop_awake = keep_awake.start(core.settings.keep_awake, core.hub_working)     # PA7
    try:
        stop_phone = (phone_bot.start(lambda: core.hub_url(), hub=phone_view.phone_hub())     # only with config/telegram.local.yaml (PA4-5)
                      if phone_bot and phone_view else None)
        stop_crumbs = crumbs.start(core.settings.db_path)     # breadcrumbs after runs and plans
        # Claude's real quota (app/claude_quota.py): now, after Claude runs and when plans end.
        quota_listener = claude_quota.listener(core.CAPABILITIES_FILE, _reread_usage)
        events.subscribe(quota_listener)
        hub_tests.start()           # M4a: the hub's tests may run (button only)
        stop_backups = backup.start(core.settings.db_path)       # RV2: once a day
        stop_calendar = threading.Event()   # SP4: the social projects' weekly runs
        if social:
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
for _feature in (project_pages, planning, hub_settings, make, hub, drawer, sketches, runs, git, look_routes, social, search, fix_routes):
    if _feature is None:
        continue
    app.router.routes.extend(_feature.router.routes)
app.add_middleware(watch.Guard, db_path=lambda: core.settings.db_path,   # W5: watched folders stay untouched
                   routes=lambda: app.routes)
app.add_middleware(uid_paths.UidPaths, db_path=lambda: core.settings.db_path)   # links name the uid; outside the guard
app.add_middleware(instance.CountPosts)     # a quit waits for run starts in flight
app.add_middleware(same_origin.SameOrigin, hub_url=lambda: core.hub_url())   # no other sites (PA2)
app.mount("/static", StaticFiles(directory=core.WEB_DIR), name="static")
app.mount("/themes", StaticFiles(directory=core.THEMES_DIR), name="themes")


# RV12: how many files a folder lists, and how much of a long text a page shows, at first.
FILES_PAGE = 200
SHOWN_CHARS = 100_000
# Read at each use: a template that is imported keeps the globals it first saw.
core.templates.env.globals.update(files_page=lambda: FILES_PAGE, look_types=lambda: look.TYPES, shown_chars=lambda: SHOWN_CHARS,
                                  has_search=search is not None,
                                  fix_button=fix_routes.button if fix_routes else lambda name: "",
                                  service_health=lambda: fixes.services if fix_routes else {})


def watch_browser(interval_s: float = 1.0):
    """Browser mode: stop once the last hub page is closed, through the same
    gate as /hub/quit, so a run let in just before it keeps the hub up."""
    return autoclose.watch(core.presence, core.runs_going, stop=instance.request_quit,
                           interval_s=interval_s,
                           begin=lambda: instance.claim("autoclose"),
                           cancel=lambda: instance.release("autoclose"),
                           settle=lambda: core.idle_after_starts(timeout_s=10))


