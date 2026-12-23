"""The Settings page and the hub's own controls: themes, phone address, quality
and reports, backups, Google Drive, scan roots, Tools & disk, Diagnostics,
usage and value, the window, quit and restart (G7, PA2, RV2, RV14)."""

import dataclasses
import functools
import inspect
import os
import re
import threading
import time
import urllib.parse
from contextlib import closing
from datetime import datetime, timezone
from html import escape
from pathlib import Path

import yaml
from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse

from app import backup, claude_quota, core, diagnostics, discover, engine, gdrive, hub_merge, hub_project, install as installer_cli, instance, inventory, log as hub_log, plans, quality, reports, restart, toolfinder, value
from app.adapters import check_health, check_logins, run_model
from app.db import connect
from app.log import log
from app.projects import get_project_by_uid, is_standing, list_projects, load_types, ProjectError
from app.routes import make
from app.settings import clean_hub_url, load_settings, save_close_with_browser, save_hub_url, save_theme, SETTINGS_FILE
from app.tools import check_tools, reload_recipes

router = APIRouter()
fixes = core.optional("app.fixes")      # the Log in / Start buttons


def _scan_roots_context(error: str | None = None) -> dict:
    return {"scan_roots": discover.load_roots(), "scan_roots_error": error}


@router.post("/settings/scan-roots/add", response_class=HTMLResponse)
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
    return core.templates.TemplateResponse(request, "_scan_roots.html", _scan_roots_context(error))


@router.post("/settings/scan-roots/remove", response_class=HTMLResponse)
def remove_scan_root(request: Request, root: str = Form("")) -> HTMLResponse:
    try:
        discover.change_roots(lambda roots: [r for r in roots if r != root])
        error = None
    except ValueError as exc:
        error = str(exc)
    return core.templates.TemplateResponse(request, "_scan_roots.html", _scan_roots_context(error))


@router.get("/manifest.webmanifest")
def web_manifest() -> FileResponse:
    """The home-screen manifest (PA3), with the type browsers expect."""
    return FileResponse(core.WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@router.get("/favicon.ico")
def favicon() -> FileResponse:
    path = core.WEB_DIR / "icons" / "agent-hub.ico"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Favicon not found")
    return FileResponse(path, media_type="image/x-icon")


@router.post("/usage/refresh", response_class=HTMLResponse)
def usage_refresh(request: Request, compact: bool = False) -> HTMLResponse:
    """The panel's Refresh: ask Claude Code for its quota (free, a few
    seconds; skipped if an ask is already going), then re-read every gauge."""
    problem = claude_quota.refresh(core.CAPABILITIES_FILE, wait=False)
    return usage_panel(request, refresh=True, problem=problem, compact=compact)


@router.get("/usage", response_class=HTMLResponse)
def usage_panel(request: Request, refresh: bool = False, problem: str | None = None,
                compact: bool = False) -> HTMLResponse:
    """The usage strip under the header; it reloads itself every minute.
    Never runs Claude Code itself: that is POST /usage/refresh. `compact`
    (Home, RV22): one line per agent, its tightest limit."""
    readings = core.current_usage(force=refresh)
    # What the gauges draw (web/gauges/): each reading plus the health check.
    gauge_data = {
        agent: usage.to_json() | {"available": core.health.get(agent, False)}
        for agent, usage in readings.items()
    }
    context = {"usage": readings, "gauge_data": gauge_data, "compact": compact,
               "usage_problem": f"Claude's quota wasn't refreshed: {problem}" if problem else None}
    return core.templates.TemplateResponse(request, "_usage.html", context)


@router.get("/value", response_class=HTMLResponse)
def value_page(request: Request, days: int = value.DEFAULT_DAYS) -> HTMLResponse:
    """RV9: what the tokens bought, per project and per agent."""
    if days not in value.PERIODS:
        days = value.DEFAULT_DAYS
    with closing(connect(core.settings.db_path)) as conn:
        report = value.report(conn, core.adapters, days)
    return core.page(request, "value.html", {"report": report, "days": days, "periods": value.PERIODS})


@router.get("/style", response_class=HTMLResponse)
def style_page(request: Request) -> HTMLResponse:
    """RV21: every part of the design system, in the current theme."""
    return core.page(request, "style.html", {})


@router.post("/health/recheck", response_class=HTMLResponse)
def recheck_health(request: Request) -> HTMLResponse:
    """Run the adapter and tool checks again, then return the header list for htmx."""
    core.health.update(check_health(core.adapters, core.CAPABILITIES_FILE))
    core.logged_out = check_logins(core.adapters, core.health)
    # recipes.yaml edits apply on Recheck: a whole new registry and health,
    # swapped in together, so a request never sees half of either.
    reloaded = reload_recipes(core.tools, core.CAPABILITIES_FILE)
    core.tools, core.tool_health = reloaded, check_tools(reloaded)
    if fixes:
        fixes.check_services()
    context = {"health": core.health, "tool_health": core.tool_health, "logged_out": core.logged_out, "rechecked": True}
    return core.templates.TemplateResponse(request, "_health.html", context)


SETTINGS_TABS = {"general": "General", "agents": "Agents and tools", "tools": "Tools & disk",
                 "backups": "Backups", "diagnostics": "Diagnostics",
                 "project": "This project"}


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, tab: str = "general", project: str = "",
                  gdrive: str = "") -> HTMLResponse:
    """The hub's settings (v0.4 L3), in tabs: General, Agents and tools, and
    This project (Agent tools, Delete) when opened from a project."""
    row = None
    if project:                         # the project's uid, like every project link
        with closing(connect(core.settings.db_path)) as conn:
            row = get_project_by_uid(conn, project)
    tabs = {key: label for key, label in SETTINGS_TABS.items() if key != "project" or row is not None}
    if tab not in tabs:
        tab = "general"
    context = {"tab": tab, "tabs": tabs, "project": row,
               "current_project_id": row["id"] if row else None,
               "close_with_browser_saved": _close_with_browser_saved(), "hub_url_saved": core.hub_url()}
    if tab == "agents":
        context |= {"gdrive_status": core.drive().status(), "gdrive_message": gdrive,
                    "gdrive_client_file": core.drive().client_file, "gdrive_folder": core.drive().folder}
    if tab == "tools":
        context |= _inventory_context()
    if tab == "backups":
        context |= _backups_context()
    if tab == "diagnostics":
        context |= {"report": _diagnostics(), "log_file": hub_log.path_for(core.settings.db_path)}
    if tab == "general":
        context |= _scan_roots_context() | {"reports": reports.load(core.REPORTS_FILE)}
    if tab == "project" and not row["watch_only"]:
        context |= make._agent_tools_context(row)
        context["standing"] = is_standing(load_types(core.TYPES_DIR).get(row["type"]))
    return core.page(request, "settings.html", context)


def _diagnostics() -> str:
    """RV14 (app/diagnostics.py)."""
    newest = next(iter(backup.backups(core.settings.db_path)), None)
    with closing(connect(core.settings.db_path)) as conn:
        return diagnostics.report(
            conn, core.settings.db_path, instance.code_version(), dict(core.health), dict(core.tool_health),
            f"{newest.made:%Y-%m-%d %H:%M} ({newest.label}, {newest.mb})" if newest else "")


def _backups_context(error: str = "", notice: str = "") -> dict:
    return {"backups": backup.backups(core.settings.db_path), "backup_folder": backup.folder_for(core.settings.db_path),
            "backup_keep": backup.load_config()[1], "last_restore": backup.last_restore(core.settings.db_path),
            "backup_error": error, "backup_notice": notice}


@router.post("/settings/backups/make", response_class=HTMLResponse)
def make_backup(request: Request) -> HTMLResponse:
    try:
        made = backup.make(core.settings.db_path, "manual")
        context = _backups_context(notice=f"Backed up ({made.mb}).")
    except backup.BackupError as exc:
        context = _backups_context(error=str(exc))
    return core.templates.TemplateResponse(request, "_backups.html", context)


@router.post("/settings/backups/restore", response_class=HTMLResponse)
def restore_backup(request: Request, name: str = Form(""), with_settings: str = Form("")) -> HTMLResponse:
    """Stop the hub, put the backup in place, start it again (app/restart.py);
    refused during work, like a restart."""
    if not core.htmx(request):
        raise HTTPException(status_code=403, detail="Use the Restore button.")
    try:
        chosen = backup.find(core.settings.db_path, name)
    except backup.BackupError as exc:
        return HTMLResponse(escape(str(exc)))
    return _restart(request, backup.restore_command(core.settings.db_path, chosen.path, with_settings == "1", restart.command()))


@router.get("/settings/gdrive/connect")
def gdrive_connect(request: Request) -> Response:
    """Send the browser to Google to connect Drive; it comes back to the callback."""
    redirect = str(request.url_for("gdrive_callback"))
    try:
        url = core.drive().sign_in_url(redirect)
    except gdrive.DriveError as exc:
        return _gdrive_back(str(exc))
    return Response(status_code=303, headers={"Location": url})


@router.get("/settings/gdrive/callback", name="gdrive_callback")
def gdrive_callback(state: str = "", code: str = "", error: str = "") -> Response:
    if error or not code:
        return _gdrive_back(f"Google Drive was not connected ({error or 'no code'}).")
    try:
        core.drive().finish_sign_in(state, code)
    except gdrive.DriveError as exc:
        return _gdrive_back(str(exc))
    return _gdrive_back("Google Drive is connected.")


@router.post("/settings/gdrive/disconnect")
def gdrive_disconnect() -> Response:
    core.drive().disconnect()
    return _gdrive_back("Google Drive is disconnected. Files already shared stay on Drive.")


def _gdrive_back(message: str) -> Response:
    query = urllib.parse.urlencode({"tab": "agents", "gdrive": message})
    return Response(status_code=303, headers={"Location": f"/settings?{query}#gdrive"})


_settings_lock = threading.Lock()     # a save and the running hub's copy change together


def _not_saved(exc: ValueError | OSError) -> HTMLResponse:
    why = getattr(exc, "strerror", None) or str(exc)
    return HTMLResponse(f'<span class="error" role="alert">Not saved: {escape(why)}</span>')


@router.post("/settings/close-with-browser", response_class=HTMLResponse)
def set_close_with_browser(on: str = Form("")) -> HTMLResponse:
    """Save the switch; the server reads it when it starts."""
    try:
        save_close_with_browser(on == "1", SETTINGS_FILE)
    except (ValueError, OSError) as exc:
        return _not_saved(exc)
    return HTMLResponse('<span class="muted">Saved. It takes effect when the hub starts again.</span>')


@router.post("/settings/hub-url", response_class=HTMLResponse)
def set_hub_url(url: str = Form("")) -> HTMLResponse:
    """Save the phone address (PA2); links use it at once, no restart."""
    url, error = clean_hub_url(url)
    if error:
        return HTMLResponse(f'<span class="error">{escape(error)}</span>')
    try:
        with _settings_lock:
            save_hub_url(url, SETTINGS_FILE)
            core.settings = dataclasses.replace(core.settings, hub_url=url)
    except (ValueError, OSError) as exc:
        return _not_saved(exc)
    return HTMLResponse('<span class="muted">Saved.</span>' if url
                        else '<span class="muted">Cleared: phone messages get no links, and the phone can no longer open the hub.</span>')


def _close_with_browser_saved() -> bool:
    try:
        return load_settings(SETTINGS_FILE).close_with_browser
    except (OSError, KeyError, TypeError, yaml.YAMLError):
        return core.settings.close_with_browser


@router.post("/settings/theme")
def set_theme(theme: str = Form("")) -> Response:
    """Save the theme picked in the header; the page swaps its own stylesheet."""
    if theme not in core.themes():
        raise HTTPException(status_code=400, detail="Unknown theme")
    try:
        with _settings_lock:
            save_theme(theme, SETTINGS_FILE)
            core.settings = dataclasses.replace(core.settings, default_theme=theme)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return Response(status_code=204)


@router.post("/settings/quality")
def set_quality(position: str = Form("")) -> Response:
    """Save the Quality picked in the header (v0.4 step 6b)."""
    if position not in quality.POSITIONS:
        raise HTTPException(status_code=400, detail="Unknown quality position")
    try:
        quality.save_default(position, core.QUALITY_FILE)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return Response(status_code=204)


@router.post("/settings/reports", response_class=HTMLResponse)
def set_reports(key: str = Form(""), value: str = Form("")) -> HTMLResponse:
    """Save Report style or Ask first (R1) from Settings > General."""
    if value not in {"style": reports.STYLES, "ask_first": reports.ASK_FIRST}.get(key, ()):
        raise HTTPException(status_code=400, detail="Unknown report setting")
    try:
        reports.save(key, value, core.REPORTS_FILE)
    except (ValueError, OSError) as exc:
        return _not_saved(exc)
    return HTMLResponse('<span class="muted">Saved.</span>')


@router.post("/window/open")
def window_opened() -> Response:
    """A hub page was opened in the browser (web/autoclose.js)."""
    core.presence.opened()
    return Response(status_code=204)


@router.post("/window/close")
def window_closed() -> Response:
    core.presence.closed()
    return Response(status_code=204)


@router.get("/hub/instance")
def hub_instance() -> dict:
    """Who this hub is, for a second start to find (app/desktop.py)."""
    return instance.info(busy=core.runs_going())


@router.post("/hub/quit")
def hub_quit(request: Request) -> Response:
    """Stop this hub, for a newer start; never during a run."""
    if request.url.hostname not in instance.LOOPBACK:      # DNS rebinding
        return Response(status_code=403)
    if request.headers.get(instance.QUIT_HEADER) != str(os.getpid()):
        return Response(status_code=403)        # no header, or meant for another hub
    if not instance.begin_quit():       # from now on _busy() refuses new runs
        return Response(status_code=202)    # already stopping: that stop decides
    try:
        busy = core.runs_going()
        if not busy:
            threading.Timer(0.3, _quit_if_idle).start()    # answer first, then stop
    except BaseException:
        instance.cancel_quit()
        raise
    if busy:
        instance.cancel_quit()
        return Response(status_code=409)
    return Response(status_code=202)


@router.post("/hub/restart", response_class=HTMLResponse)
def hub_restart(request: Request, expect: str = Form("")) -> HTMLResponse:
    """M4c: Restart hub, from its button only (after Merge into the hub):
    stop this hub when nothing runs, and a helper (app/restart.py) starts
    it again the way it was started. Never on its own, never during work.
    `expect`: the commit the update just made; after an update the restart
    happens only if the hub's checkout is still exactly there."""
    if not core.htmx(request):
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
        busy = core.hub_working() or bool(core.claimed)
    except BaseException:
        instance.release("restart")
        raise
    if busy:
        instance.release("restart")
        return HTMLResponse("Something is running (a run, plan, pipeline, the hub's tests or a git action). "
                            "Restart when it has finished.")
    stop = functools.partial(_restart_if_idle, again) if again else _restart_if_idle
    threading.Timer(0.3, stop).start()      # answer first, then stop
    return core.templates.TemplateResponse(request, "_restarting.html", {"pid": os.getpid()})


def _restart_if_idle(again: list[str] | None = None) -> None:
    """Like _quit_if_idle(), with the helper started just before the stop."""
    try:
        if core.idle_after_starts(timeout_s=10) and not core.hub_working():
            port = int(os.environ.get("HUB_PORT", "8000"))
            host = os.environ.get("HUB_HOST", "127.0.0.1")
            host = "127.0.0.1" if host in ("0.0.0.0", "") else host       # where to look, not where to bind
            restart.start_helper(os.getpid(), host, port, again or restart.command(),
                                 core.settings.db_path.parent / "hub-restart.log")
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
        if core.idle_after_starts(timeout_s=10):
            instance.request_quit()
            return
    except Exception as exc:        # noqa: BLE001 (a timer thread: report, don't stay half-stopped)
        log.warning(f"could not stop: {exc}")
    instance.cancel_quit()


_scan_lock = threading.Lock()


def _project_folders() -> dict[str, dict]:
    """Normalized folder -> project row, for every project."""
    with closing(connect(core.settings.db_path)) as conn:
        return {installer_cli._key(Path(row["path"])): row for row in list_projects(conn)}


def _inventory_sources() -> inventory.Sources:
    finder = toolfinder.load_settings()
    comfyui = core.tools.get("comfyui")
    projects = [Path(key) for key in _project_folders()]
    recipes = {name: tool.executable for name, tool in core.tools.items() if getattr(tool, "is_recipe", False)}
    types = {name: list(t.get("tools") or []) for name, t in load_types(core.TYPES_DIR).items()}
    return inventory.Sources(
        log=toolfinder.install_log(finder),
        comfy_models=finder.comfyui_models, tools_root=finder.tools_root, recipes=recipes,
        catalog=toolfinder.load_catalog(), ollama_list=inventory.ollama_list,
        workflow_dirs=[*getattr(comfyui, "workflow_dirs", []), *(p / "workflows" for p in projects)],
        type_tools=types, ollama_default=run_model("ollama", core.CAPABILITIES_FILE) or "",
        tool_sources=_tool_sources())


def _tool_sources() -> dict[str, str]:
    """Each hub tool's Python source: some build their ComfyUI graph in code
    and name the model files there (model3d)."""
    sources = {}
    for name, tool in core.tools.items():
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
        uses = inventory.usage(core.settings.db_path, [Path(k) for k in _project_folders()], src.ollama_default)
        finder = toolfinder.load_settings()
        installed = {o.id for options in src.catalog.values() for o in options if toolfinder.installed(o, finder)}
        inventory.judge(items, uses, installed, src.catalog, now, inventory.load_settings(SETTINGS_FILE).keep_days)
        inventory.save(core.inventory_file(), items, now)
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
    scanned_at, _ = inventory.load(core.inventory_file())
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
    with closing(connect(core.settings.db_path)) as conn:
        row = conn.execute("SELECT agent FROM runs WHERE finished_at IS NULL "
                           "AND agent IN ('comfyui', 'model3d', 'installer') LIMIT 1").fetchone()
    return f"a {row['agent']} run is in progress" if row else ""


def _inventory_context() -> dict:
    scanned_at, items = inventory.load(core.inventory_file())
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
    disks = [(label, folder, installer_cli._free_gb(folder)) for label, folder in core.disk_folders()]
    return {"inventory_rows": rows, "scanned_at": scanned_at[:16].replace("T", " "),
            "freeable_gb": inventory.freeable_gb(items), "disks": disks, "min_free_gb": keep,
            "scanning": _scan_lock.locked()}


@router.post("/settings/tools/scan", response_class=HTMLResponse)
def scan_tools(request: Request) -> HTMLResponse:
    """Scan now (htmx), then show the table again."""
    if request.headers.get("HX-Request") != "true":
        raise HTTPException(status_code=403, detail="Scan from the Settings page")
    note = "" if refresh_inventory() else "A scan is already running; this shows the last one."
    return core.templates.TemplateResponse(request, "_inventory.html", _inventory_context() | {"inventory_note": note})


@router.post("/settings/tools/remove/{option_id}")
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
        run_id, started = engine._start_task(background, row["project"], form)
        if run_id is not None:
            return Response(headers={"HX-Redirect": f"/runs/{run_id}"})
        error = started["error"]
    return core.templates.TemplateResponse(request, "_inventory.html", context | {"inventory_note": error})
