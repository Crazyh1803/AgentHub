"""A project's plans and its pipeline: making, editing and running a plan, its
steps' checks and answers, installs, research and proposals, and the summary
at its end (v0.4, CK1-CK5, IP1-IP4, G3)."""

import copy
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from app import chat, core, engine, fixretry, ideas, instance, limits, look, mcp_config, outputs, picture_help, pipeline, planner, plans, proposals, quality, repaint, reports, research, stopping, tool_rewrite, toolfinder
from app.adapters import model_choices, run_model, run_timeout_s
from app.assets import list_assets
from app.db import connect, TASK_TYPES
from app.log import log
from app.packer import budget_for, build_brief, OUTPUT_RULES
from app.projects import get_project, load_types
from app.router import AUTO, load_routing, pick_agent, pick_tool
from app.runs import add_note, create_task, execute_run, fail_run, followed_by, get_run, judge, project_is_busy, run_in_progress, start_run, thread_for
from app.tools import tool_guides
from app.tools.base import ParamError, parse_params

router = APIRouter()


PLAN_THREAD_RUNS = 2    # an agent step of a plan sees the plan's last two runs


@router.post("/projects/{project_id}/pipeline", response_class=HTMLResponse)
async def run_pipeline(request: Request, background: BackgroundTasks, project_id: int) -> Response:
    """Run the project type's pipeline (v0.3 step 5): each ready step as a
    tool run, in order, stopping at the first failure."""
    form = {key: str(value) for key, value in (await request.form()).items()}
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
        context = _pipeline_context(project, form)
        title = form.get("title", "").strip() or "Pipeline"
        settings_quality = quality.load(core.QUALITY_FILE)
        position = settings_quality.pick(None)
        steps = [(step.tool, settings_quality.tool_params(step.tool, form.get(f"params_{step.tool}", ""), position))
                 for step in context["pipeline_steps"] if step.state == "ready"]
        error = _pipeline_error(conn, project, context["pipeline_steps"], steps)
        if error:
            context = {"project": project, **context, "pipeline_error": error}
            return core.templates.TemplateResponse(request, "_pipeline.html", context)
        # Every step's tool, resolved now: a Recheck may reload recipes meanwhile.
        runners = {tool: core.tool_for_run(tool) for tool, _ in steps}
        with core.admission:
            core.still_there(conn, project)
            if core.busy(conn, project_id):
                context = {"project": project, **context, "pipeline_error": core.BUSY_ERROR}
                return core.templates.TemplateResponse(request, "_pipeline.html", context)
            first_run_id = pipeline.start(conn, project_id, title, steps)
    folder = Path(project["path"])
    background.add_task(
        pipeline.finish, core.settings.db_path, project_id, folder, title, steps, first_run_id,
        lambda name: copy.copy(runners[name]), lambda: core.rescan(project_id, folder),
    )
    return Response(headers={"HX-Redirect": f"/runs/{first_run_id}"})


@router.post("/projects/{project_id}/plans", response_class=HTMLResponse)
def make_plan(request: Request, background: BackgroundTasks, project_id: int,
              description: str = Form("")) -> Response:
    """Ask a cheap agent for a plan (v0.4 step 3). Its run writes
    runs/<run id>-plan.json; the run page links to the plan when it is done."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    run_id, error = engine.start_planner(background, project, description)
    if error:
        context = {"project": project, **_plans_context(project), "plan_error": error,
                   "plan_description": description}
        return core.templates.TemplateResponse(request, "_plan_form.html", context)
    return Response(headers={"HX-Redirect": f"/runs/{run_id}"})


STEP_PICTURE = plans.STEP_PICTURE


def _start_image(text: str) -> str:
    try:
        return parse_params(text).get("image", "")
    except ParamError:
        return ""               # the tool says what is wrong with it


def step_pictures(project, text: str, plan: dict) -> str:
    """IP4: a tool step's `image=step:N` becomes the picture Dan picked at
    step N's check, or the one picture step N made. Raises StepError."""
    by_number = {s["number"]: s for s in plan["steps"]}

    def picture(match: re.Match) -> str:
        number = int(match.group(2))
        source = by_number.get(number)
        if source is None or source["status"] != "done" or not source.get("run_id"):
            raise plans.StepError(f"image=step:{number}: step {number} hasn't made its picture yet")
        made = check_choices(project, source["run_id"])
        if source.get("picked") and Path(source["picked"]).suffix.lower() in outputs.VIDEOS:
            raise plans.StepError(f"image=step:{number}: {source['picked']}, picked at step {number}, is a "
                                  "video, and image= needs a picture. Give it a picture in the project.")
        if source.get("picked") in [o.path for o in made]:      # PS2: an older plan's may be a sheet
            return match.group(1) + source["picked"]
        if source.get("picked") and not (outputs.is_sheet(source["picked"]) or outputs.like_a_sheet(source["picked"])):
            raise plans.StepError(f"image=step:{number}: {source['picked']}, which you picked at step {number}, isn't "
                                  "there any more. Put it back, or set image= to another picture")
        found = [o.path for o in made if o.kind == "image"]
        if not found and any(o.kind == "video" for o in made):
            raise plans.StepError(f"image=step:{number}: step {number} made video, not a picture, and image= "
                                  "needs a picture. Give it a picture in the project.")
        if len(found) != 1:
            raise plans.StepError(f"image=step:{number}: step {number} made {len(found) or 'no'} pictures "
                                  "and none was picked. Check it and press Use this one.")
        return match.group(1) + found[0]

    text = STEP_PICTURE.sub(picture, text)
    start = _start_image(text)
    if outputs.is_sheet(start):         # PS2: it would draw every picture on it again
        raise plans.StepError(f"{start} is a comparison sheet, not one picture: set image= to the picture itself")
    return text


@router.get("/projects/{project_id}/plans/{plan_id}", response_class=HTMLResponse)
def plan_page(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    context = _plan_page_context(project, plan_id) | {"current_project_id": project_id}
    return core.page(request, "plan.html", context)


@router.get("/projects/{project_id}/plans/{plan_id}/status", response_class=HTMLResponse)
def plan_status(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    """The plan section alone; the page polls this while the plan runs."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    return core.templates.TemplateResponse(request, "_plan.html", _plan_page_context(project, plan_id))


@router.post("/projects/{project_id}/plans/{plan_id}/save", response_class=HTMLResponse)
async def save_plan(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    """Save the edited steps of a draft plan and check them again."""
    form = {key: str(value) for key, value in (await request.form()).items()}
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    folder = Path(project["path"])
    plan = _plan_or_404(project, plan_id)
    read_as = plans.fingerprint(plan)
    error = None
    if plan["status"] != plans.DRAFT:
        error = "Only a plan that has not started can be edited."
    else:
        plan["quality"] = form.get("quality") if form.get("quality") in quality.POSITIONS else None
        try:
            plans.recheck(plan, planner.renumber(_rows_from_form(form)), engine._plan_checker(project))
            if not plans.write_draft_unchanged(folder, plan_id, project_id, plan, read_as):
                error = DRAFT_CHANGED
        except planner.PlanError as exc:
            error = str(exc)
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return core.templates.TemplateResponse(request, "_plan.html", context)


@router.post("/projects/{project_id}/plans/{plan_id}/steps/{number}/{action}", response_class=HTMLResponse)
async def plan_step_action(request: Request, background: BackgroundTasks, project_id: int, plan_id: int,
                           number: int, action: str) -> HTMLResponse:
    """Give a step to an agent (draft or failed), or Retry or Skip a failed
    step; on a failed step all three carry on running the plan. `reviewer`
    (form: agent) picks who does a final review that found no free agent.
    `run` runs one step of a draft (v0.4 W4); the plan stays a draft.
    `ok` and `change` answer a step waiting for a check (CK2, `_answer_check()`);
    `choose` (form: picked) is Looks good with one of its pictures or videos (IP2)."""
    form = {key: str(value) for key, value in (await request.form()).items()}
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    error = plan_step(background, project, plan_id, number, action, form, core.htmx(request))
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return core.templates.TemplateResponse(request, "_plan.html", context)


def plan_step(background, project, plan_id: int, number: int, action: str, form: dict,
              htmx: bool = False, expect: str | None = None) -> str | None:
    """A plan page step button (see `plan_step_action()`): why not, or None.
    Shared with the phone bot (PA6), which has no form and is never `htmx`,
    so a step that installs a tool still starts only from the plan page.
    `expect` (the phone): the plan's fingerprint when the message was sent;
    only retry and skip, and only if the saved plan still matches it, checked
    under the plan lock as the change is written. Raises HTTPException(404)
    for a plan or step that isn't there."""
    folder = Path(project["path"])
    plan = _plan_or_404(project, plan_id)
    read_as = plans.fingerprint(plan)
    if expect is not None and (action not in ("retry", "skip") or read_as != expect):
        return PLAN_CHANGED
    step = next((s for s in plan["steps"] if s["number"] == number), None)
    if step is None or action not in ("agent", "retry", "skip", "reviewer", "run", "pick", "ok", "change", "choose", "back"):
        raise HTTPException(status_code=404)
    if action in ("ok", "change", "choose"):      # CK2: Dan's check
        return _answer_check(background, project, plan_id, step, action, form, htmx)
    if action == "back":        # PM3
        return _try_back(project, plan_id, number, form.get("seen", ""))
    error = None
    picked = form.get("agent", form.get(f"agent_{number}", ""))
    if picked and picked not in engine._agents_up():
        error = "That agent is not available. Check the CLIs, then press Recheck."
    elif action == "pick":
        if not plans.set_agent(folder, plan_id, number, picked):
            error = "That step can't be changed now."
    elif action == "run":
        error = _run_one_step(background, project, plan_id, plan, number, htmx)
    elif action == "reviewer":
        if not (plan["status"] == plans.ATTENTION and step["status"] == plans.FAILED and step.get("final")):
            error = "That step can't be changed now."
        elif form.get("agent") not in engine._agents_up():
            error = "That agent is not available. Check the CLIs, then press Recheck."
        else:
            step["reviewer"], step["status"] = form["agent"], plans.PENDING
            step["note"] = f"{form['agent']} picked on the plan page, though it worked on this plan"
            error = _start_plan(background, project, plan_id, plan, htmx=htmx, read_as=read_as)
    elif plan["status"] == plans.DRAFT and action == "agent":
        plans.unroute(step)
        _give_to_agent(step)
        try:
            plans.recheck(plan, plans.raw_steps(plan), engine._plan_checker(project))
            for saved in plan["steps"]:
                if saved["number"] == number:
                    saved["note"] = "given to an agent on the plan page (uses tokens)"
            if not plans.write_draft_unchanged(folder, plan_id, project["id"], plan, read_as):
                error = DRAFT_CHANGED
        except planner.PlanError as exc:
            error = str(exc)
    elif plan["status"] == plans.ATTENTION and step["status"] == plans.FAILED:
        if action == "agent":
            plans.unroute(step)
            _give_to_agent(step)
            step["verdict"] = planner.OK
            step["note"] = "given to an agent after it failed (uses tokens)"
        if action == "retry" and picked:
            step["agent"] = picked
            step.pop("reviewer", None)
        step.pop("install_tried", None)     # Retry may install again
        step["status"] = plans.SKIPPED if action == "skip" else plans.PENDING
        error = _start_plan(background, project, plan_id, plan, htmx=htmx, expect=expect, read_as=read_as)
    else:
        error = "That step can't be changed now."
    return error


@router.post("/projects/{project_id}/plans/{plan_id}/install/{option_id}")
def install_for_plan(request: Request, background: BackgroundTasks, project_id: int, plan_id: int,
                     option_id: str) -> Response:
    """The plan page's Install button (G3): run the installer for a free
    catalog option this plan's steps need, as a run of this project."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    if request.headers.get("HX-Request") != "true":    # only the plan page's button (htmx), not a cross-site form
        raise HTTPException(status_code=403, detail="Install from the plan page")
    plan = _plan_or_404(project, plan_id)
    error = None
    if option_id not in {offer["id"] for offer in _install_offers(plan).values()}:
        error = f"{option_id} isn't offered for this plan now. Press Recheck."
    else:
        form = {"title": f"Install {option_id}", "description": f"id={option_id}", "type": "other",
                "agent": "installer", "model": "", "follows": "", "quality": ""}
        run_id, started = engine._start_task(background, project, form)
        if run_id is not None:
            return Response(headers={"HX-Redirect": f"/runs/{run_id}"})
        error = started["error"]
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return core.templates.TemplateResponse(request, "_plan.html", context)


@router.post("/projects/{project_id}/plans/{plan_id}/research/{number}")
def research_for_plan(request: Request, background: BackgroundTasks, project_id: int, plan_id: int,
                      number: int) -> Response:
    """Look for a free tool (G4, uses tokens): an agent searches the web for
    what a `needs tool` step needs, and its proposals go to the notes."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    if not core.htmx(request):      # only the plan page's button, not a cross-site form
        raise HTTPException(status_code=403, detail="Start it from the plan page")
    plan = _plan_or_404(project, plan_id)
    capability = _research_offers(plan).get(number) if plan["status"] == plans.DRAFT else None
    if capability is None:
        error = f"Step {number} has nothing to look for now. Press Recheck."
    else:
        run_id, error = _start_research(background, project, capability)
        if run_id is not None:
            return Response(headers={"HX-Redirect": f"/runs/{run_id}"})
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return core.templates.TemplateResponse(request, "_plan.html", context)


@router.post("/projects/{project_id}/plans/{plan_id}/proposals/{key}", response_class=HTMLResponse)
def accept_proposal(request: Request, project_id: int, plan_id: int, key: str) -> HTMLResponse:
    """Accept a G4 proposal: it goes into config/tool_catalog_accepted.yaml
    (checked: false, so never installed by itself) and the plan is checked
    again, so its Install button can show."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    if not core.htmx(request):
        raise HTTPException(status_code=403, detail="Accept it from the plan page")
    plan = _plan_or_404(project, plan_id)
    found = next((p for offers in _proposal_offers(project, plan).values() for p in offers
                  if p["key"] == key), None)
    error = None
    if found is None:
        error = "That proposal isn't on this plan now."
    elif found["problems"]:
        error = f"{found['id']} can't be accepted: {' '.join(found['problems'])}"
    elif plan["status"] != plans.DRAFT:
        error = "Accept it while the plan is a draft."
    else:
        read_as = plans.fingerprint(plan)
        try:
            proposals.accept(found["entry"], found["capability"], toolfinder.ACCEPTED_FILE, plans.now())
            plans.recheck(plan, plans.raw_steps(plan), engine._plan_checker(project))
            if not plans.write_draft_unchanged(Path(project["path"]), plan_id, project["id"], plan, read_as):
                error = DRAFT_CHANGED
        except (ValueError, OSError, planner.PlanError) as exc:
            error = str(exc)
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return core.templates.TemplateResponse(request, "_plan.html", context)


@router.post("/projects/{project_id}/plans/{plan_id}/decline", response_class=HTMLResponse)
async def decline_free_tool(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    form = await request.form()
    return _set_declined(request, project_id, plan_id, "decline", str(form.get("capability", "")))


@router.post("/projects/{project_id}/plans/{plan_id}/undecline", response_class=HTMLResponse)
async def undecline_free_tool(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    form = await request.form()
    return _set_declined(request, project_id, plan_id, "undecline", str(form.get("capability", "")))


def _set_declined(request: Request, project_id: int, plan_id: int, choice: str, capability: str) -> HTMLResponse:
    """Go on without the free option for a capability (G5, `decline`): its
    steps fail with paid-service advice instead of blocking the plan; `undecline`
    takes that back. Draft plans only, from the plan page."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    if not core.htmx(request):
        raise HTTPException(status_code=403, detail="Choose it on the plan page")
    _plan_or_404(project, plan_id)
    error = plans.set_declined(Path(project["path"]), plan_id, project_id, capability, choice == "decline")
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return core.templates.TemplateResponse(request, "_plan.html", context)


@router.post("/projects/{project_id}/plans/{plan_id}/run", response_class=HTMLResponse)
def run_plan(request: Request, background: BackgroundTasks, project_id: int, plan_id: int) -> HTMLResponse:
    """Approve a draft plan and run it (v0.4 step 5)."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    error = approve_plan(background, project, plan_id, core.htmx(request))
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return core.templates.TemplateResponse(request, "_plan.html", context)


PLAN_CHANGED = "The plan changed since that message. Open it and check it."


DRAFT_CHANGED = "The plan changed meanwhile (approved or edited elsewhere), so this wasn't saved. Check it again."


def approve_plan(background, project, plan_id: int, htmx: bool = False,
                 expect: str | None = None) -> str | None:
    """Approve and run a draft plan: why not, or None. Shared by the plan
    page and the phone bot (PA6). `expect` (the phone): the plan's
    fingerprint when the message was sent; nothing is written unless the
    saved plan still matches it, checked under the plan lock. Raises
    HTTPException(404) if it's gone."""
    project_id = project["id"]
    folder = Path(project["path"])
    plan = _plan_or_404(project, plan_id)
    read_as = plans.fingerprint(plan)
    if expect is not None and read_as != expect:
        return PLAN_CHANGED
    error = None
    if plan["status"] != plans.DRAFT:
        error = "This plan has already been approved."
    else:
        try:   # tools may have stopped or started since the plan was made
            plans.recheck(plan, plans.raw_steps(plan), engine._plan_checker(project))
        except planner.PlanError as exc:
            error = str(exc)
        blocked = [s for s in plan["steps"] if s["status"] not in plans.FINISHED_OK and (
                   s["verdict"] == planner.BLOCKED or (s["verdict"] == planner.NEEDS and not s.get("install")
                                                      and not _fails_with_advice(plan, s)))]
        if not error and blocked:
            error = ("Some steps can't run now: "
                     + "; ".join(f"step {s['number']}: {s['note']}" for s in blocked)
                     + ". Fix that and press Recheck, or give them to an agent.")
        for step in plan["steps"]:      # a step run alone that failed runs again
            if step["status"] == plans.FAILED:
                step["status"] = plans.PENDING
            step.pop("install_tried", None)     # one automatic install try per run
        if not error and not any(s["status"] == plans.PENDING for s in plan["steps"]):
            error = "The plan has no steps to run."
        if error:
            if expect is None:      # the phone only reports why; the page shows the recheck
                # Not written if the plan changed meanwhile: the page then shows the saved one.
                plans.write_keeping_declined(folder, plan_id, project_id, plan, read_as)
        else:
            plan["approved_at"] = plans.now()
            error = _start_plan(background, project, plan_id, plan, htmx=htmx, expect=expect, read_as=read_as)
            if error and expect is not None and error.startswith("The plan changed meanwhile"):
                error = PLAN_CHANGED
    return error


@router.post("/projects/{project_id}/plans/{plan_id}/carry-on", response_class=HTMLResponse)
def carry_on_plan(request: Request, background: BackgroundTasks, project_id: int, plan_id: int) -> HTMLResponse:
    """CK3: start a `checking` or `attention` plan again when a step can run
    (an answer was saved but the plan couldn't start then)."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    plan = _plan_or_404(project, plan_id)
    error = None
    if not plans.can_carry_on(plan):
        error = "Nothing in this plan can run now."
    else:
        error = _start_plan(background, project, plan_id, plan, htmx=core.htmx(request),
                            read_as=plans.fingerprint(plan))
    context = _plan_page_context(project, plan_id) | {"plan_error": error}
    return core.templates.TemplateResponse(request, "_plan.html", context)


@router.post("/projects/{project_id}/plans/{plan_id}/stop", response_class=HTMLResponse)
def stop_plan(request: Request, project_id: int, plan_id: int) -> HTMLResponse:
    """Stop: the step running now finishes; nothing after it starts."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    plans.stop(Path(project["path"]), plan_id)
    return core.templates.TemplateResponse(request, "_plan.html", _plan_page_context(project, plan_id))


def _pipeline_context(project, form: dict | None = None) -> dict:
    """The project type's pipeline steps for the project page; empty for a
    type without one."""
    project_type = load_types(core.TYPES_DIR).get(project["type"], {})
    steps = pipeline.load_steps(project_type, core.tools, core.tool_health, lambda tool: engine._drivers(project, tool))
    return {"pipeline_steps": steps, "pipeline_form": form or {}, "pipeline_error": None}


def _pipeline_error(conn, project, all_steps, steps: list[tuple[str, str]]) -> str | None:
    """Why the pipeline can't start, or None."""
    if not all_steps:
        return "This project type has no pipeline."
    blocked = [f"{step.tool}: {step.reason}" for step in all_steps if step.state == "blocked"]
    if blocked:
        return "Can't run the pipeline. " + "; ".join(blocked) + "."
    if not steps:
        return "No step of this pipeline has a tool yet."
    if core.busy(conn, project["id"]):
        return "This project already has a run in progress. Wait for it to finish."
    folder = Path(project["path"])
    if not folder.is_dir():
        return f"The project folder is missing: {folder}"
    for index, (tool, params) in enumerate(steps):
        try:
            # The first step must be able to run now. Later steps work on what
            # earlier ones make, so only their parameters are checked here.
            if index == 0:
                core.tools[tool].command_line(params, folder)
            else:
                parse_params(params)
        except ParamError as exc:
            return f"{tool}: {exc}"
    return None


def _fix_plan_step(project, run_id: int, still_running, announce: bool) -> tuple[int | None, list[str]]:
    """M2 in a plan: fix a failed tool step and run it again, here and now,
    while the plan holds the project. (the id of the run that finally
    worked, or None: the step then fails as before; the agents that made
    fixes, so a review never goes to them). `still_running()` is checked
    before each fix and retry: a stopped plan starts neither. `announce`:
    False in a whole plan, which announces itself once. Never raises."""
    fixers: list[str] = []
    try:
        config = fixretry.load_config()
        while True:
            with closing(connect(core.settings.db_path)) as conn:
                run = get_run(conn, run_id)
                row = get_project(conn, project["id"])
            if run is None or row is None or run["exit_code"] == 0:
                return (None if run is None or row is None else run_id), fixers
            if (fixretry.auto_why_not(run, engine._is_tool(run), engine._chain(run), config) is not None or engine._hub_side(run)
                    or not still_running()):
                return None, fixers
            params = engine._saved_params(run)
            if params is None:
                return None, fixers
            tool = run["agent"]
            form = engine.task_form(fixretry.fix_title(run["title"]),
                             fixretry.fix_description(tool, params, run["exit_code"], run["stdout"], run["stderr"]),
                             "code", AUTO, "", str(run_id))
            form["no_ask"], form["quiet"] = True, not announce
            fix_id, plan = engine._start_task(engine._Now(), row, form, plan_owned=True)
            if fix_id is None:
                with closing(connect(core.settings.db_path)) as conn:
                    add_note(conn, run_id, f"Automatic fix and retry didn't start: {plan['error']}")
                return None, fixers
            with closing(connect(core.settings.db_path)) as conn:
                fixed = get_run(conn, fix_id)
            if fixed is not None and fixed["agent"] not in fixers:
                fixers.append(fixed["agent"])
            if (not fixretry.should_retry(fixed) or fixretry.signs(tool, params) or tool not in core.tools
                    or not still_running()):
                return None, fixers
            again = engine.task_form(fixretry.retry_title(run["title"]), params, run["task_type"], tool, "", str(fix_id))
            again["exact_params"], again["quiet"] = True, not announce
            retry_id, plan = engine._start_task(engine._Now(), row, again, plan_owned=True)
            if retry_id is None:
                with closing(connect(core.settings.db_path)) as conn:
                    add_note(conn, fix_id, f"Fix and retry: {tool} was not run again: {plan['error']}")
                return None, fixers
            run_id = retry_id
    except Exception as exc:
        log.warning(f"fixing plan step run {run_id} failed: {exc}")
        return None, fixers


def _plans_context(project) -> dict:
    """The Plans tab and the Make a plan form: the project's plans, newest first."""
    folder = Path(project["path"])
    ids = plans.plan_ids(folder)
    return {**_plan_rows(project, ids), "plan_count": len(ids),
            "plan_error": None, "plan_description": ""}


@router.get("/projects/{project_id}/plans", response_class=HTMLResponse)
def older_plans(request: Request, project_id: int, before: int) -> HTMLResponse:
    """RV12: the next page of the Plans tab, as table rows."""
    with closing(connect(core.settings.db_path)) as conn:
        project = core.project_or_404(conn, project_id)
    ids = [number for number in plans.plan_ids(Path(project["path"])) if number < before]
    return core.templates.TemplateResponse(request, "_plan_rows.html", {"project": project, **_plan_rows(project, ids)})


def _plan_rows(project, ids: list[int]) -> dict:
    """The first page of these plans: only those are read. `older_plans`: where the next page starts."""
    page = ids[:core.ROWS_PAGE]
    return {"plans": plans.list_plans(Path(project["path"]), project["id"], page),
            "older_plans": page[-1] if len(ids) > len(page) else None}


def _plan_or_404(project, plan_id: int) -> dict:
    plan = plans.read_plan(Path(project["path"]), plan_id, project["id"])
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found")
    return plan


def _install_offers(plan: dict) -> dict[int, dict]:
    """For each pending `needs tool` step with a free catalog option that fits
    this machine: the Install button (G3) and why it isn't automatic."""
    needing = [s for s in plan["steps"] if s["verdict"] == planner.NEEDS and s.get("needs")
               and s["status"] == plans.PENDING]
    if not needing or not core.tool_health.get("installer"):
        return {}
    catalog, finder_settings = toolfinder.load_catalog(), toolfinder.load_settings()
    rules = toolfinder.load_auto_rules()
    offers = {}
    for step in needing:
        found = toolfinder.resolve(step["needs"], catalog, finder_settings, toolfinder.machine)
        if found.kind == toolfinder.FREE_FIT:
            option = found.option
            offers[step["number"]] = {
                "id": option.id,
                "label": f"Install {option.id} (free, {option.size_gb:g} GB, {option.licence or 'licence unknown'})",
                "why": toolfinder.auto_reasons(option, rules, finder_settings),
            }
    return offers


def _declinable(plan: dict) -> dict[int, str]:
    """For each pending `needs tool` step that blocks the plan because a free
    option fits (or is installed but can't run yet), and not declined: that
    option's id, for Go on without it (G5). The installer's health doesn't
    matter: declining needs no install."""
    catalog, finder = toolfinder.load_catalog(), toolfinder.load_settings()
    offers = {}
    for step in plan["steps"]:
        if (step["verdict"] == planner.NEEDS and step.get("needs") and step["status"] == plans.PENDING
                and not _fails_with_advice(plan, step)):
            found = toolfinder.resolve(step["needs"], catalog, finder, toolfinder.machine)
            if found.kind in (toolfinder.FREE_FIT, toolfinder.INSTALLED):
                offers[step["number"]] = found.option.id
    return offers


def _research_offers(plan: dict) -> dict[int, str]:
    """For each pending `needs tool` step whose catalog has no free option
    that fits or is installed: what an agent could look for (G4). Only
    while Claude Code, the agent that can search the web, is up."""
    if research.AGENT not in engine._agents_up():
        return {}
    catalog, finder = toolfinder.load_catalog(), toolfinder.load_settings()
    offers = {}
    for step in plan["steps"]:
        if step["verdict"] == planner.NEEDS and step.get("needs") and step["status"] == plans.PENDING:
            found = toolfinder.resolve(step["needs"], catalog, finder, toolfinder.machine)
            if found.kind in (toolfinder.NONE, toolfinder.NO_FIT):
                offers[step["number"]] = step["needs"]
    return offers


def _proposal_offers(project, plan: dict) -> dict[int, list[dict]]:
    """For each pending `needs tool` step: the proposals in the project's
    notes for what it needs, not in the catalog yet, each with its problems."""
    needing = {s["number"]: s["needs"] for s in plan["steps"]
               if s["verdict"] == planner.NEEDS and s.get("needs") and s["status"] == plans.PENDING}
    if not needing:
        return {}
    found = proposals.read_notes(Path(project["path"]) / research.NOTES)
    if not found:
        return {}
    catalog = toolfinder.load_catalog()
    known = {option.id for options in catalog.values() for option in options}
    offers = {}
    for number, capability in needing.items():
        for proposal in found:
            entry = proposal.entry
            if proposal.capability != capability or entry.get("id") in known:
                continue
            files = entry.get("files") if isinstance(entry.get("files"), list) else []
            size = sum(f["size_gb"] for f in files if isinstance(f, dict)
                       and proposals.is_number(f.get("size_gb")) and f["size_gb"] > 0)
            offers.setdefault(number, []).append({
                "key": proposal.key, "id": str(entry.get("id")), "capability": capability, "entry": entry,
                "what": str(entry.get("what") or ""), "licence": str(entry.get("licence") or "unknown"),
                "source": str(entry.get("source") or ""), "size_gb": size, "run_id": proposal.run_id,
                "problems": proposals.check(entry, catalog),
            })
    return offers


def _start_research(background: BackgroundTasks, project, capability: str) -> tuple[int | None, str | None]:
    """Start a G4 research run in the project: (run id, None) or (None, why not)."""
    adapter = core.adapters.get(research.AGENT)
    if adapter is None or research.AGENT not in engine._agents_up():
        return None, "Claude Code isn't available now, and it is the agent that can search the web."
    finder, rules = toolfinder.load_settings(), toolfinder.load_auto_rules()
    model = research.load_settings().model
    folder = Path(project["path"])
    catalog = toolfinder.load_catalog()
    text = research.brief(capability, toolfinder.machine(finder.comfyui_models), finder.min_free_gb,
                          rules.licences, catalog)
    with core.admission, closing(connect(core.settings.db_path)) as conn:
        core.still_there(conn, project)
        if core.busy(conn, project["id"]):
            return None, core.BUSY_ERROR
        task_id = create_task(conn, project["id"], f"Look for a free tool: {capability}",
                              f"G4 research for {capability}", "other", research.AGENT, None)
        run_id = start_run(conn, task_id, research.AGENT, model)
    runner = research.adapter_for(adapter, model, run_timeout_s(research.AGENT, core.CAPABILITIES_FILE))
    background.add_task(_research_and_record, run_id, runner, text, folder, capability)
    return run_id, None


def _research_and_record(run_id: int, runner, text: str, folder: Path, capability: str) -> None:
    """The background job: the research run, then its proposals in the notes."""
    execute_run(core.settings.db_path, run_id, runner, text, folder,
                f"G4 research for {capability}: web search and fetch only, no file edits")
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
        if run is not None:
            plans.rest_if_limited(run, load_routing(core.ROUTING_FILE)["rest_minutes"])
    if run is not None and run["exit_code"] == 0 and folder.is_dir():
        research.record(run["stdout"] or "", capability, run_id, toolfinder.load_catalog(),
                        folder / research.NOTES, plans.now())


def _plan_agents(conn, plan: dict) -> dict[str, int]:
    """How many of the plan's steps each agent has run so far."""
    given: dict[str, int] = {}
    for step in plan["steps"]:
        run = get_run(conn, step["run_id"]) if step.get("run_id") else None
        if run is not None and run["agent"] in core.adapters and run["agent"] != "ollama":
            given[run["agent"]] = given.get(run["agent"], 0) + 1
        for fixer in step.get("fixed_by", ()):       # M2: it changed the project too
            if fixer in core.adapters and fixer != "ollama":
                given[fixer] = given.get(fixer, 0) + 1
    return given


NO_REVIEWER = "Every available agent worked on this plan"


def _chosen_agent(name: str):
    """The agent (or reviewer) picked on the plan page, if it is available."""
    up = set(engine._agents_up())
    return pick_agent(name, "review", {}, {"defaults": {}, "fallback": []}, {n: n in up for n in core.health})


def _final_review_input(step: dict, plan: dict, given: dict) -> str:
    """The final review's instructions plus what the plan did, so the
    reviewer knows where to look (each run is its own commit)."""
    lines = [step["input"], "", f"The plan: {plan['description']}", "", "Its steps (hub run commits):"]
    for other in plan["steps"]:
        if other is step or other["status"] not in ("done", plans.SKIPPED):
            continue
        run = f", run {other['run_id']}" if other.get("run_id") else ""
        lines.append(f"- {other['number']}. {other['title']} ({other['worker']}{run}, {other['status']})")
    return "\n".join(lines)


def _rows_from_form(form: dict) -> list[dict]:
    """The plan page's step rows (field_<n>) plus the empty new row (field_new)."""
    keys = sorted({key.rsplit("_", 1)[1] for key in form if key.startswith("title_")},
                  key=lambda k: (k == "new", int(k) if k.isdigit() else 0))
    rows = []
    for key in keys:
        title = form.get(f"title_{key}", "").strip()
        if key == "new" and not title:
            continue
        after = [int(n) for n in form.get(f"after_{key}", "").replace(",", " ").split() if n.isdigit()]
        rows.append({
            "number": int(key) if key.isdigit() else None,
            "title": title,
            "worker": form.get(f"worker_{key}", ""),
            "input": form.get(f"input_{key}", ""),
            "reason": form.get(f"reason_{key}", ""),
            "after": after,
            "file": form.get(f"file_{key}", ""),
            "task_type": form.get(f"task_type_{key}", ""),
            "final": form.get(f"final_{key}") == "1",
            "agent": form.get(f"agent_{key}", ""),
            "needs": form.get(f"needs_{key}", ""),
            "check": form.get(f"check_{key}") == "1",       # CK3: stop for Dan's check
            "look_for": form.get(f"look_for_{key}", ""),    # AC1: what his check asks
            "shows": form.get(f"shows_{key}", ""),
            "look": form.get(f"look_{key}", ""),            # AC2: the approved look it must match
            "draws": form.get(f"draws_{key}") == "1",       # PM2: the agent draws it itself
            "delete": bool(form.get(f"delete_{key}")),
        })
    return rows


def _give_to_agent(step: dict) -> None:
    """PM2: a picture step goes to an agent that can draw, if there is one."""
    if step["worker"] in plans.WORD_TOOLS and planner.load_config().picture_agents:
        step["draws"], step["shows"] = True, planner.PICTURE
        step["input"] = ("Make the picture that these ComfyUI settings describe; image= is the picture to start from, "
                         f"out= and name= say where to save it:\n{step['input']}")
    step["worker"] = "agent"


def _try_back(project, plan_id: int, number: int, seen: str) -> str | None:
    """PM3: bring back what the try before `seen` made, from that run's
    commit. Claimed as Revert is (runs.revert_run): no run or git action meanwhile."""
    folder, revert = Path(project["path"]), core.optional("app.revert")
    if not seen.isdecimal():
        return "Which try did you look at? Reload the page."
    if revert is None:
        return "Bringing a try back needs the Revert module, which this hub doesn't have."
    with core.admission, closing(connect(core.settings.db_path)) as conn:
        if core.busy(conn, project["id"]):
            return "A run, plan, pipeline or git action is in progress. Try again when it is done."
        core.claimed.add(project["id"])
    try:
        return plans.last_try_back(folder, plan_id, project["id"], number, int(seen),
                                   lambda run_id: _restore_try(folder, revert, run_id, int(seen)))
    finally:
        with core.admission:
            core.claimed.discard(project["id"])


def _restore_try(folder: Path, revert, run_id: int, latest: int) -> tuple[str | None, str]:
    """Put back the pictures and videos of run `run_id`, with the .json beside
    each, if they are still as run `latest` left them. (Why not or None, its settings.)"""
    gone = f"What run #{run_id} made can't be found any more."
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
    settings = engine._saved_params(run) if run else None
    if not settings:
        return gone, ""
    changed = json.loads(run["files_changed"] or "[]")
    made = [Path(name) for name in outputs.check_files(folder, changed, run["stdout"], tool=True)
            if Path(name).suffix.lower() in outputs.IMAGES | outputs.VIDEOS]
    names = sorted({path.as_posix() for one in made for path in (one, one.with_suffix(".json"), Path(f"{one}.json"))}
                   | {name for name in changed if name.endswith(".json") and not name.startswith("runs/")})   # one for several
    try:
        commit, now = revert.find_commit(folder, run_id), revert.find_commit(folder, latest)
        if not made or commit is None or now is None:
            return gone, ""
        there, left = ([name for name in revert.git(folder, "ls-tree", "-r", "--name-only", "-z", tree, "--", *names)
                        .split(chr(0)) if name] for tree in (commit, now))
        if not {one.as_posix() for one in made} <= set(there):
            return gone, ""
        if not revert.git(folder, "diff", "--name-only", commit, "--", *there).strip():
            return None, settings       # they are back already (the plan couldn't be saved then)
        new = [name for name in there if name not in left and (folder / name).exists()]     # git's diff doesn't show these
        if new or revert.git(folder, "diff", "--name-only", now, "--", *there).strip():
            return "Those files changed after the latest try, so nothing was brought back.", ""
        revert.git(folder, "restore", f"--source={commit}", "--worktree", "--", *there)
    except revert.GitError as exc:
        return f"What run #{run_id} made couldn't be brought back: {exc}", ""
    return None, settings


def _answer_check(background, project, plan_id: int, step: dict, action: str, form: dict,
                  htmx: bool) -> str | None:
    """CK2: Looks good (`ok`) or Change it (`change`) on a step waiting for
    Dan's check. `seen` is the run he looked at; `change` his notes (an
    agent or Qwen step) or `input` a tool step's new name=value lines. Then
    the plan carries on: a running plan picks it up itself, a settled one
    starts again if anything can run (or it can settle), a draft runs only a
    changed step again. The page's fields carry the step's number
    (`check_change_<n>`, `check_input_<n>`): a draft's form posts every row.
    Why not, or None."""
    number = step["number"]
    seen = form.get("seen", "")
    if not seen.isdecimal():       # not isdigit(): "²" is a digit int() refuses
        return "Which try did you look at? Reload the page."
    change, new_input, picked = None, None, None
    if action == "choose":      # IP2: one of the pictures or videos that try made
        picked = form.get("picked", "")
        if picked not in [o.path for o in check_choices(project, int(seen))]:
            return "That file isn't one this step made. Reload the page."
    users = plans.picture_users(plans.read_plan(Path(project["path"]), plan_id) or {"steps": []}, number)
    if users and action in ("ok", "choose"):    # AC1: a later step can't start from "any of them", or from a video
        images = [o.path for o in check_choices(project, int(seen)) if o.kind == "image"]
        if not images and _made_a_sheet(project, int(seen)):       # PS2
            return (f"This step only made a comparison sheet, and step {', '.join(map(str, users))} starts from its "
                    "picture. Press Change it and ask for the picture saved on its own.")
        if (len(images) > 1 and action == "ok") or (images and action == "choose" and picked not in images):
            return f"{plans.PICK_FIRST}: step {', '.join(map(str, users))} starts from it."
    if action == "change":
        if step["worker"] in plans.TEXT_WORKERS:
            change = form.get(f"check_change_{number}", form.get("change", ""))
        else:
            new_input = form.get(f"check_input_{number}", form.get("input", ""))
            if step["worker"] in plans.WORD_TOOLS:      # PS1
                error, change, new_input = _words_or_input(step, form.get(f"check_change_{number}", ""), new_input,
                                                          bool(form.get("again")))
                if error:
                    return error
            try:
                parse_params(new_input)
            except ParamError as exc:
                return str(exc)
            steps = (plans.read_plan(Path(project["path"]), plan_id) or {"steps": []})["steps"]
            why = repaint.problem(new_input, step, steps, change or "")
            if why and not (change and engine.picture_helpers()):      # PS3; PM3: one that can look picks another workflow
                return f"{why}."
    error, plan = plans.answer_check(Path(project["path"]), plan_id, project["id"], step["number"],
                                     int(seen), change, new_input, picked)
    if not error:
        _judge_at_check(project["id"], int(seen), action != "change", change or "")
    if error or plan["status"] == plans.RUNNING:
        return error
    draft = plan["status"] == plans.DRAFT
    if (draft and action != "change") or (not draft and not plans.can_carry_on(plan)):
        return None     # nothing to run: another check or a failed step still holds the rest
    error = _start_plan(background, project, plan_id, plan, single=number if draft else None, htmx=htmx,
                        read_as=plans.fingerprint(plan))
    if not error:
        return None
    # The answer is saved either way: a draft's step waits for its Run, a plan for Carry on (CK3).
    then = f"Press Run on step {number}." if draft else "Press Carry on."
    return f"Your answer is saved, but the step didn't start: {error} {then}"


def _judge_at_check(project_id: int, run_id: int, accepted: bool, reason: str) -> None:
    """RV9: his answer at a check is his word on that run too (RV8). One he
    gave on the run's page stays, reason and all, unless this one differs.
    The plan goes on even if this can't be saved: the run's page has the
    buttons."""
    try:
        with closing(connect(core.settings.db_path)) as conn:
            run = get_run(conn, run_id)
            if (run is not None and run["project_id"] == project_id and engine._can_judge(run)
                    and run["accepted"] != int(accepted)):
                judge(conn, run_id, accepted, reason, run["accepted"])
    except sqlite3.Error as exc:
        log.warning(f"the answer at the check was not kept on run {run_id}: {exc}")


def _words_or_input(step: dict, words: str, typed: str, again: bool = False) -> tuple[str | None, str | None, str]:
    """PS1: what Dan wrote at a ComfyUI step's check: (why not, his plain words
    or None, the settings). The phone sends one text as both. `again` (PM3):
    Try again for me, so no words means he just doesn't like it."""
    words, typed = words.strip(), typed.strip()
    if again and not words:
        words = picture_help.BETTER
    if not words:
        return None, None, typed
    if tool_rewrite.is_params(words):       # settings, not words: the phone's replace, the page's go on top
        both = words != typed and tool_rewrite.is_params(typed)
        return None, None, tool_rewrite.apply(typed, parse_params(words)) if both else words
    if not engine.picture_helpers():
        if not engine._qwen_up():
            return ("Ollama is not running, so Qwen can't read plain words, and no agent that can look is available. "
                    "Start Ollama and try again, or edit the settings (one name=value per line)."), None, typed
        if words == picture_help.BETTER:
            return "No agent that can look at it is available. Say what is wrong with it, and Qwen will try.", None, typed
    return None, words, step["input"] if typed in ("", words) else typed


def _made_a_sheet(project, run_id: int) -> bool:
    folder, files = _check_files(project, run_id)
    return any(outputs.is_sheet(rel) and (folder / rel).is_file() for rel in files)


def check_choices(project, run_id: int) -> list:
    """IP2: the pictures and videos run `run_id` made that a check can pick one of
    (outputs.Output items; none for a run that isn't this project's)."""
    return outputs.choices(*_check_files(project, run_id))


def _check_files(project, run_id: int) -> tuple[Path, list[str]]:
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
    folder = Path(project["path"])
    if run is None or run["project_id"] != project["id"]:
        return folder, []
    return folder, outputs.check_files(folder, json.loads(run["files_changed"] or "[]"),
                                       run["stdout"], tool=run["agent"] in core.tools)


def _run_one_step(background: BackgroundTasks, project, plan_id: int, plan: dict,
                  number: int, htmx: bool) -> str | None:
    """Run one step of a draft (v0.4 W4): checked again first, and only
    once the steps it waits for are done. Why not, or None."""
    if plan["status"] != plans.DRAFT:
        return "Only a step of a draft runs on its own; this plan is approved."
    read_as = plans.fingerprint(plan)
    try:   # tools may have stopped or started since the plan was saved
        plans.recheck(plan, plans.raw_steps(plan), engine._plan_checker(project))
    except planner.PlanError as exc:
        return str(exc)
    if not plans.write_keeping_declined(Path(project["path"]), plan_id, project["id"], plan, read_as):
        return DRAFT_CHANGED
    read_as = plans.fingerprint(plan)       # as just written
    step = next((s for s in plan["steps"] if s["number"] == number), None)
    waits = plans.can_run_alone(plan, step) if step else []
    if waits:
        return f"Step {number} waits for step {', '.join(map(str, waits))}. Run that first."
    if waits is not None:
        note = f": {step['note']}" if step and step["verdict"] in (planner.BLOCKED, planner.NEEDS) else ""
        return f"Step {number} can't run now{note}."
    step["status"] = plans.PENDING
    step.pop("install_tried", None)
    return _start_plan(background, project, plan_id, plan, single=number, htmx=htmx, read_as=read_as)


def _start_plan(background: BackgroundTasks, project, plan_id: int, plan: dict,
                single: int | None = None, htmx: bool = False, expect: str | None = None,
                read_as: str | None = None) -> str | None:
    """Mark the plan running and start it in the background; why not, or
    None. `read_as` (the web) or `expect` (the phone): the fingerprint of the
    plan as read; it starts only if the saved plan is still that one. With `single`, only that step runs and the plan stays a draft.
    A step that installs a tool by itself (G3b) starts only from the plan
    page (`htmx`), never from a cross-site form."""
    folder = Path(project["path"])
    installs = [s for s in plan["steps"] if s.get("install") and s["status"] == plans.PENDING
                and (single is None or s["number"] == single)]
    if installs and not htmx:
        return "A step here installs a tool by itself: start it from the plan page."
    with core.admission:
        if instance.quitting.is_set():      # under the lock, like _busy()
            return "Agent Hub is stopping."
        hub_error = core.hub_why_not(project)       # M3: before the plan claims the project
        if hub_error:
            return hub_error
        with closing(connect(core.settings.db_path)) as conn:
            core.still_there(conn, project)
            if (project_is_busy(conn, project["id"]) or pipeline.is_active(project["id"])
                    or project["id"] in core.claimed):
                return core.BUSY_ERROR
        if not plans.claim(project["id"]):
            return "This project is already running a plan."
    plan["status"] = plans.RUNNING
    plan.pop("summary_run", None)       # R5: a run again gets its own summary, or none
    plan.pop("summarizing", None)
    if single is not None:
        plan["single"] = single
    if not plans.start_unchanged(folder, plan_id, project["id"], plan, expect if expect is not None else read_as):
        return "The plan changed meanwhile (approved, edited or a free tool declined). Check it and start it again."
    background.add_task(plans.finish, core.settings.db_path, project["id"], folder, plan_id,
                        lambda step, plan: _prepare_step(project, step, plan, plan_id),
                        lambda: core.rescan(project["id"], folder),
                        load_routing(core.ROUTING_FILE)["rest_minutes"],
                        lambda settled: _summarize_plan(project, folder, plan_id, settled),
                        lambda failed_run, still_running, announce:
                            _fix_plan_step(project, failed_run, still_running, announce))
    return None


def _summarize_plan(project, folder: Path, plan_id: int, plan: dict) -> int | None:
    """R5: in Summary style, one short run on the planner's (cheap) model sums
    up a settled plan from its steps' reports. Its run id, or None (Detailed
    style, no agent, or anything going wrong: the plan page then shows the
    steps as before). Never raises; runs on the plan's own thread."""
    run_id = None
    try:
        if reports.load(core.REPORTS_FILE).style != "summary":
            return None
        # The steps' output is in the brief: only an agent that can run with
        # no way to change anything may read it.
        no_read_only = {name for name, adapter in core.adapters.items() if adapter.read_only_args is None}
        route = engine._route_agent_step(project, "docs", no_read_only)
        if route.agent is None:
            return None
        config = planner.load_config()
        model = config.models.get(route.agent)
        if model not in model_choices(route.agent, core.CAPABILITIES_FILE):
            model = run_model(route.agent, core.CAPABILITIES_FILE)
        with closing(connect(core.settings.db_path)) as conn:
            steps = []
            for step in plan["steps"]:
                run = get_run(conn, step["run_id"]) if step.get("run_id") else None
                steps.append({"number": step["number"], "title": step["title"], "worker": step["worker"],
                              "status": step["status"], "note": step.get("note", ""),
                              "report": reports.step_report(run["stdout"]) if run is not None else ""})
            brief = reports.plan_summary_brief(plan.get("description", ""), plan["status"], steps)
            if core.adapters[route.agent].extra_rule:
                brief = "\n\n".join([brief, core.adapters[route.agent].extra_rule])
            adapter = copy.copy(core.adapters[route.agent])
            adapter.run_args = list(adapter.read_only_args)
            adapter.run_timeout_s = run_timeout_s(route.agent, core.CAPABILITIES_FILE)
            adapter.model = model
            task_id = create_task(conn, project["id"], f"Plan {plan_id}: summary", plans.summary(plan),
                                  "docs", AUTO, plan.get("last_run_id"))
            run_id = start_run(conn, task_id, route.agent, model)
        execute_run(core.settings.db_path, run_id, adapter, brief, folder,
                    f"sums up plan {plan_id}, read-only; {route.reason}", announce=False)
        return run_id
    except Exception as exc:    # a summary is a nicety: never let it stop the plan settling
        log.warning(f"plan {plan_id}'s summary failed: {exc}")
        if run_id is not None:      # recorded but never finished: don't leave the project busy
            try:
                with closing(connect(core.settings.db_path)) as conn:
                    if get_run(conn, run_id)["finished_at"] is None:
                        fail_run(conn, run_id, f"the plan summary failed ({exc})")
            except Exception:
                pass
        return None


def _prepare_step(project, step: dict, plan: dict, plan_id: int = 0):
    """What runs a plan step: (runner, text, asked, agent, model, note)."""
    folder = Path(project["path"])
    worker = step["worker"]
    if worker == planner.NO_WORKER and step.get("needs"):
        return _prepare_needs_step(project, step, plan)
    gone = look.missing(folder, step) if worker != planner.OLLAMA else ""
    if gone:        # AC2: never on without what it must match
        raise plans.StepError(f"Must match your approved look {gone}, which isn't locked any more: "
                              f"lock a picture as {gone} (Assets tab), then Retry")
    settings_quality = quality.load(core.QUALITY_FILE)
    position = settings_quality.pick(plan.get("quality"))
    if worker not in (planner.AGENT, planner.OLLAMA) and worker not in core.tools:
        # A tool step never falls through to an agent (that would spend tokens).
        raise plans.StepError(f"{worker} is not a hub tool any more (recipes.yaml changed?); press Recheck")
    if worker in core.tools:
        # AC1: from the input it runs with now: an edit may have made it report-only.
        step["shows"] = planner.PICTURE if engine._makes_pictures(worker, step["input"]) else ""
        route = pick_tool(worker, core.tool_health, engine._drivers(project, worker))
        if route.agent is None:
            raise plans.StepError(route.reason)
        approved = look.named(folder, step.get("look"))
        step["matched"] = [(one.name, one.path) for one in look.for_step(folder, step)]
        text = look.with_current(folder, step_pictures(project, step["input"], plan), approved)
        why = repaint.problem(step["input"], step, plan["steps"], step.get("change") or "", _start_image(text))
        if why and not (step.get("change") and engine.picture_helpers()):         # PS3: with the picture it really starts from; also a plan approved before the hub checked
            raise plans.StepError(why)
        params = settings_quality.tool_params(worker, text, position)
        note = f"{route.reason}; quality: {position}"
        if approved and hasattr(core.tools[worker], "with_look"):      # AC2: text alone would draw something new
            asked = params
            try:
                params = core.tools[worker].with_look(params, approved.path, folder)
            except ParamError as exc:
                raise plans.StepError(f"Must match your approved look {approved.name}, but {exc}. Or, before the plan "
                                      "starts, set Must match to None of them") from exc
            note += f"; starts from your approved look {approved.name}" if params != asked else ""
        if step.get("change") and worker in plans.WORD_TOOLS:
            asked = f"{tool_rewrite.ASKED}{' '.join(step['change'].split())}\n{params}"
            return (_with_words(step, plan, plan_id, folder, params), asked, worker, worker, None,
                    f"{note}; your words, read by {next(iter(engine.picture_helpers()), 'Qwen')}")
        return core.tool_for_run(worker), params, worker, worker, None, note
    with closing(connect(core.settings.db_path)) as conn:
        assets = list_assets(conn, project["id"])
        if worker == "ollama":
            return _prepare_qwen_step(step, folder, assets, plan)
        given = _plan_agents(conn, plan)
        # A review never goes to the agent that wrote what it reviews; the
        # plan's final review, to none that worked on the plan (W2).
        authors = set()
        if step.get("final"):
            authors = set(given)
        elif step["task_type"] == "review":
            for other in plan["steps"]:
                if other["number"] in step["after"]:
                    authors.update(other.get("fixed_by", ()))     # M2: a fix wrote part of it
                if other["number"] in step["after"] and other.get("run_id"):
                    run = get_run(conn, other["run_id"])
                    if run is not None:
                        authors.add(run["agent"])
    picked = step.get("agent") or (step.get("reviewer") if step.get("final") else None)
    if step.get("draws"):       # PM2: only one that can
        picked = engine.drawer(picked or "")
        if picked is None:
            back = "; ".join(f"{name} has no pictures left until about {until.astimezone():%H:%M}"
                             for name, until in limits.no_pictures().items())
            raise plans.StepError("No agent that can draw is available "
                                  f"({back or ' or '.join(planner.load_config().picture_agents) or 'none is set'}). "
                                  "Retry when one is")
    route = _chosen_agent(picked) if picked else None
    if route is not None and route.agent is not None:
        authors = set()                 # you picked it, knowing who worked on the plan
    else:
        route = engine._route_agent_step(project, step["task_type"], authors, given)
        if picked:
            route.skipped.insert(0, f"{picked} (picked on the plan page) is unavailable")
    if route.agent is None:
        if "usage limit" in route.reason:
            raise plans.StepError(f"{route.reason[:1].upper()}{route.reason[1:]}: Retry with one below.")
        if step.get("final") and authors and engine._agents_up():
            raise plans.StepError(f"{NO_REVIEWER} ({', '.join(sorted(authors))}). "
                                  "Pick who reviews it below.")
        extra = f" other than {', '.join(sorted(authors))}" if authors else ""
        raise plans.StepError(f"No agent{extra} is available. Check the CLIs, then press Recheck.")
    model = _step_model(step, route.agent, position)
    step["matched"] = [(one.name, one.path) for one in look.for_step(folder, step)]      # AC2: what its check compares with
    text = _final_review_input(step, plan, given) if step.get("final") else step["input"]
    text += _draw_request(step, folder) + _change_request(step) + picks_for(step, plan) + _look_request(step, folder) + _overview_request(step, plan_id, folder)
    # The plan's last runs: what came just before; for a change (CK2), the try Dan checked and its own thread.
    follows = step.get("redo_of") or plan.get("last_run_id")
    with closing(connect(core.settings.db_path)) as conn:
        thread = thread_for(conn, follows, PLAN_THREAD_RUNS) if follows else []
    project_type = load_types(core.TYPES_DIR).get(project["type"], {})
    brief = build_brief(step["title"], text, folder, assets,
                        budget_for(route.agent, core.CAPABILITIES_FILE), thread,
                        engine._output_rules(route.agent),     # R5: in Summary style, each step sums itself up
                        project_type.get("checklist"),
                        tool_guides(core.tools, project_type.get("tools"), f"{step['title']}\n{text}"))
    adapter = copy.copy(core.adapters[route.agent])
    adapter.run_timeout_s = run_timeout_s(route.agent, core.CAPABILITIES_FILE)
    adapter.model = model
    if engine._agent_tools_on(folder):
        mcp_config.refresh(folder)
        adapter.run_args = [*adapter.run_args, *mcp_config.agent_args(route.agent, folder)]
    engine._grant_access(adapter, route.agent, project)
    notes = [route.reason, *route.skipped, f"quality: {'best, for a change to a picture' if _art_change(step) else position}"]
    if authors and step.get("final"):
        notes.append(f"not {', '.join(sorted(authors))}: they worked on this plan")
    elif authors:
        notes.append(f"not {', '.join(sorted(authors))}: it wrote what this reviews")
    elif picked == route.agent:
        notes.append(f"{'reviewer' if step.get('final') else route.agent} picked on the plan page")
    return adapter, brief.text, AUTO, route.agent, model, "; ".join(notes)


def _declined(plan: dict, step: dict) -> bool:
    """Dan chose to go on without the free option for what this step needs (G5)."""
    return bool(step.get("needs")) and step["needs"] in plan.get("declined", [])


def _fails_with_advice(plan: dict, step: dict) -> bool:
    """A `needs tool` step that will fail with paid-service advice (G5), not block."""
    return bool(step.get("no_free")) or _declined(plan, step)


def _prepare_needs_step(project, step: dict, plan: dict):
    """A step that needs a tool (G3b): if its catalog option is installed and
    ready, it becomes that tool's step; else, once per run of the plan, the
    installer runs first (the rules are checked again now), and the step is
    prepared again after it."""
    catalog, finder, workflow_found = engine._needs_finder(Path(project["path"]))
    found = toolfinder.resolve(step["needs"], catalog, finder, toolfinder.machine, workflow_found)
    drivers = engine._hub_tools(project)
    route = engine._installed_route(found, drivers)
    if route is not None:
        step["uses"], step["given_input"] = found.option.id, step["input"]
        step["worker"], step["input"] = route[0], engine._with_params(route[1], step["input"])
        step["verdict"], step["note"] = planner.OK, f"uses {found.option.id}, installed"
        return _prepare_step(project, step, plan)
    if step.get("install_tried"):
        raise plans.StepError(f"{step['install_tried']} was installed, but this step still has no worker: "
                              f"{found.note(step['needs'])}")
    declined = _declined(plan, step)
    if declined or found.kind in (toolfinder.NONE, toolfinder.NO_FIT):     # G5: no free way
        raise plans.StepError(toolfinder.paid_advice(step["needs"], found, declined))
    reasons = engine._auto_reasons(found, drivers, workflow_found)
    if not reasons and found.option.id != step.get("install"):
        reasons = [f"the catalog now offers {found.option.id}, not {step.get('install') or 'an install'}"]
    if reasons:
        why = ", ".join(reasons) if found.kind == toolfinder.FREE_FIT else found.note(step["needs"])
        raise plans.StepError(f"needs a tool for {step['needs']}, and it can't be installed by itself now: "
                              f"{why}. Install it from the plan page, or pick a worker")
    option = found.option
    step["phase"], step["install_tried"] = "install", option.id
    # action=auto: the installer checks the rules again under its lock (the day's limit may have filled)
    return (core.tool_for_run("installer"), f"id={option.id}\naction=auto", "installer", "installer", None,
            f"installs {option.id} first (automatic install, {option.size_gb:g} GB, free)")


CHANGE_ANSWER_CHARS = 4000      # CK2: how much of Qwen's last answer goes into its redo


def picks_for(step: dict, plan: dict) -> str:
    """IP2: the pictures and videos Dan picked at the checks of the steps this one
    waits for, directly or through others, for its brief ("" if none)."""
    by_number = {s["number"]: s for s in plan["steps"]}
    before, todo = set(), list(step.get("after") or ())
    while todo:
        number = todo.pop()
        if number not in before and number in by_number:
            before.add(number)
            todo.extend(by_number[number].get("after") or ())
    picked = [by_number[n] for n in sorted(before)
              if by_number[n].get("picked") and not outputs.is_sheet(by_number[n]["picked"])]
    if not picked:
        return ""
    lines = "\n".join(f"- step {s['number']} ({s['title']}): {s['picked']}" for s in picked)
    return ("\n\nDan checked what these steps made and picked one file each. "
            f"Use the one he picked, not the others:\n{lines}")


def _art_change(step: dict) -> bool:
    """AC3: Dan's notes on a picture he checked."""
    return bool(step.get("change")) and step.get("shows") == planner.PICTURE


def _step_model(step: dict, agent: str, position: str) -> str | None:
    """The model for an agent step: a change to a picture gets the best (AC3)."""
    return engine._quality_model(agent, "best" if _art_change(step) else position)


def _look_request(step: dict, folder: Path) -> str:
    """AC2: which approved look this step must match, when it says ("" if not)."""
    approved = look.named(folder, step.get("look"))
    if approved:
        return (f"\n\nWhat you make here must match the approved look {approved.name}: open {approved.path} first "
                "and work from it.")
    if (step.get("look") or "").strip().casefold() == look.NONE and look.looks(folder):
        return "\n\nWhat you make here shows none of the approved looks, so it needn't match them."
    return ""


def _overview_request(step: dict, plan_id: int, folder: Path | None = None) -> str:
    """AC1: asks an agent for the one picture Dan's check will show. Its name
    is this plan's, step's and try's own, so no other run overwrites it."""
    if not step.get("check") or step.get("shows") != planner.PICTURE:
        return ""
    path = f"assets/previews/plan_{plan_id}_step_{step['number']}_try_{len(step.get('tries') or ()) + 1}_overview.png"
    approved = look.for_step(folder, step) if folder else []
    beside = (f"the approved look it must match ({', '.join(one.path for one in approved)}) beside it at the same size"
              if approved else "the picture it must match beside it if there is one")
    asked = f" He will be asked: {step['look_for']}" if step.get("look_for") else ""
    return ("\n\nDan checks the result by looking at one picture, not at code or loose files." + asked +
            f"\nSave that picture as {path}: the finished result as it "
            "looks in use (real colours, not masks or single layers), large enough to judge, with a short label "
            f"under each part, and {beside}. That picture is only for comparing: save each finished "
            "picture as its own file too, because later steps start from those. End your "
            f"report with the line CHECK PICTURE: {path}\nIf you can't make the real result, say why, save no "
            "picture and leave that line out: never a placeholder.")


def _change_request(step: dict, with_answer: bool = False) -> str:
    """CK2: what Dan asked to change after checking the step's last try, for
    the brief ("" if nothing). An agent sees that try in its thread; Qwen has
    no thread, so `with_answer` adds the try's answer (cut to
    CHANGE_ANSWER_CHARS)."""
    if not step.get("change") or not step.get("redo_of"):
        return ""
    previous = ""
    if with_answer:
        with closing(connect(core.settings.db_path)) as conn:
            run = get_run(conn, step["redo_of"])
        answer = plans.unfence((run["stdout"] if run else "") or "")
        if answer:
            cut = "\n[... cut here; the rest is as you wrote it]" if len(answer) > CHANGE_ANSWER_CHARS else ""
            previous = f"\n\nYour last answer was:\n{answer[:CHANGE_ANSWER_CHARS]}{cut}"
    return (f"{previous}\n\nDan checked what this step made (run #{step['redo_of']}) and wants changes:\n"
            f"{step['change']}\nChange what was made to match. Keep everything he didn't ask to change."
            + (" Compare your result with the picture he checked before you finish: the change must be plain to "
               "see, and nothing else worse." if _art_change(step) else ""))


def _with_words(step: dict, plan: dict, plan_id: int, folder: Path, params: str):
    """PS1, PM3: the step's tool, run with the settings made of Dan's words."""
    if not engine.picture_helpers() and not engine._qwen_up():
        raise plans.StepError("Ollama is not running, so Qwen can't read your change; start it, then Retry")
    source = _start_image(params)
    return engine.with_words(step["worker"], step["change"], step["input"], folder, params, step.get("redo_of"),
                             use=lambda text: plans.note_settings(folder, plan_id, step["number"], text),
                             check=lambda text: repaint.problem(text, step, plan["steps"], source=source),
                             save=lambda text: plans.save_input(folder, plan_id, step["number"], text),
                             tries=[run_id for run_id in step.get("tries") or () if run_id != step.get("redo_of")],
                             looks=look.for_step(folder, step))


def _draw_request(step: dict, folder: Path) -> str:
    """PM2: how an agent draws with its own picture tool (the wording that kept the GagaBall hero himself)."""
    if not step.get("draws"):
        return ""
    approved = look.for_step(folder, step)
    reference = f"the approved look ({', '.join(one.path for one in approved)})" if approved else "the picture it must match"
    return (f"\n\nDraw this with your built-in image generation tool. Give the tool {reference} as the reference picture "
            "every time, never one of your own earlier results. Don't draw it, or patch it together, with a script. If you "
            "have no image tool, or it can't take a reference picture, say so and stop: never a placeholder.\n"
            "In every prompt say: one character, the whole body, nothing cut off; the same head size, face, hair, build, "
            "clothes, colours, outline and art style as the reference; only what this step asks for changes; the arm and "
            "leg on the far side slightly darker; a plain flat bright magenta background with no shadow or motion lines.\n"
            "Look at each picture yourself. If the wrong arm or leg is in front, or it doesn't look like the same "
            "character, draw it again, up to 3 tries, and name any that are still wrong. Then use a script to remove the "
            "magenta and match the approved look's exact colours, square size and scale, with the head and eyes the same "
            "in every picture. For an animation, also save a looping GIF.")


def _prepare_qwen_step(step: dict, folder: Path, assets, plan: dict):
    """A Qwen step: Ollama answers; with `file`, the answer is written there."""
    if not core.health.get("ollama") or "ollama" not in core.adapters:
        raise plans.StepError("Ollama is not running; start it, or give this step to an agent (uses tokens)")
    adapter = copy.copy(core.adapters["ollama"])
    adapter.run_timeout_s = run_timeout_s("ollama", core.CAPABILITIES_FILE)
    adapter.model = run_model("ollama", core.CAPABILITIES_FILE)
    text = step["input"] + _change_request(step, with_answer=True) + picks_for(step, plan)
    if step.get("file"):
        text += f"\n\nReply with only the full text for {step['file']}: no path line, no fence."
    brief = build_brief(step["title"], text, folder, assets, budget_for("ollama", core.CAPABILITIES_FILE),
                        (), adapter.output_rules or OUTPUT_RULES, with_look=False)
    runner = plans.AfterRun(adapter, plans.write_answer(step["file"])) if step.get("file") else adapter
    return runner, brief.text, "ollama", "ollama", adapter.model, "Qwen, no tokens"


def _plan_page_context(project, plan_id: int) -> dict:
    """The plan page: its steps, what each will cost, and what can be done."""
    plan, summarizing = plans.read_summarizing(Path(project["path"]), plan_id, project["id"])
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found")
    settings_quality = quality.load(core.QUALITY_FILE)
    position = settings_quality.pick(plan.get("quality"))
    costs = {}
    with closing(connect(core.settings.db_path)) as conn:
        given = _plan_agents(conn, plan)
        going = run_in_progress(conn, project["id"]) if plans.is_active(project["id"]) else None
    for step in plan["steps"]:
        if step["worker"] == planner.NO_WORKER:
            if step.get("needs") and _fails_with_advice(plan, step):
                costs[step["number"]] = "no free tool: fails with paid-service advice (no tokens)"
            elif step.get("install"):
                costs[step["number"]] = f"will install {step['install']} first (free), then no tokens"
            else:
                costs[step["number"]] = "no worker yet"
            continue
        if step["worker"] != "agent":
            costs[step["number"]] = "no tokens"
            continue
        if step.get("run_id"):
            costs[step["number"]] = "uses tokens: see its run"
            continue                    # already ran: counted in `given`
        # What the router would pick now, counting earlier steps' picks,
        # so the page shows how the plan spreads.
        picked = step.get("agent") or (step.get("reviewer") if step.get("final") else None)
        if step.get("draws"):       # PM2
            picked = engine.drawer(picked or "")
            if picked is None:
                costs[step["number"]] = "uses tokens: no agent that can draw is available now"
                continue
        route = _chosen_agent(picked) if picked else None
        if route is None or route.agent is None:        # not picked, or the pick is down
            final = step.get("final")
            route = engine._route_agent_step(project, "review" if final else step["task_type"],
                                      set(given) if final else frozenset(), given)
            if final and route.agent is None and given and engine._agents_up():
                costs[step["number"]] = ("uses tokens: every available agent will have worked on "
                                         "this plan, so it will stop and ask you who reviews it")
                continue
        if route.agent:
            given[route.agent] = given.get(route.agent, 0) + 1
        model = _step_model(step, route.agent, position) if route.agent else None
        chosen = ", picked" if picked and route.agent == picked else ""
        costs[step["number"]] = (f"uses tokens: {route.agent} ({model or 'its default model'}){chosen}"
                                 if route.agent else "uses tokens: no agent is available now")
    finals = [s for s in plan["steps"] if s.get("final") and s["status"] != plans.DROPPED]
    summary = None      # R5: the plan's summary run, in Summary style
    if plan.get("summary_run") and reports.load(core.REPORTS_FILE).style == "summary":
        with closing(connect(core.settings.db_path)) as conn:
            run = get_run(conn, plan["summary_run"])
        if run is not None and run["project_id"] == project["id"] and run["exit_code"] == 0:
            summary = reports.parse_summary(run["stdout"])
    reply_to, reply_next = (None, []) if summarizing else _plan_reply_target(project, plan, plan_id)
    return {
        "project": project,
        "plan_id": plan_id,
        "plan": plan,
        **engine._reply_context(reply_to),       # AC3
        "summary": summary,
        # Settled, its summary still being written (and not left over from a restart).
        "summarizing": summarizing,
        "costs": costs,
        "installs": _install_offers(plan),
        "declined": plan.get("declined", []),
        "declinable": _declinable(plan) if plan["status"] == plans.DRAFT else {},
        "research": _research_offers(plan) if plan["status"] == plans.DRAFT else {},
        "proposals": _proposal_offers(project, plan) if plan["status"] == plans.DRAFT else {},
        "agents_up": engine._agents_up(),
        "picture_helper": next(iter(engine.picture_helpers()), ""),     # PM3: who looks at a picture he doesn't like
        "no_reviewer": NO_REVIEWER,
        "review_warning": (finals and plan["status"] == plans.DRAFT and len(engine._agents_up()) < 2),
        "waiting": {s["number"]: plans.waiting_on(plan, s) for s in plan["steps"]
                    if s["status"] == plans.PENDING},
        "run_alone": {s["number"]: plans.can_run_alone(plan, s) for s in plan["steps"]},
        "workers": ["agent", "ollama", *(name for name, d in engine._hub_tools(project).items() if "hub" in d)],
        "task_types": TASK_TYPES,
        "looks": look.looks(Path(project["path"])),     # AC2: what a step can be told to match
        "quality_positions": quality.POSITIONS,
        "quality_position": position,
        "quality_default": settings_quality.default,
        "plan_error": None,
        # C2: the plan as a chat; the bar replies to this run (see `_plan_reply_target`).
        "goal": chat.request_only(plan.get("description", "")),
        "reply_to": reply_to,
        "reply_next": reply_next,
        "step_running": _step_running(plan),
        "going": going,         # RV7: the run Stop ends now: the step's, its fix's or the summary's
        "stopping": going is not None and stopping.asked(going),
        "you_stopped": plans.was_stopped(plan),
        "carry_on": plans.can_carry_on(plan) and not plans.is_active(project["id"]),     # CK3
    }


def _plan_reply_target(project, plan: dict, plan_id: int) -> tuple[dict | None, list]:
    """(the run a reply to a settled plan follows up, the runs that already
    did): its summary run if that worked, else the step that ran last (the
    highest run id: steps can run out of order), as long as the run is this
    project's and finished. (None, []) while the plan is a draft or running,
    or a stopped plan's step is still finishing. The summary run is never
    shown as a reply to the step it follows."""
    if plan["status"] not in (plans.DONE, plans.ATTENTION, plans.STOPPED) or _step_running(plan):
        return None, []
    ran = sorted((s["run_id"] for s in plan["steps"] if s.get("run_id")), reverse=True)
    planner_run = plan_id           # no step ran: reply to the run that planned it
    summary_title = f"Plan {plan_id}: summary"     # as `_summarize_plan` names its task
    with closing(connect(core.settings.db_path)) as conn:
        for run_id in ([plan["summary_run"]] if plan.get("summary_run") else []) + ran + [planner_run]:
            run = get_run(conn, run_id) if run_id else None
            if (run is not None and run["project_id"] == project["id"] and run["finished_at"] is not None
                    and not engine._is_tool(run) and run["agent"] != ideas.NOTE_AGENT
                    and (run_id != plan.get("summary_run") or run["exit_code"] == 0)):
                # A summary run (even one that failed before it was saved) is no reply.
                after = [r for r in followed_by(conn, run_id)
                         if r["id"] != plan.get("summary_run") and r["title"] != summary_title]
                return dict(run), after
    return None, []


def _step_running(plan: dict) -> bool:
    """A step still going: after Stop, the plan says stopped while it finishes.
    A step whose run has ended (or was failed at a restart) no longer counts."""
    going = [s["run_id"] for s in plan["steps"] if s["status"] == plans.RUNNING and s.get("run_id")]
    if not going:
        return any(s["status"] == plans.RUNNING and not s.get("run_id") for s in plan["steps"]) \
            and plan["status"] == plans.RUNNING
    with closing(connect(core.settings.db_path)) as conn:
        return any((run := get_run(conn, run_id)) is not None and run["finished_at"] is None for run_id in going)
