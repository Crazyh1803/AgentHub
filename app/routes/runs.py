"""A run's routes: its page, log, record and texts, status, Stop, the task form
(send a task, preview the brief, tool parameters, the model list), replies and
answers, Fix and retry, Judge, Revert (RV24), and the hub's own tests (v0.1-v0.4, M1-M4)."""

import json
import re
import threading
from contextlib import closing
from html import escape
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse

from app import art_reply, core, engine, hub_project, ideas, limits, look, outputs, picture_help, plans, reports, tool_rewrite
from app.adapters import model_choices
from app.db import connect
from app.projects import get_project, list_projects
from app.router import AUTO
from app.runs import get_run, judge, list_runs, recent_runs
from app.tools import help_text
from app.tools.base import ParamError
from app.tools.comfyui import _slug

router = APIRouter()


@router.get("/runs/recent", response_class=HTMLResponse)
def recent_runs_panel(request: Request) -> HTMLResponse:
    """The home page's run list alone; it polls this while a run is going."""
    with closing(connect(core.settings.db_path)) as conn:
        context = {"recent": recent_runs(conn), "has_projects": bool(list_projects(conn))}
    return core.templates.TemplateResponse(request, "_recent_runs.html", context)


@router.post("/projects/{project_id}/brief", response_class=HTMLResponse)
def preview_brief(
    request: Request,
    project_id: int,
    title: str = Form(""),
    description: str = Form(""),
    type: str = Form("code"),
    agent: str = Form(AUTO),
    model: str = Form(""),
    follows_run_id: str = Form(""),
    quality: str = Form(""),
) -> HTMLResponse:
    """Route and pack a task without sending it; htmx swaps in the preview."""
    form = {
        "title": title, "description": description, "type": type,
        "agent": agent, "model": model, "follows": follows_run_id, "quality": quality,
    }
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        plan = engine._plan_task(conn, project, form)
    context = {"project": project, **plan, **engine._task_context(form, project)}
    return core.templates.TemplateResponse(request, "_task.html", context)


@router.post("/projects/{project_id}/tool-params", response_class=HTMLResponse)
def rewrite_tool_params(
    request: Request,
    project_id: int,
    title: str = Form(""),
    description: str = Form(""),
    type: str = Form("other"),
    agent: str = Form(AUTO),
    model: str = Form(""),
    follows_run_id: str = Form(""),
    quality: str = Form(""),
) -> HTMLResponse:
    """Rewrite with Qwen: plain words to the tool's name=value parameters
    (app/tool_rewrite.py). The form comes back with the new description and
    its preview; nothing is sent."""
    form = {
        "title": title, "description": description, "type": type,
        "agent": agent, "model": model, "follows": follows_run_id, "quality": quality,
    }
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        followed, _ = engine._followed_run(conn, project_id, follows_run_id)
    error = None
    if agent not in core.tools:
        error = "Rewrite with Qwen is for tools; pick one as the agent."
    elif not engine._qwen_up():
        error = "Ollama is not running, so Qwen can't rewrite this. Write one name=value per line."
    elif not description.strip():
        error = "Write what you want first."
    else:
        previous = engine._previous_params(project, followed) if followed and followed["agent"] == agent else ""
        tool_help = help_text(core.tools[agent])
        brief = tool_rewrite.rewrite_brief(agent, tool_help, previous, description)
        result = engine._ask_qwen(brief, Path(project["path"]))
        try:
            if result.exit_code != 0:
                raise ParamError(f"Qwen failed (exit code {result.exit_code}): {result.stderr.strip()[:300]}")
            form["description"] = tool_rewrite.merge(previous, result.stdout, description)
        except ParamError as exc:
            error = f"{exc}. Try again, or write one name=value per line."
    with closing(connect(core.settings.db_path)) as conn:
        plan = engine._plan_task(conn, project, form)
    if error:
        plan |= {"error": error, "command": None, "rewrite": False}
    context = {"project": project, **plan, **engine._task_context(form, project)}
    return core.templates.TemplateResponse(request, "_task.html", context)


@router.post("/projects/{project_id}/tasks", response_class=HTMLResponse)
def send_task(
    request: Request,
    background: BackgroundTasks,
    project_id: int,
    title: str = Form(""),
    description: str = Form(""),
    type: str = Form("code"),
    agent: str = Form(AUTO),
    model: str = Form(""),
    follows_run_id: str = Form(""),
    quality: str = Form(""),
    error_slot: str = Form(""),
    art: str = Form(""),
) -> Response:
    """Create the task, start its run in the background, go to the run page.
    A form with `error_slot` (the Ideas forms) gets a refusal in that element,
    so its draft and buttons stay; others get the task form back."""
    form = {
        "title": title, "description": description, "type": type,
        "agent": agent, "model": model, "follows": follows_run_id, "quality": quality, "art": art,
    }
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    if not getattr(core.tools.get(agent), "in_plans", True) and request.headers.get("HX-Request") != "true":
        raise HTTPException(status_code=403, detail="Run the installer from the hub's own pages")
    run_id, plan = engine._start_task(background, project, form)
    if run_id is None and re.fullmatch(r"idea-error-(new|[0-9]+)", error_slot):
        return HTMLResponse(escape(plan["error"]),
                            headers={"HX-Retarget": f"#{error_slot}", "HX-Reswap": "innerHTML"})
    if run_id is None:
        context = {"project": project, **plan, "brief": None, **engine._task_context(form, project)}
        return core.templates.TemplateResponse(request, "_task.html", context)
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


@router.get("/models", response_class=HTMLResponse)
def model_field(request: Request, agent: str = AUTO) -> HTMLResponse:
    """The task form's Model list for the chosen agent; htmx swaps it in."""
    return core.templates.TemplateResponse(request, "_model_field.html", engine._model_field_context(agent, ""))


@router.get("/runs/{run_id}", response_class=HTMLResponse)
def run_page(request: Request, run_id: int) -> HTMLResponse:
    context = engine._run_context(run_id)
    context["current_project_id"] = context["run"]["project_id"]
    return core.page(request, "run.html", context)


@router.get("/runs/{run_id}/outputs", response_class=HTMLResponse)
def run_outputs(request: Request, run_id: int, plan: int | None = None, step: int | None = None) -> HTMLResponse:
    """What the run made, to show in place (v0.4 L6): images, model
    previews, videos and sounds with a player, the first lines of text. `plan` and
    `step` (IP2): shown under a step waiting for a check, each of two or
    more pictures or videos gets Use this one, if this run is still its latest try."""
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    folder = Path(run["project_path"])
    found = outputs.outputs(folder, json.loads(run["files_changed"] or "[]"))
    choose, main_files, done, old, ask, must_pick, approved, earlier = None, [], "", False, "", [], [], (None, [])
    pickable = []
    if plan is not None and step is not None:
        saved = plans.read_plan(folder, plan, run["project_id"]) or {"steps": []}
        waiting = next((s for s in saved["steps"] if s["number"] == step and s["status"] == plans.CHECKING), None)
        if waiting and (waiting.get("tries") or [None])[-1] == run_id:      # AC1: the main picture first
            files = plans.result_files(waiting, folder, run)
            main_files, found = outputs.for_check(folder, files)
            old = files != json.loads(run["files_changed"] or "[]")     # named in its report, not changed
            done = (reports.parse_summary(run["stdout"]) or {}).get("Done", "")
            ask = waiting.get("ask", "")
            approved = look.shown(folder, waiting) if any(o.can_pick for o in main_files) else []     # AC2
            earlier = _checked_before(waiting, folder, run)
            must_pick = plans.picture_users(saved, step)     # a later step starts from one of them
            can = [o for o in outputs.choices(folder, files) if o.kind == "image" or not must_pick]
            many = can if must_pick else [o for o in main_files if o in can]
            pickable = [o.path for o in can]
            if must_pick and len(many) > 1:     # PS2: a sheet to compare with, then the pictures to pick from
                sheets = [o for o in main_files if o not in many]
                main_files = sheets + many[:outputs.MAX_MAIN]
                found.files = [o for o in found.files if o not in main_files]
            if len(many) > 1:
                choose = f"/projects/{run['project_uid']}/plans/{plan}/steps/{step}/choose"
    context = {"outputs": found, "run": run, "base": f"/projects/{run['project_uid']}/play/", "choose": choose, "pickable": pickable,
               "main_files": main_files, "done": done, "old": old, "ask": ask, "must_pick": must_pick,
               "approved": approved, "earlier_run": earlier[0],
               # beside a Before, the After is this try's own too, whatever changed the file since
               "saved": art_reply.saved(folder, run_id, [o.path for o in main_files]) if earlier[1] else (),
               "earlier": earlier[1], "helped": picture_help.seen(run["command"]), "look_types": look.TYPES, "project": {"uid": run["project_uid"]}}
    return core.templates.TemplateResponse(request, "_outputs.html", context)


def _checked_before(step: dict, folder: Path, run) -> tuple[int | None, list[str]]:
    """AC3: after Change it, the try Dan checked and its main pictures."""
    if len(step.get("tries") or ()) < 2:
        return None, []
    with closing(connect(core.settings.db_path)) as conn:
        last = get_run(conn, step["tries"][-2])
    if last is None or last["project_id"] != run["project_id"]:
        return None, []
    return last["id"], art_reply.main_pictures(folder, last["id"], plans.result_files(step, folder, last))


def _run_or_404(run_id: int):
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return run


@router.get("/runs/{run_id}/before-after", response_class=HTMLResponse)
def before_after(request: Request, run_id: int) -> HTMLResponse:
    """AC3: what a reply about looks changed, beside how it was."""
    run = _run_or_404(run_id)
    folder = Path(run["project_path"])
    step = {"title": run["title"], "input": run["description"]}
    return core.templates.TemplateResponse(request, "_before_after.html", {
        "run": run, "shown": art_reply.shown(folder, run, engine._brief_text(run)), "approved": look.for_step(folder, step),
        "base": f"/projects/{run['project_uid']}/play/"})


@router.get("/runs/{run_id}/before")
def picture_before(run_id: int, path: str = "") -> Response:
    """AC3: a picture as it was just before the run (from the hub's snapshot)."""
    return _picture(run_id, path, after=False)


@router.get("/runs/{run_id}/after")
def picture_after(run_id: int, path: str = "") -> Response:
    """AC3: a picture as the run left it (from its commit), whatever changed it since."""
    return _picture(run_id, path, after=True)


def _picture(run_id: int, path: str, after: bool) -> Response:
    run = _run_or_404(run_id)
    data = art_reply.picture(Path(run["project_path"]), run_id, path, after)
    if data is None:
        raise HTTPException(status_code=404, detail="No such picture in this run")
    return Response(data, media_type=art_reply.TYPES[Path(path).suffix.lower()],
                    headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@router.get("/runs/{run_id}/status", response_class=HTMLResponse)
def run_status(request: Request, run_id: int) -> HTMLResponse:
    """The run section alone; the page polls this while the run is going."""
    return core.templates.TemplateResponse(request, "_run.html", engine._run_context(run_id))


@router.post("/runs/{run_id}/stop", response_class=HTMLResponse)
def stop_run(request: Request, run_id: int, project: str = Form("")) -> HTMLResponse:
    """RV7: end a run's program and everything it started; what it changed
    so far is committed as the run's. In a plan, nothing after it starts.
    `project` is the page's project uid. The section polls until it ended."""
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)

    def going() -> bool:
        with closing(connect(core.settings.db_path)) as conn:
            now = get_run(conn, run_id)
        return now is not None and now["finished_at"] is None

    if run is not None and run["project_uid"] == project:
        plans.stop_run(run["project_id"], run_id, going)
    return run_status(request, run_id)


@router.post("/runs/{run_id}/judge", response_class=HTMLResponse)
def judge_run(request: Request, run_id: int, verdict: str = Form(""), reason: str = Form(""),
              seen: str = Form(""), project: str = Form("")) -> HTMLResponse:
    """RV8: Accept or Reject on a result, with why if Dan says; `clear` takes
    it back. `seen` is the answer the page showed ("1", "0" or none), `project`
    its project uid. Returns that part alone, as it is now."""
    words = {"accept": True, "reject": False, "clear": None}
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        if verdict in words and engine._can_judge(run) and run["project_uid"] == project:
            judge(conn, run_id, words[verdict], reason, {"1": True, "0": False}.get(seen))
            run = get_run(conn, run_id)
            if run is None:     # its project was deleted meanwhile
                raise HTTPException(status_code=404, detail="Run not found")
    return core.templates.TemplateResponse(request, "_judge.html", {"run": run, "can_judge": engine._can_judge(run)})


@router.post("/runs/{run_id}/revert", response_class=HTMLResponse)
def revert_run(request: Request, run_id: int, project: str = Form(""), branch: str = Form(""),
               tip: str = Form("")) -> HTMLResponse:
    """RV24: undo the files a result changed, in a new commit, and record it
    as rejected. Claimed as a git action is (app/routes/git.py): no run commits
    meanwhile. `branch` and `tip`: what the page showed; if the checkout
    moved since, nothing changes. Returns the decision bar, with what happened."""
    revert = core.optional("app.revert")
    if revert is None:
        raise HTTPException(status_code=404, detail="Revert is not installed")
    if not core.htmx(request):
        raise HTTPException(status_code=403, detail="Use the run page's Revert button.")
    error = notice = None
    with core.admission, closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        claimed = (run["project_uid"] == project and engine._can_judge(run)
                   and not core.busy(conn, run["project_id"]))
        if claimed:
            core.claimed.add(run["project_id"])
    if run["project_uid"] != project or not engine._can_judge(run):
        error = "That run changed since the page was opened: reload it."
    elif not claimed:
        error = "A run, plan, pipeline or git action is in progress. Wait for it to finish."
    else:
        try:
            files = revert.revert(Path(run["project_path"]), run_id, run["title"], branch, tip)
            notice = f"Reverted {len(files)} file{'s' if len(files) != 1 else ''} in a new commit."
            with closing(connect(core.settings.db_path)) as conn:
                # Against what is recorded now, not before git ran: a tab may have judged meanwhile.
                now = get_run(conn, run_id)
                judge(conn, run_id, False, "Reverted", now["accepted"] if now is not None else None)
                saved = get_run(conn, run_id)
            if saved is None or saved["accepted"] != 0:
                notice += " Its verdict changed meanwhile, so mark it rejected yourself."
        except revert.GitError as exc:
            error = str(exc)
        finally:
            with core.admission:
                core.claimed.discard(run["project_id"])
    return core.templates.TemplateResponse(request, "_decision.html", {
        **engine._decision_context(run_id), "revert_notice": notice, "revert_error": error})


@router.get("/projects/{project_id}/runs", response_class=HTMLResponse)
def run_log(request: Request, project_id: int, before: int | None = None) -> HTMLResponse:
    """RV12: the Run log tab, read when it is first shown; with `before`,
    the next page of it, as table rows."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        found = list_runs(conn, project_id, core.ROWS_PAGE + 1, before if before is None else max(0, min(before, 2**63 - 1)))
    context = {"project": project, "runs": found[:core.ROWS_PAGE], "older": len(found) > core.ROWS_PAGE}
    return core.templates.TemplateResponse(request, "_runs.html" if before is None else "_run_rows.html", context)


@router.get("/runs/{run_id}/record", response_class=HTMLResponse)
def run_record(request: Request, run_id: int) -> HTMLResponse:
    """RV12: the long texts under a run's Details, read when they are opened."""
    return core.templates.TemplateResponse(request, "_run_record.html",
                                      engine._run_context(run_id, with_thread=False, with_diff=True))


@router.get("/runs/{run_id}/text/{part}")
def run_text(run_id: int, part: str) -> PlainTextResponse:
    """RV12: the whole of one of a run's texts, for what a page cuts."""
    context = engine._run_context(run_id, with_thread=False, with_diff=part == "diff")
    if part not in ("stdout", "stderr", "diff", "brief"):
        raise HTTPException(status_code=404, detail="No such text")
    text = context["brief"] if part == "brief" else context["run"][part]
    return PlainTextResponse(text or "", headers={"X-Content-Type-Options": "nosniff"})


@router.post("/runs/{run_id}/reply", response_class=HTMLResponse)
def reply(background: BackgroundTasks, run_id: int, message: str = Form(""),
          project: str = Form(""), art: str = Form(""), art_shown: str = Form(""), again: str = Form("")) -> Response:
    """The run page's chat bar (C1): the answers if the run asked, else a
    follow-up started at once. `project` is the page's project uid; `art` its
    tick for a reply about looks (AC3), if the bar had one (`art_shown`).
    `again` (PM3): Try again for me, on a picture, with or without words."""
    message = message if message.strip() or not again else picture_help.BETTER
    new_id, error = reply_run(background, run_id, project, message, bool(art) if art_shown else None)
    if new_id is None:
        return HTMLResponse(escape(error))
    return Response(headers={"HX-Redirect": f"/runs/{new_id}"})


def reply_run(background, run_id: int, project_uid: str, message: str,
              art: bool | None = None) -> tuple[int | None, str | None]:
    """Reply to a run: answer its questions (`answer_run()`), or start a
    follow-up with the same agent and model (auto if it is resting or was a
    tool), `message` as its request. A reply about looks (`art`; None: as the
    conversation says) goes to the best model (AC3). (run id, None) or (None, why not)."""
    if not message.strip():
        return None, "Write a message first."
    context = engine._run_context(run_id, with_thread=False)
    run = context["run"]
    if project_uid != run["project_uid"]:       # a run id SQLite gave to another project's run
        return None, "This page is out of date: open the run again."
    if run["agent"] == ideas.NOTE_AGENT:
        return None, "This is a captured idea: use Give to agent on the Ideas page."
    if context["redraws"]:
        return _redraw(background, context, message)
    if context["is_tool"]:
        return None, f"{run['agent']} is a tool, not an agent: start it again from its own page."
    if context["questions"]:
        return engine.answer_run(background, run_id, project_uid, message)
    if run["finished_at"] is None:
        return None, "This run is still going: wait for it to finish."
    with closing(connect(core.settings.db_path)) as conn:
        row = core.project_or_404(conn, run["project_id"])
    if row["uid"] != project_uid:
        return None, "This page is out of date: open the run again."
    agent = AUTO if run["agent"] in limits.resting() else run["agent"]
    model = (engine._usual_model(run) or "") if agent != AUTO else ""
    if model not in model_choices(agent, core.CAPABILITIES_FILE):
        model = ""          # the CLI's default
    form = engine.task_form("Follow-up: " + run["title"].removeprefix("Follow-up: "), message.strip(),
                     run["task_type"], agent, model, str(run_id))
    engine._about_looks(form, run_id, art)
    # The bar names the agent: never send it to another one quietly.
    new_id, plan = engine._start_task(background, row, form, expect_agent=None if agent == AUTO else agent)
    return new_id, plan["error"]


def _new_name(settings: str, folder: Path) -> dict[str, str]:
    """A `name=` no file has yet, so the picture he replied to stays to compare with."""
    params = tool_rewrite.parse_params(settings)
    if not params.get("name") and not params.get("seed"):
        return {}               # a new seed gives it a new name
    base = re.sub(r"_try\d+$", "", params.get("name") or _slug(params.get("prompt", "")))[:50]
    out = folder / (params.get("out") or getattr(core.tools["comfyui"], "out_dir", "."))
    number = 2
    while any(out.glob(f"{base}_try{number}[._]*")):
        number += 1
    return {"name": f"{base}_try{number}"}


def _redraw(background, context: dict, words: str) -> tuple[int | None, str | None]:
    """PM3: a reply to a ComfyUI picture draws it again with settings made of
    his words, or changes just the settings if that is what he wrote."""
    run, settings = context["run"], engine._saved_params(context["run"])
    if run["finished_at"] is None:
        return None, "This picture is still being drawn: wait for it to finish."
    if context["check_plan"]:
        return None, f"This picture is waiting for your check: answer on plan {context['check_plan']}'s page."
    if not settings:
        return None, "This picture's settings can't be read any more: start a new one."
    words = words.strip()
    typed = tool_rewrite.is_params(words)
    if not typed and not engine.picture_helpers():
        if not engine._qwen_up():
            return None, "No agent that can look at it is available, and Ollama isn't running, so nothing can read your words."
        if words == picture_help.BETTER:
            return None, "No agent that can look at it is available. Say what is wrong with it, and Qwen will try."
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, run["project_id"])
    given = tool_rewrite.parse_params(words) if typed else {}
    settings = tool_rewrite.apply(settings, _new_name(settings, Path(project["path"])) | given)
    form = engine.task_form("Follow-up: " + run["title"].removeprefix("Follow-up: "), settings,
                            run["task_type"], run["agent"], "", str(run["id"]))
    form |= {"exact_params": True, **({} if typed else {"words": words})}
    new_id, plan = engine._start_task(background, project, form)
    return new_id, plan["error"]


@router.post("/runs/{run_id}/run-again", response_class=HTMLResponse)
def run_again(background: BackgroundTasks, run_id: int, project: str = Form("")) -> Response:
    """RV17: send a run the hub cut off again, by hand. `project` is the page's
    project uid."""
    new_id, error = run_again_run(background, run_id, project)
    if new_id is None:
        return HTMLResponse(escape(error))
    return Response(headers={"HX-Redirect": f"/runs/{new_id}"})


_RUN_AGAIN = threading.Lock()      # the check and the new run as one: two clicks start one run


def run_again_run(background, run_id: int, project_uid: str) -> tuple[int | None, str | None]:
    """The same task, agent and model as the cut-off run, read here rather than
    from the page: only while it has not been sent again, and never to another
    agent or model (routing that now picks one refuses). (run id, None) or (None, why not)."""
    with _RUN_AGAIN:
        return _run_again(background, run_id, project_uid)


def _run_again(background, run_id: int, project_uid: str) -> tuple[int | None, str | None]:
    context = engine._run_context(run_id, with_thread=False)
    run = context["run"]
    if context["retried"] is not None:
        return None, f"It was already sent again as run #{context['retried']['id']}."
    if not context["run_again"]:
        return None, "This run can't be sent again from here: start it again where it came from."
    with closing(connect(core.settings.db_path)) as conn:
        row = core.project_or_404(conn, run["project_id"])
    if row["uid"] != project_uid:
        return None, "This page is out of date: open the run again."
    model = run["model"] or ""
    if model and model not in model_choices(run["agent"], core.CAPABILITIES_FILE):
        return None, f"{run['agent']} no longer offers {model}: send it again from the task form."
    form = engine.task_form(run["title"], run["description"] or "", run["task_type"], run["agent"], model,
                            str(run["follows_run_id"] or ""))
    if context["before_after"]:         # AC3
        form["art"] = "1"
    new_id, plan = engine._start_task(background, row, form, expect_agent=run["agent"],
                                      answers=run["answers"])       # an answer run still answers
    return new_id, plan["error"]


@router.post("/runs/{run_id}/fix", response_class=HTMLResponse)
def fix_and_retry(background: BackgroundTasks, run_id: int, project: str = Form("")) -> Response:
    """Fix and retry a failed tool run: an agent fixes the project, then the
    hub runs the same tool again. `project` is the page's project uid."""
    new_id, error = engine.fix_run(background, run_id, project)
    if new_id is None:
        return HTMLResponse(escape(error))
    return Response(headers={"HX-Redirect": f"/runs/{new_id}"})


@router.post("/runs/{run_id}/hub-tests", response_class=HTMLResponse)
def run_hub_tests(background: BackgroundTasks, run_id: int, project: str = Form("")) -> HTMLResponse:
    """M4a, button only (Dan, 2026-12-13): the hub's whole test suite on
    Hub Maintenance's branch as it is now, run with Dan's own permissions,
    so only after Dan has read the changes. The result is a note on this
    run. `project` is the page's project uid."""
    with core.admission:        # never while a merge changes the hub's files; reserved before it ends
        return engine._reserve_hub_tests(background, run_id, project)


@router.get("/runs/{run_id}/hub-tests", response_class=HTMLResponse)
def hub_tests_status(run_id: int) -> HTMLResponse:
    """The run page's hub tests line: running since when, or the result for
    hub/maintenance's commit now, its failing tests and what to do next. It
    reloads itself every 15 seconds while a suite runs."""
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
        row = get_project(conn, run["project_id"]) if run is not None else None
    if row is None or row["type"] != hub_project.TYPE:
        return HTMLResponse("")
    return engine._hub_tests_status(run_id, row)


@router.post("/runs/{run_id}/answer", response_class=HTMLResponse)
def answer_questions(background: BackgroundTasks, run_id: int, answers: str = Form(""),
                     project: str = Form("")) -> Response:
    """Answer a run's questions from its page (R3). `project` is the page's
    project uid. Sent again (a stale page, a retry), it goes to the run that
    answered."""
    new_id, error = engine.answer_run(background, run_id, project, answers)
    if new_id is None:
        return HTMLResponse(escape(error))
    return Response(headers={"HX-Redirect": f"/runs/{new_id}"})
