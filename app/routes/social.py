"""A social project's routes (social pipeline SP1-SP8, S3): the content board,
trend briefs, scripts, the weekly timeline, results, create and preview, and
the schedule run."""

import contextlib
import copy
import dataclasses
import tempfile
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter
from fastapi import BackgroundTasks, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from app import core
from app import events
from app import gdrive, publish_record, social_calendar, social_content, social_create, social_post, social_results, social_slots, social_scripts, social_trends, social_schedule
from app import stopping, watch
from app.adapters import run_timeout_s
from app.adapters.base import RunResult
from app.db import connect
from app.log import log
from app.projects import get_project
from app.runs import add_note, commit_paths, create_task, execute_run, fail_run, get_run, RunError, start_run

router = APIRouter()


# --- Publish panel (social projects, S3 step M3, Dan 2026-12-02) ----------------

SOCIAL_TYPE = "social"
SCHEDULE_STOPPED = "# Schedule run\n\nStopped before Metricool: the media could not be shared.\n"
SCHEDULE_CHANGED = "# Schedule run\n\nStopped before Metricool: the files changed after the click.\n"


# --- Content board (social projects, social pipeline SP1, Dan 2026-12-17) -------


_board_lock = threading.Lock()     # one board move at a time: read, check, write


def _in_metricool(card, busy: bool) -> bool:
    """In Metricool, or maybe on its way (approved while the project has a run
    going): dropping it here would leave it queued there, so the board won't.
    An approval whose run ended with nothing made (Drive failed first) doesn't block."""
    state = publish_record.state(card.folder)
    return bool(state["posts"] or (state["approvals"] and busy))


def page_context(project) -> dict:
    """What a social project's page adds: its post packages and Content board.
    The project page asks here, so it never imports the social files (RV18)."""
    return {"posts": [publish_record.row(p) for p in social_post.find(Path(project["path"]))],
            **_board_context(project)}


def _board_context(project, error: str = "") -> dict:
    """The content board: cards (posts/*/content.yaml) by stage."""
    with closing(connect(core.settings.db_path)) as conn:
        busy = core.busy(conn, project["id"])
    cards = social_content.find(Path(project["path"]))
    return {"board": social_content.columns(cards), "board_count": len(cards), "board_error": error,
            **_trends_context(project), **_calendar_context(project), **_results_context(project),
            "stages": social_content.STAGES, "labels": social_content.LABELS,
            "format_labels": social_content.FORMAT_LABELS, "restore_to": social_content.restore_to,
            "can_drop": lambda card: card.can(social_content.DROPPED) and not _in_metricool(card, busy),
            "script_lines": social_scripts.summary, "script_caption": social_scripts.caption,
            "preview": social_create.preview,
            "approval_changed": lambda card: card.stage == "content_ok" and bool(_content_refusal(card.folder)),
            "slot_choices": _slot_choices(project), "best_times": _best_times(Path(project["path"])),
            "month": social_slots.month(Path(project["path"]), datetime.now(), social_slots.load_limit())}


def _content_refusal(folder: Path, files: Path | None = None) -> str:
    """Why Schedule must refuse a post made on the Content board (SP5): not
    approved in the preview, or its media or captions changed since (read
    from `files`, the schedule job's copy, when given). A post package
    without a card (made by hand, M2) is not the board's to refuse."""
    if not (folder / social_content.FILE).is_file():
        return ""
    card = social_content.load(folder)
    if card.stage == social_content.DROPPED:
        return ""                       # Schedule's own dropped check says so
    if card.stage not in ("content_ok", "scheduled"):
        return "Approve it in the preview on the Content board first."
    approval = publish_record.last_content_approval(folder)
    if approval is None or approval.get("hashes") != social_create.content_hashes(files or folder):
        return ("Its media or captions changed since you approved them on the Content board. "
                "Put the approved files back, or drop it and make it again.")
    return ""


def _dropped(folder: Path) -> bool:
    """A post folder whose content.yaml says dropped: Schedule refuses it."""
    return (folder / social_content.FILE).is_file() and social_content.load(folder).stage == social_content.DROPPED




def _board_move(request: Request, project_id: int, name: str, seen: str, to_of, event: str,
                note: str = "", after=None) -> HTMLResponse:
    """_move_card() from a board button; answer with the board."""
    with closing(connect(core.settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    error = _move_card(project, name, seen, to_of, event, note, after)
    context = {"project": project, **_board_context(project, error)}
    return core.templates.TemplateResponse(request, "_board.html", context)


def _move_card(project, name: str, seen: str, to_of, event: str, note: str = "", after=None) -> str:
    """Move one card (to_of(card) gives the stage) if it is still as Dan saw it
    (`seen` is its revision). Why not, or "". Shared by the board and the
    phone bot (SP8)."""
    with core.admission, _board_lock:      # the same locks as Schedule, in the same order
        with closing(connect(core.settings.db_path)) as conn:
            core.still_there(conn, project)
            busy = core.busy(conn, project["id"])
        card = next((c for c in social_content.find(Path(project["path"])) if c.name == name), None)
        if card is None:
            raise HTTPException(status_code=404, detail="No such content")
        error = ""
        if card.revision != seen:
            to = ""
            error = f"{name} changed since this page was opened; here is the board as it is now."
        else:
            try:
                to = to_of(card)
            except _Refuse as exc:
                to, error = "", str(exc)
        if error:
            pass
        elif to == social_content.DROPPED and _in_metricool(card, busy):
            error = f"{name} is in Metricool or being sent there; delete it there first."
        else:
            try:
                social_content.save(social_content.move(card, to, event, note=note))
                if after:
                    error = after(social_content.load(card.folder)) or ""
            except (social_content.ContentError, OSError) as exc:
                error = str(exc)
    return error


def _trends_context(project) -> dict:
    """The newest trend brief (shown on the board) and what the project posts about."""
    folder = Path(project["path"])
    found = social_trends.briefs(folder)
    try:
        text = found[0].read_text(encoding="utf-8") if found else ""
    except (OSError, ValueError):
        text = "(this brief can't be read)"
    return {"trend_brief": found[0].relative_to(folder).as_posix() if found else "",
            "trend_text": text, "trend_count": len(found), "niche": social_trends.niche(folder)}


@router.post("/projects/{project_id}/trends", response_class=HTMLResponse)
def start_trend_brief(request: Request, background: BackgroundTasks, project_id: int) -> Response:
    """Trend brief: an agent reads Dan's Metricool results and the web (read
    only) and the hub writes its answer to notes/trends/ (SP2)."""
    with closing(connect(core.settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    config, today = social_trends.load_config(), datetime.now().date()
    return _start_social_run(request, background, project, *_trends_start(config, today),
                             _trends_run, project["name"], today, config)


def _trends_start(config, today) -> tuple:
    """agent, model, title, description and check for a trend brief run."""
    def check() -> str:
        return "" if config.brand_id else "Set brand_id in config/metricool.yaml first."
    return (config.agent, config.trends_model, f"Trend brief {social_trends.week(today)}",
            "Read Metricool results and this week's trends; write the trend brief.", check)


def _trends_run(run_id: int, project_id: int, folder: Path, name: str, today, config,
                then_scripts_for: str = "") -> None:
    """The background job: the read-only agent run, then the brief from its answer.
    The project stays claimed from the start until the brief is committed, so no
    other run, Git action or removal can start in between (the run itself is
    marked finished before the brief is saved)."""
    with _holding(project_id):
        adapter = copy.copy(core.adapters[config.agent])
        adapter.run_timeout_s = run_timeout_s(config.agent, core.CAPABILITIES_FILE)
        adapter.model = config.trends_model
        adapter.env = social_schedule.WAIT_FOR_CONNECTOR
        adapter.run_args = config.run_args(social_trends.inherited_grants(social_trends.settings_files(folder)))
        note = f"trend brief: {config.agent} with only {', '.join(config.tool_names())}"
        try:
            results = social_results.summary(folder)
        except Exception as exc:                # the brief is still worth having without them
            results, note = "", f"{note}; the posts' own results could not be read: {exc}"
        text = social_trends.brief(name, social_trends.niche(folder), today, config, results)
        execute_run(core.settings.db_path, run_id, adapter, text, folder, note)
        with closing(connect(core.settings.db_path)) as conn:
            run = get_run(conn, run_id)
            found = social_trends.extract(run["stdout"] or "") if run["exit_code"] == 0 else ""
            saved = None
            if found and folder.is_dir():
                try:
                    path = social_trends.save(folder, found, today)
                    saved = path
                    commit_paths(folder, [path], f"hub: trend brief {path.stem} (run {run_id})")
                except (OSError, RunError) as exc:
                    add_note(conn, run_id, f"hub: the trend brief was not saved or committed: {exc}")
            elif run["exit_code"] == 0:
                add_note(conn, run_id, "hub: no brief between TRENDS-START and TRENDS-END, so nothing was saved")
    core.rescan(project_id, folder)
    if then_scripts_for and saved and not stopping.asked(run_id):
        _chain_scripts(project_id, then_scripts_for, folder, run_id, saved)


# --- Scripts (social pipeline SP3, Dan 2026-12-17) ----------------------------------


@contextlib.contextmanager
def _holding(project_id: int):
    """Hold the project (_claimed) for a social run's job: from its start until
    the hub has written and committed what the run made, since the run itself
    is marked finished before that."""
    with core.admission:
        core.claimed.add(project_id)        # the run is in progress, so nothing else holds it
    try:
        yield
    finally:
        with core.admission:
            core.claimed.discard(project_id)


def _announce_card(project_id: int, folder: Path, name: str, problem: str = "") -> None:
    """SP8: a `card_ready` event (app/events.py) for a script or made content
    that waits for Dan's OK. `problem`: why what he asked for last wasn't
    done. Call it once the project is free again, so an answer can start a run.
    Read twice until both are the same, so the text always fits its hashes."""
    try:
        data = _card_data(project_id, folder, name)
        for _ in range(3):
            again = _card_data(project_id, folder, name)
            if again == data:
                break
            data = again
        else:
            log.warning(f"no message for {name}: it keeps changing")
            return
    except (OSError, ValueError) as exc:        # the card is on the board either way
        log.warning(f"no message for {name}: {exc}")
        return
    if data is not None:
        events.emit("card_ready", **data, problem=problem)


def _card_data(project_id: int, folder: Path, name: str) -> dict | None:
    """What a `card_ready` event says about a card, or None if it doesn't wait for an OK."""
    with closing(connect(core.settings.db_path)) as conn:
        project = get_project(conn, project_id)
    card = next((c for c in social_content.find(folder) if c.name == name), None)
    if (project is None or Path(project["path"]) != folder or card is None or card.problems
            or card.stage not in ("script", "created")):
        return None
    data = {"project_id": project_id, "project_uid": project["uid"], "project_name": project["name"],
            "card": name, "title": card.title or name, "stage": card.stage, "seen": card.revision,
            "format": social_content.FORMAT_LABELS.get(card.format, card.format), "folder": card.folder}
    if card.stage == "script":
        text = social_scripts.caption(card.folder)
        return data | {"lines": social_scripts.summary(card.folder, card.format),
                       "captions": [("", text)] if text else []}
    shown = social_create.preview(card.folder)
    if not shown["ready"]:
        return None
    package = social_post.load(card.folder)
    when = social_post.zoned_time(package) or social_post.publish_time(package)
    stale = ["The script changed since this was made: make it again first."] if shown["stale"] else []
    captions: dict[str, list[str]] = {}         # text -> the networks that use it
    for network in shown["networks"]:
        captions.setdefault(package.caption(network), []).append(network)
    hashes = social_create.content_hashes(card.folder)
    return data | {"media": [m["file"] for m in shown["media"]], "cover": shown["cover"],
                   "captions": [(", ".join(names), text) for text, names in captions.items()],
                   "tiktok_title": shown["tiktok_title"], "networks": shown["networks"],
                   "hashes": hashes, "digest": social_create.digest(hashes),
                   "time": f"{when:%a %d %b %H:%M}" if when else "", "fix": stale + shown["problems"]}


def _social_project(conn, project_id: int):
    project = core.project_or_404(conn, project_id)
    if project["type"] != SOCIAL_TYPE:
        raise HTTPException(status_code=404, detail="Not a social project")
    return project


def _admit_social(project, agent: str, model: str, title: str, description: str, check) -> tuple[int | None, str]:
    """Create a hub-only social run, or say why not: the agent isn't Claude Code
    or is out, the project is busy, or check() names a problem; all under
    admission. Returns (run id, "") or (None, the reason)."""
    if agent != "claude_code":
        error = f"Only claude_code can run this (its tool limits are Claude Code flags); {agent} is set in config."
    else:
        error = "" if agent in core.adapters and core.health.get(agent, False) else f"{agent} isn't available right now."
    with core.admission, closing(connect(core.settings.db_path)) as conn:
        if watch.is_watch_only(get_project(conn, project["id"])):
            error = core.WATCH_ONLY_ERROR            # the timer doesn't pass through watch.Guard
        if not error and core.busy(conn, project["id"]):
            error = core.BUSY_ERROR
        error = error or check()
        if error:
            return None, error
        core.still_there(conn, project)
        task_id = create_task(conn, project["id"], title, description, "docs", agent)
        return start_run(conn, task_id, agent, model), ""


def _start_social_run(request: Request, background: BackgroundTasks, project, agent: str, model: str,
                      title: str, description: str, check, job, *args) -> Response:
    """A social run from a button: the board redrawn with the reason, or the run page."""
    run_id, error = _admit_social(project, agent, model, title, description, check)
    if error:
        context = {"project": project, **_board_context(project, error)}
        return core.templates.TemplateResponse(request, "_board.html", context)
    background.add_task(job, run_id, project["id"], Path(project["path"]), *args)
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _script_adapter(config, folder: Path):
    adapter = copy.copy(core.adapters[config.agent])
    adapter.run_timeout_s = run_timeout_s(config.agent, core.CAPABILITIES_FILE)
    adapter.model = config.model
    adapter.run_args = config.run_args(social_trends.inherited_grants(social_trends.settings_files(folder)))
    return adapter


def _fail_unstarted(run_id: int, project_id: int, folder: Path, reason: str) -> None:
    """End a social run whose brief could not be made, so the project isn't left busy."""
    with closing(connect(core.settings.db_path)) as conn:
        fail_run(conn, run_id, reason)
    core.rescan(project_id, folder)


@router.post("/projects/{project_id}/scripts", response_class=HTMLResponse)
def start_scripts(request: Request, background: BackgroundTasks, project_id: int) -> Response:
    """Write scripts: new script cards from the newest trend brief (SP3)."""
    with closing(connect(core.settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    start, args = _scripts_start(project)
    return _start_social_run(request, background, project, *start, _scripts_run, *args)


def _scripts_config(folder: Path):
    """config/social.yaml, with the project's calendar count and formats if it has one (SP4)."""
    config = social_scripts.load_config()
    calendar = social_calendar.load(folder)
    if (folder / social_calendar.FILE).exists() and not calendar.problems:
        config.count, config.formats = calendar.count, list(calendar.formats)
    return config


def _scripts_start(project, brief: Path | None = None) -> tuple[tuple, tuple]:
    """(agent, model, title, description, check) and the job's arguments for a
    script run: from `brief`, or else the newest trend brief."""
    folder = Path(project["path"])
    config = _scripts_config(folder)
    found = [brief] if brief is not None else social_trends.briefs(folder)

    def check() -> str:
        return "" if found else "Make a trend brief first: the scripts are written from it."
    title = f"Scripts from {found[0].stem}" if found else "Scripts"
    start = (config.agent, config.model, title, f"Write {config.count} new scripts from the newest trend brief.", check)
    return start, (project["name"], found[0] if found else None, config)


def _chain_scripts(project_id: int, uid: str, folder: Path, trend_run_id: int, brief: Path) -> None:
    """After a timed trend brief: the week's script run from that brief, in this
    thread. Only for the same project (its uid and folder, not just its id: an
    id can be reused after a removal) with its timeline still on. If it can't
    start (another run got there first...), the trend run's page says why."""
    with closing(connect(core.settings.db_path)) as conn:
        project = conn.execute("SELECT * FROM projects WHERE id = ? AND uid = ?", (project_id, uid)).fetchone()
    if project is None or Path(project["path"]) != folder:
        return
    if not brief.is_file():
        with closing(connect(core.settings.db_path)) as conn:
            add_note(conn, trend_run_id, f"hub: the week's scripts did not start: {brief.name} is gone")
        return
    with _calendar_lock:                        # a timeline saved as off meanwhile is respected
        if not social_calendar.load(folder).on:
            return
        start, args = _scripts_start(project, brief)
        run_id, error = _admit_social(project, *start)
    if error:
        with closing(connect(core.settings.db_path)) as conn:
            add_note(conn, trend_run_id, f"hub: the week's scripts did not start: {error}")
        return
    _scripts_run(run_id, project_id, Path(project["path"]), *args)


def _scripts_run(run_id: int, project_id: int, folder: Path, name: str, brief_path: Path, config) -> None:
    """The background job: the no-tools run, then one script card per good item."""
    with _holding(project_id):
        try:
            cards = social_content.find(folder)
            brief_rel = brief_path.relative_to(folder).as_posix()
            text = social_scripts.brief(name, social_trends.niche(folder), brief_rel,
                                        brief_path.read_text(encoding="utf-8", errors="replace"),
                                        config.count, config.formats,
                                        [c.title or c.name for c in cards][:20], social_scripts.dropped_notes(cards))
            adapter = _script_adapter(config, folder)
        except Exception as exc:                # whatever it is, never leave the run open
            _fail_unstarted(run_id, project_id, folder, f"the scripts brief could not be made: {exc}")
            return
        made = []
        execute_run(core.settings.db_path, run_id, adapter, text, folder, f"scripts: {config.agent} with no tools")
        with closing(connect(core.settings.db_path)) as conn:
            run = get_run(conn, run_id)
            if run["exit_code"] != 0 or not folder.is_dir():
                return
            drafts, problems = social_scripts.parse(run["stdout"] or "")
            drafts, refused = social_scripts.accept(drafts, config.count, config.formats)
            problems += refused
            for draft in drafts:
                try:
                    made.append(social_scripts.write_new(folder, draft, datetime.now().date(), brief_rel, run_id))
                except (OSError, ValueError, social_content.ContentError) as exc:
                    problems.append(f"{draft.title}: not written: {exc}")
            try:
                if made:
                    commit_paths(folder, made, f"hub: {len(made)} new scripts (run {run_id})")
            except RunError as exc:
                problems.append(f"the new scripts were written but not committed: {exc}")
            for problem in problems:
                add_note(conn, run_id, f"hub: {problem}")
    core.rescan(project_id, folder)
    for card_folder in made:                    # SP8: one message per script
        _announce_card(project_id, folder, card_folder.name)


# --- The weekly timeline (social pipeline SP4, Dan 2026-12-17) ----------------------

_calendar_errors: dict[str, str] = {}      # project uid -> why the timer couldn't start this week's runs
_calendar_lock = threading.Lock()          # a timed start and a timeline save, never both at once


def _calendar_state_file() -> Path:
    return core.settings.db_path.parent / "social_calendar.json"


def _calendar_tick(now: datetime, start=None) -> list[int]:
    """Start this week's trend brief (then scripts) for each social project
    whose calendar is due. `start(job, *args)` runs the job (a thread by
    default; tests run it in place). Returns the trend run ids started.
    One project's failure is shown on its board and never stops the others."""
    start = start or (lambda job, *args: threading.Thread(target=job, args=args, daemon=True).start())
    with closing(connect(core.settings.db_path)) as conn:
        projects = conn.execute("SELECT * FROM projects WHERE type = ? AND watch_only = 0", (SOCIAL_TYPE,)).fetchall()
    started = []
    for project in projects:
        try:
            # Results first (SP7): the week's trend brief reads them. The weekly
            # runs then start on a later tick, when the project is free.
            run_id = _results_tick(project, now, start)
            if run_id is None:
                run_id = _calendar_start(project, now, start)
        except Exception as exc:
            _calendar_errors[project["uid"]] = f"the timer failed: {exc}"
            continue
        if run_id is not None:
            started.append(run_id)
    return started


def _calendar_start(project, now: datetime, start) -> int | None:
    """One project's turn of the tick. Under _calendar_lock (a timeline saved
    as off can't slip in between) the state and calendar are read again, the
    run admitted and the week recorded; if the job then can't start, the run
    is closed and the week's record put back, so the next minute tries again."""
    folder, uid, path = Path(project["path"]), project["uid"], _calendar_state_file()
    if not folder.is_dir():
        return None
    with _calendar_lock:
        try:
            state = social_calendar.read_state(path)
        except social_calendar.StateError as exc:
            _calendar_errors[uid] = str(exc)
            return None
        before = state.get(uid, "")
        if not social_calendar.due(social_calendar.load(folder), now, before):
            return None
        config = social_trends.load_config()
        run_id, error = _admit_social(project, *_trends_start(config, now.date()))
        if error:
            _calendar_errors[uid] = error        # tried again next minute
            return None
        try:
            social_calendar.mark_started(path, uid, social_calendar.week(now))
        except Exception as exc:           # nothing ran: close the run, the week stays open
            return _calendar_not_started(run_id, uid, exc)
    # Outside the lock: the job takes it again before the week's scripts.
    try:
        start(_trends_run, run_id, project["id"], folder, project["name"], now.date(), config, uid)
    except Exception as exc:               # nothing ran: close the run, put the week back
        with _calendar_lock:
            try:
                social_calendar.mark_started(path, uid, before)
            except OSError:
                pass
        return _calendar_not_started(run_id, uid, exc)
    _calendar_errors.pop(uid, None)
    return run_id


# --- Results back in (social pipeline SP7, Dan 2026-12-18) ---------------------------

_results_errors: dict[str, str] = {}       # project uid -> why the timer couldn't read results


def _results_tick(project, now: datetime, start) -> int | None:
    """Read the results that have come due, if the project's timeline is on.
    A project that is only busy is tried again next minute without a word."""
    folder, uid = Path(project["path"]), project["uid"]
    if not folder.is_dir():
        return None
    try:
        with _calendar_lock:                    # a timeline saved as off meanwhile is respected
            calendar = social_calendar.load(folder)
            if not calendar.on or calendar.problems or not social_results.due(folder, now):
                _results_errors.pop(uid, None)
                return None
            run_id, error, job = _results_admit(project, now, again=False)
        if not error:
            error = _results_launch(run_id, job, start)
    except Exception as exc:                    # never in the way of the weekly runs
        run_id, error = None, f"the timer failed: {exc}"
    if error:
        if error != core.BUSY_ERROR:
            _results_errors[uid] = error
        return None
    _results_errors.pop(uid, None)
    return run_id


def _results_admit(project, now: datetime, again: bool) -> tuple[int | None, str, tuple]:
    """Admit a results run and mark its checks as started: (run id, "", the
    job's arguments) or (None, why not, ())."""
    folder, config = Path(project["path"]), social_results.load_config()
    wanted: list = []
    ready: list = []                            # the adapter and its brief, made before anything is marked

    def check() -> str:                         # under admission: nothing else is writing the posts
        if not config.brand_id:
            return "Set brand_id in config/metricool.yaml first."
        try:
            wanted[:] = social_results.due(folder, now, again)
            if not wanted:
                return "No post has results to read now."
            ready[:] = [_results_adapter(config, folder), social_results.brief(wanted, config)]
        except Exception as exc:
            return f"The results check could not be prepared: {exc}"
        return ""
    run_id, error = _admit_social(project, config.agent, config.results_model, f"Results check {now:%Y-%m-%d}",
                                  "Read the numbers of posts that went out 2 or 7 days ago from Metricool.", check)
    if error:
        return None, error, ()
    try:
        social_results.mark_started(wanted, run_id, now)
    except Exception as exc:                    # nothing ran: close the run
        error = f"the check could not be noted on the posts: {exc}"
        with closing(connect(core.settings.db_path)) as conn:
            fail_run(conn, run_id, error)
        return None, error, ()
    note = f"results: {config.agent} with only {', '.join(config.tool_names())}"
    return run_id, "", (run_id, project["id"], folder, wanted, *ready, note, now)


def _results_adapter(config, folder: Path):
    adapter = copy.copy(core.adapters[config.agent])
    adapter.run_timeout_s = run_timeout_s(config.agent, core.CAPABILITIES_FILE)
    adapter.model = config.results_model
    adapter.env = social_schedule.WAIT_FOR_CONNECTOR
    adapter.run_args = config.run_args(social_trends.inherited_grants(social_trends.settings_files(folder)))
    return adapter


def _results_launch(run_id: int, job: tuple, start) -> str:
    """Start the job; if it can't, take the marks back and close the run. "" or why not."""
    try:
        start(_results_run, *job)
        return ""
    except Exception as exc:
        social_results.unmark(job[3], run_id)
        error = f"it could not start: {exc}"
        with closing(connect(core.settings.db_path)) as conn:
            fail_run(conn, run_id, error)
        return error


def _results_run(run_id: int, project_id: int, folder: Path, wanted: list, adapter, text: str, note: str,
                 now: datetime) -> None:
    """The background job: the read-only run, then the numbers that check out
    into each post. A bad answer changes nothing in results.md."""
    with _holding(project_id):
        execute_run(core.settings.db_path, run_id, adapter, text, folder, note)
        with closing(connect(core.settings.db_path)) as conn:
            run = get_run(conn, run_id)
            if run["exit_code"] != 0 or not folder.is_dir():
                return
            answer = social_results.extract(run["stdout"] or "")
            if not answer:
                add_note(conn, run_id, "hub: no results between RESULTS-START and RESULTS-END, so nothing was saved")
                return
            found, problems = social_results.parse(answer, wanted)
            changed: list[Path] = []
            for want in wanted:
                try:
                    with _board_lock:
                        changed += _results_save(want, found.get(want.name, []), run_id, now)
                except (OSError, ValueError) as exc:
                    problems.append(f"{want.name}: not saved: {exc}")
            try:
                commit_paths(folder, changed, f"hub: results of {len(wanted)} post(s) (run {run_id})")
            except (OSError, RunError) as exc:
                problems.append(f"the results were written but not committed: {exc}")
            for problem in problems:
                add_note(conn, run_id, f"hub: {problem}")
    core.rescan(project_id, folder)


def _results_save(want, rows: list[dict], run_id: int, now: datetime) -> list[Path]:
    """One post's rows, under _board_lock. Numbers prove it went out, so its
    card moves to Published. Returns the files to commit."""
    has_card = (want.folder / social_content.FILE).is_file()

    def publish(has_numbers: bool) -> None:
        card = social_content.load(want.folder) if has_numbers and has_card else None
        if card is None or card.problems or card.stage not in ("content_ok", "scheduled"):
            return
        if card.stage == "content_ok":
            if not _all_sent(social_post.load(want.folder)):
                return                          # Schedule can still send the rest
            social_content.move(card, "scheduled", "scheduled")     # sent before the hub moved cards itself
        social_content.save(social_content.move(card, "published", "published", run=run_id,
                                                note="Metricool has its numbers"))
    social_results.record(want, rows, run_id, now, then=publish)
    return [want.folder / name for name in (publish_record.STATE_FILE, social_results.FILE)
            + ((social_content.FILE,) if has_card else ())]


def _results_context(project) -> dict:
    try:
        waiting = len(social_results.due(Path(project["path"]), datetime.now(), again=True))
    except (OSError, ValueError):               # a post that can't be read: the timer's error says so
        waiting = 0
    return {"results_waiting": waiting, "results_of": social_results.shown,
            "results_error": _results_errors.get(project["uid"], "")}


@router.post("/projects/{project_id}/results", response_class=HTMLResponse)
def read_results(request: Request, background: BackgroundTasks, project_id: int) -> Response:
    """Read results by hand: also the checks that came back without all their numbers."""
    with closing(connect(core.settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    run_id, error, job = _results_admit(project, datetime.now(), again=True)
    if error:
        context = {"project": project, **_board_context(project, error)}
        return core.templates.TemplateResponse(request, "_board.html", context)
    background.add_task(_results_run, *job)
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _calendar_not_started(run_id: int, uid: str, exc: Exception) -> None:
    with closing(connect(core.settings.db_path)) as conn:
        fail_run(conn, run_id, f"the timer could not start it: {exc}")
    _calendar_errors[uid] = f"the timer could not start it: {exc}"
    return None


def _calendar_loop(stop: threading.Event) -> None:
    """Once a minute, in the laptop's local time, while the hub runs."""
    while not stop.wait(60):
        try:
            _calendar_tick(datetime.now())
        except Exception:                       # never let the timer die
            log.exception("the calendar check failed")


def _calendar_context(project) -> dict:
    folder = Path(project["path"])
    calendar = social_calendar.load(folder)
    try:
        last = social_calendar.read_state(_calendar_state_file()).get(project["uid"], "")
    except social_calendar.StateError as exc:
        last = ""
        _calendar_errors[project["uid"]] = str(exc)
    now = datetime.now()
    upcoming = social_calendar.next_moment(calendar, now, last)
    if social_calendar.due(calendar, now, last):
        upcoming_text = "within a minute (this week hasn't started yet)"
    else:
        upcoming_text = upcoming.strftime("%a %d %b %H:%M") if upcoming else ""
    return {"calendar": calendar, "calendar_days": social_calendar.DAYS, "calendar_last": last,
            "calendar_next": upcoming_text,
            "calendar_error": _calendar_errors.get(project["uid"], "")}


@router.post("/projects/{project_id}/calendar", response_class=HTMLResponse)
async def save_calendar(request: Request, project_id: int) -> HTMLResponse:
    """The board's timeline form: save calendar.yaml, answer with the board."""
    with closing(connect(core.settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    form = await request.form()
    count = str(form.get("count") or "").strip()
    try:
        count = int(count) if count.isascii() and count.isdigit() else count
    except ValueError:
        pass                                    # check() names it
    data = {"on": form.get("on") == "on", "day": str(form.get("day") or ""), "time": str(form.get("time") or ""),
            "count": count,
            "formats": [str(f) for f in form.getlist("formats")],
            "slots": social_calendar.parse_slots(str(form.get("slots") or ""))}
    error = ""
    try:
        with _calendar_lock:
            social_calendar.save(Path(project["path"]), social_calendar.check(data))
    except social_calendar.CalendarError as exc:
        error = f"Timeline not saved: {exc}"
    except OSError as exc:
        error = f"Timeline not saved: {exc}"
    context = {"project": project, **_board_context(project, error)}
    return core.templates.TemplateResponse(request, "_board.html", context)


@router.post("/projects/{project_id}/content/{name}/approve", response_class=HTMLResponse)
def approve_script(request: Request, project_id: int, name: str, seen: str = Form("")) -> HTMLResponse:
    """Approve a script: it moves on to Script approved, where Create makes it."""
    return _board_move(request, project_id, name, seen,
                       lambda c: "script_ok" if c.stage == "script" else "(not a script)", "approved")


@router.post("/projects/{project_id}/content/{name}/changes", response_class=HTMLResponse)
def ask_for_changes(request: Request, background: BackgroundTasks, project_id: int, name: str,
                    seen: str = Form(""), note: str = Form("")) -> Response:
    """Ask for changes: the script is written again with Dan's note (SP3). For
    made content (SP5) it is then made again from the new script."""
    with closing(connect(core.settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    start, args = _changes_start(project, name, seen, note)
    return _start_social_run(request, background, project, *start, _rewrite_run, *args)


def _changes_start(project, name: str, seen: str, note: str, media: str = "") -> tuple[tuple, tuple]:
    """(agent, model, title, description, check) and the job's arguments for a
    rewrite with Dan's note: from the board or the phone bot (SP8), which
    passes `media`, the digest of the made files its message showed."""
    config = social_scripts.load_config()
    note = note.strip()[:2000]

    def check() -> str:
        card = next((c for c in social_content.find(Path(project["path"])) if c.name == name), None)
        if card is None:
            return f"{name} is gone."
        if card.revision != seen:
            return f"{name} changed since this page was opened; here is the board as it is now."
        if card.stage not in ("script", "created"):
            return f"{name} is not waiting for your OK."
        if media and social_create.digest(social_create.content_hashes(card.folder)) != media:
            return f"{name}'s files changed since this page was opened."
        return "" if note else "Say what to change."
    start = (config.agent, config.model, f"Rewrite script {name}", f"Write script {name} again: {note}", check)
    return start, (name, seen, note, config)


def _rewrite_run(run_id: int, project_id: int, folder: Path, name: str, seen: str, note: str, config) -> None:
    """The background job: _rewrite_job(), then made content is made again
    (_chain_create); else the new script, or the old one with why it wasn't
    rewritten, is announced (SP8)."""
    remake, problem = _rewrite_job(run_id, project_id, folder, name, seen, note, config)
    if remake is not None:
        _chain_create(project_id, folder, name, run_id, remake)
    else:
        _announce_card(project_id, folder, name, problem)


def _rewrite_job(run_id: int, project_id: int, folder: Path, name: str, seen: str, note: str,
                 config) -> tuple[str | None, str]:
    """The no-tools run, then the card's files replaced, if the card is still
    as it was when Dan asked. (for made content, the changed line ids: a
    video only remakes their takes; what went wrong)."""
    remake = None
    with _holding(project_id):
        try:
            card = social_content.load(folder / "posts" / name)
            text = social_scripts.change_brief(card, note)
            adapter = _script_adapter(config, folder)
        except Exception as exc:                # whatever it is, never leave the run open
            _fail_unstarted(run_id, project_id, folder, f"the change brief could not be made: {exc}")
            return None, f"the change brief could not be made: {exc}"
        execute_run(core.settings.db_path, run_id, adapter, text, folder, f"rewrite: {config.agent} with no tools")
        with closing(connect(core.settings.db_path)) as conn:
            run = get_run(conn, run_id)
            if run["exit_code"] != 0 or not folder.is_dir():
                return None, f"the rewrite failed (run {run_id})"
            drafts, problems = social_scripts.parse(run["stdout"] or "")
            drafts, refused = social_scripts.accept(drafts, 1, [card.format])
            problems += refused
            with _board_lock:          # no Approve or Drop between the check and the write
                card = next((c for c in social_content.find(folder) if c.name == name), None)
                if card is None or card.revision != seen or card.stage not in ("script", "created"):
                    problems = [f"{name} changed while this ran, so it was left as it is"]
                elif drafts:
                    try:
                        before = (card.folder / "script.yaml").read_text(encoding="utf-8") \
                            if card.format == "dan_video" else ""
                        written = social_scripts.rewrite(card, drafts[0], note, run_id)
                        commit_paths(folder, written, f"hub: rewrote script {name} (run {run_id})")
                        if card.stage == "created":
                            after = (card.folder / "script.yaml").read_text(encoding="utf-8") \
                                if card.format == "dan_video" else ""
                            remake = ",".join(social_create.changed_lines(before, after))
                    except (OSError, RunError, ValueError, social_content.ContentError) as exc:
                        problems.append(f"the script was not rewritten or committed: {exc}")
            for problem in problems:
                add_note(conn, run_id, f"hub: {problem}")
    core.rescan(project_id, folder)
    return remake, "; ".join(problems)


# --- Create and preview (SP5) ----------------------------------------------------

CREATE_AGENT = "social_create"
CREATE_TOOLS = {"dan_video": ("dan_voice", "dan_video"), "carousel": ("comfyui",)}


def _create_check(project, name: str, seen: str, stages: tuple[str, ...]):
    """check() for a Create run: the card is still as seen, at one of these
    stages, and the tools its format needs are up."""
    def check() -> str:
        card = next((c for c in social_content.find(Path(project["path"])) if c.name == name), None)
        if card is None:
            return f"{name} is gone."
        if card.revision != seen:
            return f"{name} changed since this page was opened; here is the board as it is now."
        if card.problems or card.stage not in stages:
            return f"{name} can't be made now (it is {social_content.LABELS.get(card.stage, card.stage)})."
        down = [t for t in CREATE_TOOLS[card.format] if t not in core.tools or not core.tool_health.get(t, False)]
        return f"{', '.join(down)} isn't available right now." if down else ""
    return check


def _admit_create(project, name: str, check) -> tuple[int | None, str]:
    """A Create run (the hub's tools, no agent), or why not."""
    with core.admission, closing(connect(core.settings.db_path)) as conn:
        error = core.BUSY_ERROR if core.busy(conn, project["id"]) else check()
        if error:
            return None, error
        core.still_there(conn, project)
        task_id = create_task(conn, project["id"], f"Make content {name}",
                              f"Make the post for {name} from its approved script.", "other", CREATE_AGENT)
        return start_run(conn, task_id, CREATE_AGENT, ""), ""


@router.post("/projects/{project_id}/content/{name}/create", response_class=HTMLResponse)
def create_content(request: Request, background: BackgroundTasks, project_id: int, name: str,
                   seen: str = Form("")) -> Response:
    """Create: make the post from an approved script (or make it again)."""
    with closing(connect(core.settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    run_id, error = _admit_create(project, name, _create_check(project, name, seen, ("script_ok", "created")))
    if error:
        context = {"project": project, **_board_context(project, error)}
        return core.templates.TemplateResponse(request, "_board.html", context)
    background.add_task(_create_run, run_id, project_id, Path(project["path"]), name, "")
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _chain_create(project_id: int, folder: Path, name: str, rewrite_run_id: int, remake: str) -> None:
    """After a change to made content: make it again, in this thread. If it
    can't start, the rewrite run's page says why."""
    with closing(connect(core.settings.db_path)) as conn:
        project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if project is None or Path(project["path"]) != folder:
        return
    card = next((c for c in social_content.find(folder) if c.name == name), None)
    if card is None:
        return
    run_id, error = _admit_create(project, name, _create_check(project, name, card.revision, ("created",)))
    if error:
        with closing(connect(core.settings.db_path)) as conn:
            add_note(conn, rewrite_run_id, f"hub: the content was not made again: {error}")
        _announce_card(project_id, folder, name, f"the script was rewritten, but not made again: {error}")
        return
    _create_run(run_id, project_id, folder, name, remake)


def _create_run(run_id: int, project_id: int, folder: Path, name: str, remake: str) -> None:
    """The background job: _create_job(), then the made content is announced
    (SP8), or what was made before with why it wasn't made again."""
    _announce_card(project_id, folder, name, _create_job(run_id, project_id, folder, name, remake))


def _create_job(run_id: int, project_id: int, folder: Path, name: str, remake: str) -> str:
    """The Create tool run (recorded like any tool run), then the card moves
    to Created, if it is still where it was. What went wrong, or ""."""
    problem = ""
    with _holding(project_id):
        try:
            card = social_content.load(folder / "posts" / name)
            creator = social_create.Create(lambda tool: core.tool_for_run(tool) if tool in core.tools else None,
                                           social_create.load_config())
            params = f"post={name}" + (f"\nremake={remake}" if remake else "")
        except Exception as exc:                # never leave the run open
            _fail_unstarted(run_id, project_id, folder, f"Create could not start: {exc}")
            return f"Create could not start: {exc}"
        execute_run(core.settings.db_path, run_id, creator, params, folder, f"create: {card.format}")
        with closing(connect(core.settings.db_path)) as conn:
            run = get_run(conn, run_id)
            if run["exit_code"] != 0 or not folder.is_dir():
                return f"making it failed (run {run_id})"
            with _board_lock:
                card = next((c for c in social_content.find(folder) if c.name == name), None)
                if card is None or card.stage not in ("script_ok", "created"):
                    problem = f"{name} moved while this ran, so it stays where it is"
                else:
                    post = card.folder / social_post.FILE
                    before = post.read_text(encoding="utf-8") if post.is_file() and not post.is_symlink() else None
                    try:
                        event = "created" if card.stage == "script_ok" else "made again"
                        note = _first_slot(folder, card)
                        try:
                            social_content.save(social_content.move(card, "created", event,
                                                                    note=f"run {run_id}{note}"))
                        except BaseException:           # the slot isn't kept for a card that didn't move
                            if before is not None:
                                social_content.write_file(card.folder, social_post.FILE, before)
                            raise
                        commit_paths(folder, [card.folder / social_content.FILE, card.folder / social_post.FILE],
                                     f"hub: {name} made (run {run_id})")
                    except (OSError, RunError, social_content.ContentError, social_slots.SlotError) as exc:
                        problem = f"the card was not moved to Created: {exc}"
                if problem:
                    add_note(conn, run_id, f"hub: {problem}")
    core.rescan(project_id, folder)
    return problem


def _first_slot(folder: Path, card) -> str:
    """A post made without a time gets the timeline's next free slot (SP6).
    Returns a note for the card's history ("" if it kept its time or none is free)."""
    if social_post.publish_time(social_post.load(card.folder)) is not None:
        return ""
    now = datetime.now()
    found = social_slots.free(social_calendar.load(folder).slots, now, social_slots.taken(folder, card.name), 1)
    if not found:
        return ", no free slot: set a time"
    social_slots.set_time(card, found[0])
    return f", time {found[0]:%a %d %b %H:%M}"


@router.post("/projects/{project_id}/content/{name}/time", response_class=HTMLResponse)
def set_post_time(request: Request, project_id: int, name: str, seen: str = Form(""),
                  when: str = Form("")) -> HTMLResponse:
    """Set when a made post goes out: a free slot or a typed time (SP6). Not
    once it is in Metricool. The content approval stays: it leaves time out."""
    with closing(connect(core.settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    error = ""
    with core.admission, _board_lock:
        with closing(connect(core.settings.db_path)) as conn:
            busy = core.busy(conn, project_id)
        card = next((c for c in social_content.find(Path(project["path"])) if c.name == name), None)
        if card is None:
            raise HTTPException(status_code=404, detail="No such content")
        if card.revision != seen:
            error = f"{name} changed since this page was opened; here is the board as it is now."
        elif busy:
            error = core.BUSY_ERROR
        elif card.problems or card.stage not in ("created", "content_ok"):
            error = f"{name}'s time can't be set now (it is {social_content.LABELS.get(card.stage, card.stage)})."
        elif publish_record.scheduled(card.folder):
            error = f"{name} is in Metricool; change its time there."
        else:
            try:
                when_at = social_slots.parse(when, datetime.now())
                if when_at in social_slots.taken(Path(project["path"]), name):
                    raise social_slots.SlotError(f"another post already goes out at {when_at:%a %d %b %H:%M}")
                social_slots.apply(card, when_at)
            except (social_slots.SlotError, social_content.ContentError, OSError) as exc:
                error = f"Time not set: {exc}"
    context = {"project": project, **_board_context(project, error)}
    return core.templates.TemplateResponse(request, "_board.html", context)


@router.post("/projects/{project_id}/calendar/best-times", response_class=HTMLResponse)
def use_best_times(request: Request, project_id: int) -> HTMLResponse:
    """Make the newest trend brief's best times the timeline's slots (SP6)."""
    with closing(connect(core.settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    folder, error = Path(project["path"]), ""
    best = _best_times(folder)
    try:
        if not best:
            raise social_calendar.CalendarError("the newest trend brief has no best times")
        with _calendar_lock:
            calendar = social_calendar.load(folder)
            if calendar.problems:
                raise social_calendar.CalendarError(calendar.problems[0])
            data = dataclasses.asdict(calendar)
            data.pop("problems")
            data["slots"] = best
            social_calendar.save(folder, social_calendar.check(data))
    except (social_calendar.CalendarError, OSError) as exc:
        error = f"Slots not changed: {exc}"
    context = {"project": project, **_board_context(project, error)}
    return core.templates.TemplateResponse(request, "_board.html", context)


def _best_times(folder: Path) -> list[str]:
    found = social_trends.briefs(folder)
    try:
        return social_slots.best_times(found[0].read_text(encoding="utf-8")) if found else []
    except (OSError, ValueError):
        return []


def _slot_choices(project):
    """For a card: its time and the timeline's free slots, as (value, label)."""
    folder = Path(project["path"])
    slots, now = social_calendar.load(folder).slots, datetime.now()

    def choices(card) -> list[tuple[str, str]]:
        current = social_post.publish_time(social_post.load(card.folder)) \
            if (card.folder / social_post.FILE).is_file() else None
        found = social_slots.free(slots, now, social_slots.taken(folder, card.name))
        times = ([current] if current else []) + [t for t in found if t != current]
        return [(t.isoformat(timespec="seconds"), f"{social_slots.local(t):%a %d %b %H:%M}") for t in times]
    return choices


@router.post("/projects/{project_id}/content/{name}/approve-content", response_class=HTMLResponse)
def approve_content(request: Request, project_id: int, name: str, seen: str = Form(""),
                    media: str = Form("")) -> HTMLResponse:
    """Approve made content: exactly the media and captions Dan saw."""
    return _board_move(request, project_id, name, seen, _content_ok(project_id, name, media), "content approved")


def _content_ok(project_id: int, name: str, media: str):
    """to_of() for approving made content, from the board or the phone bot
    (SP8): the files Dan saw (`media`, their hashes) are recorded; Schedule
    refuses them changed."""
    def to_of(card) -> str:            # called under _admission and _board_lock
        if card.stage == "content_ok" and not _content_refusal(card.folder):
            return "(already approved)"
        if card.stage not in ("created", "content_ok"):
            return "(not made)"
        with closing(connect(core.settings.db_path)) as conn:
            if core.busy(conn, project_id):
                raise _Refuse(core.BUSY_ERROR)
        shown = social_create.preview(card.folder)
        hashes = social_create.content_hashes(card.folder)     # recorded as they are compared
        if not shown["ready"] or social_create.digest(hashes) != media:
            raise _Refuse(f"{name}'s files changed since this page was opened. Look them over again.")
        if shown["stale"]:
            raise _Refuse(f"{name}'s script changed since it was made. Make it again first.")
        if shown["problems"]:
            raise _Refuse(f"{name} has problems to fix first: {'; '.join(shown['problems'])}")
        publish_record.approve_content(card.folder, hashes, datetime.now(timezone.utc))
        return "content_ok"
    return to_of


class _Refuse(Exception):
    """A board move refused, with the reason to show."""


@router.post("/projects/{project_id}/content/{name}/pick", response_class=HTMLResponse)
def pick_slide(request: Request, project_id: int, name: str, media: str = Form(""),
               slide: int = Form(0), version: int = Form(0)) -> HTMLResponse:
    """Pick which version is a carousel slide, until the content is approved."""
    with closing(connect(core.settings.db_path)) as conn:
        project = _social_project(conn, project_id)
    error = ""
    with core.admission, _board_lock:
        with closing(connect(core.settings.db_path)) as conn:
            busy = core.busy(conn, project_id)
        card = next((c for c in social_content.find(Path(project["path"])) if c.name == name), None)
        if card is None:
            raise HTTPException(status_code=404, detail="No such content")
        if busy:
            error = core.BUSY_ERROR
        elif card.stage != "created" or card.format != "carousel":
            error = f"{name} isn't a made carousel waiting for your OK."
        elif social_create.preview(card.folder).get("digest") != media:
            error = f"{name}'s files changed since this page was opened; here is the board as it is now."
        else:
            try:
                social_create.pick(card.folder, slide, version)
            except (social_create.CreateError, OSError) as exc:
                error = str(exc)
    context = {"project": project, **_board_context(project, error), "open_preview": name}
    return core.templates.TemplateResponse(request, "_board.html", context)


@router.post("/projects/{project_id}/content/{name}/drop", response_class=HTMLResponse)
def drop_content(request: Request, project_id: int, name: str, seen: str = Form(""),
                 note: str = Form("")) -> HTMLResponse:
    """Drop a card (not once it is in Metricool). The note is kept in its history."""
    return _board_move(request, project_id, name, seen, lambda c: social_content.DROPPED, "dropped", note)


@router.post("/projects/{project_id}/content/{name}/restore", response_class=HTMLResponse)
def restore_content(request: Request, project_id: int, name: str, seen: str = Form("")) -> HTMLResponse:
    """Put a dropped card back in the stage it was dropped from."""
    return _board_move(request, project_id, name, seen,
                       lambda c: social_content.restore_to(c) or "(not dropped)", "restored",
                       after=_release_taken_time)


def _release_taken_time(card) -> str:
    """After a restore (under _board_lock): a time another post took while this
    one was dropped is cleared, so two posts never share one. Says so."""
    if not (card.folder / social_post.FILE).is_file() or publish_record.scheduled(card.folder):
        return ""
    when = social_post.publish_time(social_post.load(card.folder))
    if when is None or when not in social_slots.taken(card.folder.parent.parent, card.name):
        return ""
    social_slots.clear_time(card)
    return f"{card.name} is back, but another post took its time {when:%a %d %b %H:%M}: pick a new one."


@router.post("/projects/{project_id}/posts/{name}/schedule", response_class=HTMLResponse)
def schedule_post(request: Request, background: BackgroundTasks, project_id: int, name: str,
                  digest: str = Form("")) -> Response:
    """Schedule: Dan approves exactly the files he saw (their hashes went
    into the form). The hub records that approval first, then starts the
    schedule run (app/social_schedule.py) and goes to its run page."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        busy = core.busy(conn, project_id)
    if project["type"] != SOCIAL_TYPE:
        raise HTTPException(status_code=404, detail="Not a social project")
    package = next((p for p in social_post.find(Path(project["path"])) if p.name == name), None)
    if package is None:
        raise HTTPException(status_code=404, detail="No such post")
    row = publish_record.row(package)
    config = social_schedule.load_config()
    if not row["can_schedule"]:
        error = "It is already in Metricool." if row["scheduled"] else "Fix the problems first."
    elif digest != row["digest"]:
        error = "The files changed since this page was opened. Look them over again."
    elif _content_refusal(package.folder):
        error = _content_refusal(package.folder)
    elif core.drive().status() != "connected":
        error = "Connect Google Drive in Settings > Agents and tools first: Metricool takes media as links."
    elif not config.brand_id:
        error = "Set brand_id in config/metricool.yaml first."
    elif config.agent not in core.adapters or not core.health.get(config.agent, False):
        error = f"{config.agent} isn't available right now, and only it has the Metricool connector."
    elif busy:
        error = "This project already has a run in progress. Wait for it to finish."
    else:
        error = None
    if error:
        context = {"project": project, "post": row, "post_error": error}
        return core.templates.TemplateResponse(request, "_publish_row.html", context)
    posts = social_schedule.pending(
        social_post.metricool_posts(package, {f: f for f in social_post.files(package)}), row["scheduled"])
    with core.admission, _board_lock, closing(connect(core.settings.db_path)) as conn:
        core.still_there(conn, project)
        if core.busy(conn, project_id) or _dropped(package.folder) or _content_refusal(package.folder):
            error = (core.BUSY_ERROR if core.busy(conn, project_id) else _content_refusal(package.folder)
                     or "It was dropped on the Content board. Restore it first.")
            context = {"project": project, "post": row, "post_error": error}
            return core.templates.TemplateResponse(request, "_publish_row.html", context)
        approval = publish_record.approve(package.folder, row["hashes"], posts, datetime.now(timezone.utc))
        task_id = create_task(conn, project_id, f"Schedule {name} in Metricool",
                              f"Schedule post {name}: {', '.join(row['to_send'])}.", "other", config.agent)
        run_id = start_run(conn, task_id, config.agent, config.model)
    background.add_task(_schedule_run, run_id, project_id, Path(project["path"]), package,
                        row["scheduled"], config, approval)
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


def _schedule_run(run_id: int, project_id: int, folder: Path, package, done: list[dict], config,
                  approval: dict) -> None:
    """The background job: copy the post's files once (social_post.snapshot),
    check the copy against the click's approval, share the media on Drive and
    build the Metricool posts from that copy only, run the agent with only
    the Metricool tools, then record its result lines. Never retries. An edit
    to the real folder at any point after the click can't be sent. `approval`
    is this click's own, never re-read from the folder. The project is held
    (_holding) until the results are saved, so nothing can change the post
    between Metricool's answer and its record."""
    with _holding(project_id):
        _schedule_job(run_id, project_id, folder, package, done, config, approval)


def _schedule_job(run_id: int, project_id: int, folder: Path, package, done: list[dict], config,
                  approval: dict) -> None:
    try:
        with tempfile.TemporaryDirectory(prefix="hub-schedule-", ignore_cleanup_errors=True) as scratch:
            posts = _schedule_copy(run_id, folder, package, Path(scratch), approval, done, config)
    except Exception as exc:                    # the temporary folder itself: never leave the run open
        _fail_unstarted(run_id, project_id, folder, f"the files could not be copied to check: {exc}")
        return
    if posts is None:                           # stopped, and the run already says why
        return
    adapter = copy.copy(core.adapters[config.agent])
    adapter.run_timeout_s = run_timeout_s(config.agent, core.CAPABILITIES_FILE)
    adapter.model = config.model
    adapter.run_args = config.run_args()
    adapter.env = social_schedule.WAIT_FOR_CONNECTOR
    note = f"schedule run: {config.agent} with only {', '.join(config.tool_names())}"
    execute_run(core.settings.db_path, run_id, adapter, social_schedule.brief(package.name, posts, config), folder, note)
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
    found = social_schedule.results(run["stdout"] or "")
    publish_record.add_results(package.folder, found, run_id, datetime.now(timezone.utc))
    _card_scheduled(package, run_id)
    core.rescan(project_id, folder)


def _all_sent(package) -> bool:
    """Every network of the post is in Metricool."""
    sent = {str(n) for post in publish_record.scheduled(package.folder) for n in post.get("networks") or []}
    return set(package.networks) <= sent


def _card_scheduled(package, run_id: int) -> None:
    """Once every network of a board post is in Metricool, its card moves to
    Scheduled (a part that failed keeps it where Schedule can send the rest)."""
    if not (package.folder / social_content.FILE).is_file() or not _all_sent(package):
        return
    try:
        with _board_lock:
            card = social_content.load(package.folder)
            if card.stage == "content_ok":
                social_content.save(social_content.move(card, "scheduled", "scheduled", run=run_id))
    except (OSError, social_content.ContentError) as exc:
        with closing(connect(core.settings.db_path)) as conn:
            add_note(conn, run_id, f"hub: it is in Metricool, but its card was not moved: {exc}")


def _schedule_copy(run_id: int, folder: Path, package, scratch: Path, approval: dict, done: list[dict],
                   config) -> list[dict] | None:
    """Copy the post's files into `scratch`, check both approvals against that
    one copy, share it on Drive and build the posts from it. None (with the
    run finished) if anything stops it."""
    try:
        copy_of = social_post.snapshot(social_post.load(package.folder), scratch)
        if approval.get("hashes") != social_post.fingerprint(copy_of):
            raise OSError("the files changed after Schedule was clicked")
        refusal = _content_refusal(package.folder, files=scratch)
        if refusal:
            raise OSError(f"the Content board says: {refusal.rstrip('.')}")
    except (OSError, ValueError) as exc:        # gone, unreadable or changed: not what was approved
        execute_run(core.settings.db_path, run_id, _Refused(config.agent, f"{exc}; nothing was sent. "
                    "Look the files over and schedule again."), SCHEDULE_CHANGED, folder)
        return None
    try:
        links = social_schedule.share_media(copy_of, core.drive())
        return social_schedule.pending(social_post.metricool_posts(copy_of, links), done)
    except (gdrive.DriveError, OSError) as exc:
        execute_run(core.settings.db_path, run_id, _Refused(config.agent, f"Google Drive: {exc}"),
                    SCHEDULE_STOPPED, folder)
        return None


@dataclasses.dataclass
class _Refused:
    """Stands in for the agent when the run stops before it (exit code 1)."""
    name: str
    message: str

    def run(self, brief: str, workdir: Path):
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=0,
                         exit_code=1, stdout="", stderr=self.message)


