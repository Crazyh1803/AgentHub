"""Making and playing a project: Make it (Android, Windows), the Android version
and Gradle wrapper, Play and its files, the printer, and the agent-tools
switch (T4, PL1-PL3)."""

from contextlib import closing
from html import escape
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse

from app import core, engine, launch, mcp_config, play
from app.assets import scan_project
from app.db import connect
from app.projects import load_types
from app.settings import ROOT
from app.tools import android_build, windows_build
from app.tools.base import ParamError

try:                    # optional (Android version line in the Play menu)
    from app import android_version
except ImportError:     # pragma: no cover
    android_version = None
try:                    # optional (T4): without it, Make it ... stays greyed out
    from app import build_targets
except ImportError:     # pragma: no cover
    build_targets = None

router = APIRouter()


BUILD_TARGETS_FILE = ROOT / "config" / "build_targets.yaml"     # T4: Make it ... recipes


def _play_choices(project) -> list:
    """The project's Play menu (app/launch.py). The Android builds are
    offered only while the android_build tool is loaded."""
    folder = Path(project["path"])
    # The Python tool, not a recipe that happens to share its name.
    signing_problem = getattr(core.tools.get("android_build"), "signing_problem", None)
    android = callable(signing_problem)
    problem = signing_problem(folder) if android and launch.has_android(folder) else ""
    windows = getattr(core.tools.get("windows_build"), "problem", None)    # the Python tool, not a recipe
    found = launch.choices(folder, project["uid"], launch.godot_program(core.CAPABILITIES_FILE),
                           android_tool=android, aab_problem=problem,
                           windows_problem=windows(folder) if callable(windows) else None,
                           windows_tool=callable(windows))
    for choice in found:            # T4: Make it ... is a button where a recipe covers this kind of app
        if choice.key in MAKE_KEYS and build_targets is not None and build_targets.ways(MAKE_KEYS[choice.key], launch.app_kind(folder),
                                                          BUILD_TARGETS_FILE):
            choice.problem = ""
    return found


MAKE_KEYS = {launch.MAKE_ANDROID: "android", launch.MAKE_WINDOWS: "windows"}


def _make_offered(project, target: str) -> tuple[str, list] | None:
    """The app kind and the ways, while the Build menu offers Make it ... for target."""
    folder = Path(project["path"])
    key = {target: key for key, target in MAKE_KEYS.items()}.get(target)
    if build_targets is None or key is None or key not in {c.key for c in _play_choices(project) if not c.problem}:
        return None
    kind = launch.app_kind(folder)
    found = build_targets.ways(target, kind, BUILD_TARGETS_FILE)
    return (kind, found) if found else None


@router.post("/projects/{project_id}/make/{target}/ask", response_class=HTMLResponse)
def make_target_panel(request: Request, project_id: int, target: str) -> HTMLResponse:
    """T4: the confirm for Make it an Android / Windows app. With more than one
    way, Qwen (free) recommends one first; Dan picks and confirms. A POST:
    it runs the local model, so the same-origin check covers it."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    offered = _make_offered(project, target)
    if offered is None:
        return HTMLResponse('<span class="error" role="alert">That can&#39;t be offered now.</span>')
    kind, ways = offered
    if len(ways) == 1:
        pick = build_targets.default_pick(ways, "")
    elif not engine._qwen_up():
        pick = build_targets.default_pick(ways, "Qwen isn't running, so this is the usual choice.")
    else:
        folder = Path(project["path"])
        answer = engine._ask_qwen(build_targets.question(target, kind, ways, folder), folder)
        pick = build_targets.read_pick(answer.stdout if answer.exit_code == 0 else "", ways) or \
            build_targets.default_pick(ways, "Qwen gave no clear answer, so this is the usual choice.")
    return core.templates.TemplateResponse(request, "_make_target.html", {
        "project": project, "target": target, "target_name": build_targets.TARGETS[target],
        "kind": kind, "ways": ways, "pick": pick})


@router.post("/projects/{project_id}/make/{target}", response_class=HTMLResponse)
def make_target(background: BackgroundTasks, project_id: int, target: str, way: str = Form("")) -> Response:
    """T4: start the agent task for the chosen way (uses tokens)."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    offered = _make_offered(project, target)
    chosen = next((w for w in offered[1] if w.id == way), None) if offered else None
    if chosen is None:
        return HTMLResponse('<span class="error" role="alert">That can&#39;t be started now.</span>')
    run_id, plan = engine._start_task(background, project, build_targets.task(target, chosen))
    if run_id is None:
        return HTMLResponse(f'<span class="error" role="alert">{escape(plan["error"])}</span>')
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _gradle_dir(project) -> str:
    """Where the project's Android Gradle build is (launch.android_dir)."""
    return launch.android_dir(Path(project["path"])) or launch.ANDROID_DIR


def _android_version(project, choices: list | None = None):
    """The app's version for the Play menu, while it offers Android builds
    (choices: the menu, when the caller already has it)."""
    choices = _play_choices(project) if choices is None else choices
    if android_version is None or not any(c.key.startswith("android:") for c in choices):
        return None
    try:
        return android_version.read(Path(project["path"]), _gradle_dir(project))
    except android_version.VersionError:      # the file can't be read: no line, no form
        return None


@router.post("/projects/{project_id}/android-version", response_class=HTMLResponse)
def set_android_version(request: Request, project_id: int, code: str = Form(""),
                        name: str = Form("")) -> HTMLResponse:
    """Set versionCode and versionName in the app's own file (pubspec.yaml or
    android/app/build.gradle), e.g. to match the Play Console. The snapshot
    commit before the next run records it."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    # Read, check and write under the lock, so neither a build nor another
    # save touches the file in between. A quick file edit, never a build.
    with core.admission, closing(connect(core.settings.db_path)) as conn:
        core.still_there(conn, project)
        busy = core.busy(conn, project_id)
        version = _android_version(project)
        error = ""
        if version is None:
            error = "This project has no Android version to set."
        elif busy:
            error = "Wait for the running task to finish: a build may be changing the version."
        else:
            try:
                version = android_version.write(Path(project["path"]), int(code.strip()), name.strip(),
                                                _gradle_dir(project))
            except ValueError as exc:      # int() or VersionError
                error = (str(exc) if isinstance(exc, android_version.VersionError)
                         else "versionCode must be a whole number.")
    context = {"project": project, "android_version": version, "version_error": error,
               "version_saved": not error}
    return core.templates.TemplateResponse(request, "_android_version.html", context)


@router.post("/projects/{project_id}/android/wrapper", response_class=HTMLResponse)
def add_gradle_wrapper(project_id: int) -> Response:
    """T1: put the standard Gradle wrapper where the Android app is, so its
    build buttons work. Free, no agent; only while the Build menu offers it,
    never over a file, never while a run or plan is going."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    tool = core.tools.get("android_build")
    folder = Path(project["path"])
    with core.admission, closing(connect(core.settings.db_path)) as conn:
        core.still_there(conn, project)
        if core.busy(conn, project_id):
            return HTMLResponse(escape(core.BUSY_ERROR))
        gradle_dir = launch.android_dir(folder)       # checked here, in the lock, just before writing
        if (gradle_dir is None or not hasattr(tool, "gradle_version")
                or launch.ADD_WRAPPER not in {c.key for c in _play_choices(project)}):
            return HTMLResponse("The Gradle wrapper can't be added here.")
        try:
            android_build.add_wrapper(folder, gradle_dir,
                                      android_build.gradle_for(folder / gradle_dir, tool.gradle_version))
        except (ParamError, OSError) as exc:
            return HTMLResponse(escape(f"Not added: {exc}"))
        scan_project(conn, project_id, folder)
    return Response(headers={"HX-Refresh": "true"})


@router.post("/projects/{project_id}/launch", response_class=HTMLResponse)
def launch_game(background: BackgroundTasks, project_id: int, key: str = Form("")) -> Response:
    """Start what the Play menu offers (v0.4 L2): Godot, its editor, or a
    build, detached; an Android build is a tool task, and the page goes to
    its run. Only a choice the menu offers for this folder, without a
    problem, runs."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    folder = Path(project["path"])
    offered = {c.key: c for c in _play_choices(project) if not c.problem}
    task = launch.build_task(key, launch.android_dir(folder) or launch.ANDROID_DIR) if key in offered else None
    if key == launch.WINDOWS_BUILD and key in offered:
        task = launch.windows_task(windows_build.kind_of(folder) or "")
    if task is not None:
        run_id, plan = engine._start_task(background, project, task)
        if run_id is None:
            return HTMLResponse(f'<span class="error" role="alert">{escape(plan["error"])}</span>')
        return Response(headers={"HX-Redirect": f"/runs/{run_id}"})
    args = launch.command(folder, key, launch.godot_program(core.CAPABILITIES_FILE)) if key in offered else None
    if args is None:
        return HTMLResponse('<span class="error" role="alert">That can&#39;t be started now.</span>')
    try:
        launch.start(args, folder)
    except OSError as exc:
        return HTMLResponse(f'<span class="error" role="alert">Could not start it: {escape(str(exc))}</span>')
    return HTMLResponse(f'<span class="muted">Started: {escape(offered[key].label)}. '
                        'It opens in its own window.</span>')


@router.get("/projects/{project_id}/play/{rel:path}")
def play_game(project_id: int, rel: str = "") -> FileResponse:
    """The project's web game over localhost (v0.4 W3): only files inside
    the project folder, never .git or runs/. Not cached, so a run's
    changes show on reload."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    path = play.play_file(Path(project["path"]), rel)
    if path is None:
        raise HTTPException(status_code=404, detail="No such file in the game")
    return FileResponse(path, media_type=play.media_type(path), headers={"Cache-Control": "no-store"})


@router.get("/projects/{project_id}/printer", response_class=HTMLResponse)
def printer_status(request: Request, project_id: int) -> HTMLResponse:
    """The printer's live state for the project page (read-only, polled)."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    if not _has_printer(project):
        raise HTTPException(status_code=404)
    context = {"project": project, "printer": core.tools["printer"].status()}
    return core.templates.TemplateResponse(request, "_printer.html", context)


@router.post("/projects/{project_id}/agent-tools", response_class=HTMLResponse)
def set_agent_tools(request: Request, project_id: int, on: str = Form("")) -> HTMLResponse:
    """Turn Agent tools (the hub's MCP server) on or off for a project."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    folder = Path(project["path"])
    error = None
    try:
        if not folder.is_dir():
            raise ValueError(f"The project folder is missing: {folder}")
        (mcp_config.enable if on == "1" else mcp_config.disable)(folder)
    except (OSError, ValueError) as exc:
        error = str(exc)
    context = {"project": project, **_agent_tools_context(project), "agent_tools_error": error}
    return core.templates.TemplateResponse(request, "_agent_tools.html", context)


def _has_printer(project) -> bool:
    """A project whose type lists the printer, and the printer tool exists."""
    return "printer" in core.tools and "printer" in (load_types(core.TYPES_DIR).get(project["type"], {}).get("tools") or [])


def _agent_tools_context(project) -> dict:
    """The Agent tools panel: on or off, and which tools each agent gets."""
    names = [name for name, tool in core.tools.items() if not getattr(tool, "hub_only", False)]
    drivers = {name: engine._drivers(project, name) for name in names}
    per_agent = {agent: [name for name in names if agent in drivers[name]]
                 for agent in core.adapters if mcp_config.agent_args(agent, Path(project["path"]))}
    return {"agent_tools_on": engine._agent_tools_on(Path(project["path"])),
            "agent_tools": per_agent, "agent_tools_error": None}
