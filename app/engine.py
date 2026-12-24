"""The run engine (RV16): pick the agent or tool and model, build the brief,
record the task and run, and start it in the background. Tasks, plans,
pipelines, social runs, Fix and retry, answers and the phone all start runs
here; the route modules only check the request and call in."""

import copy
import json
import subprocess
import threading
from contextlib import closing
from html import escape
from pathlib import Path

from fastapi import BackgroundTasks, HTTPException
from fastapi.responses import HTMLResponse

from app import access, art_reply, chat, core, fixretry, hub_project, hub_report, hub_tests, ideas, instance, inventory, limits, look, mcp_config, outputs, picture_help, pipeline, planner, plans, quality, reports, stopping, tool_rewrite, toolfinder, watch
from app.plain_change import WithWords
from app.adapters import model_choices, run_model, run_timeout_s
from app.assets import list_assets, scan_project
from app.db import connect, TASK_TYPES
from app.heavy_lock import run_with_lock
from app.log import log
from app.packer import budget_for, build_brief, OUTPUT_RULES
from app.projects import get_project, load_types
from app.router import AUTO, load_routing, pick_agent, pick_tool
from app.runs import add_note, answering_run, create_task, execute_run, fail_run, followed_by, get_run, QUESTIONS, retried_as, start_run, thread_for, was_cut_off
from app.tools import can_drive, help_text, timeout_s, tool_guides
from app.tools.base import ParamError, parse_params


def task_form(title: str, description: str = "", type: str = "code", agent: str = AUTO,
              model: str = "", follows: str = "", quality: str = "") -> dict:
    """A task form with the web form's defaults, for callers without one (the
    phone bot, PA1). Agent `auto` lets routing choose."""
    return {"title": title, "description": description, "type": type, "agent": agent,
            "model": model, "follows": follows, "quality": quality}


def _start_task(background: BackgroundTasks, project, form: dict,
                expect_agent: str | None = None, answers: int | None = None,
                plan_owned: bool = False) -> tuple[int | None, dict]:
    """Create the task and start its run in the background: (run id, plan),
    or (None, plan) with plan["error"] saying why not. `form` is a full task
    form (see `task_form()`); `background` is anything with FastAPI's
    `add_task(fn, *args)`, so it also works outside a request. Raises
    HTTPException(404) if the project was deleted or moved meanwhile.
    `expect_agent` (the phone's Start): refuse if routing now picks another.
    `answers`: the run whose questions this task answers (R3).
    `plan_owned`: a running plan holds the project and starts this run itself
    (M2's fix of a failed step), so its busy state doesn't count."""
    project_id = project["id"]
    description = form.get("words") or form["description"]      # PM3: what he said, not the settings it changes
    with closing(connect(core.settings.db_path)) as conn:
        plan = _plan_task(conn, project, form)
        if not plan["error"] and watch.is_watch_only(get_project(conn, project_id)):
            plan["error"] = core.WATCH_ONLY_ERROR
        if not plan["error"] and not plan_owned and core.busy(conn, project_id):
            plan["error"] = core.BUSY_ERROR
        chosen = plan["route"].agent if plan["route"] is not None else form["agent"]
        if not plan["error"] and expect_agent is not None and chosen != expect_agent:
            plan["error"] = f"{ROUTE_CHANGED} now {chosen}, not {expect_agent}. Send it again."
        if plan["error"]:
            return None, plan
        route = plan["route"]
        # Resolved before the run is recorded: a Recheck may reload recipes meanwhile.
        runner = core.tools.get(route.agent) or core.adapters.get(route.agent)
        if runner is None:
            return None, plan | {"error": f"{route.agent} is gone (recipes.yaml changed?). Press Recheck."}
        # A tool gets the task's parameters (with the quality setting's), not a packed brief.
        text = plan["brief"].text if plan["brief"] is not None else plan["params"]
        follows = plan["followed"]["id"] if plan["followed"] is not None else None
        with core.admission:
            core.still_there(conn, project)
            if not plan_owned and core.busy(conn, project_id):
                return None, plan | {"error": core.BUSY_ERROR}
            task_id = create_task(conn, project_id, plan["task_title"], description, form["type"], form["agent"], follows)
            run_id = start_run(conn, task_id, route.agent, plan["model"], plan.get("may_ask", False), answers)
    note = "; ".join([route.reason, *route.skipped, *plan["model_notes"], f"quality: {plan['quality']}"])
    try:
        adapter = _prepared(runner, route.agent, plan["model"], project)
        if form.get("words"):       # PM3: a reply to a picture: its settings are written first
            text = f"{tool_rewrite.ASKED}{' '.join(form['words'].split())}\n{text}"
            brief_file = Path(project["path"]) / f"runs/{run_id}-brief.md"
            adapter = with_words(route.agent, form["words"], plan["params"], Path(project["path"]), plan["params"], follows,
                                 use=lambda settings: brief_file.write_text(settings, encoding="utf-8"))
    except Exception as exc:        # the run is recorded: never leave the project busy
        with closing(connect(core.settings.db_path)) as conn:
            fail_run(conn, run_id, f"the run could not be set up ({exc})")
        return None, plan | {"error": f"The run could not be set up: {exc}"}
    error = _schedule(background, run_id, _run_and_rescan, run_id, project_id, adapter, text,
                      Path(project["path"]), note, not form.get("quiet"))
    if error:
        return None, plan | {"error": error}
    return run_id, plan


def _prepared(runner, agent: str, model, project):
    """A copy of the agent or tool, set up for this run (so its settings
    never leak into another)."""
    adapter = copy.copy(runner)
    adapter.run_timeout_s = (run_timeout_s(agent, core.CAPABILITIES_FILE) if agent in core.adapters
                             else timeout_s(agent, core.CAPABILITIES_FILE))
    if agent in core.adapters:
        adapter.model = model
        if _agent_tools_on(Path(project["path"])):
            mcp_config.refresh(Path(project["path"]))
            adapter.run_args = [*adapter.run_args, *mcp_config.agent_args(agent, Path(project["path"]))]
        _grant_access(adapter, agent, project)
    return adapter


def _schedule(background, run_id: int, fn, *args) -> str | None:
    """Hand a recorded run's job to `background`. If that fails, end the run
    as failed (so the project is not left busy) and say why."""
    try:
        background.add_task(fn, *args)
    except Exception as exc:
        with closing(connect(core.settings.db_path)) as conn:
            fail_run(conn, run_id, f"the run could not be started ({exc})")
        return f"The run could not be started: {exc}"
    return None


ROUTE_CHANGED = "Routing changed since you confirmed:"


def start_planner(background, project, description: str,
                  expect_agent: str | None = None, answers: int | None = None) -> tuple[int | None, str | None]:
    """Start a planner run for `description`: (run id, None), or (None, why not).
    Shared by the Plan form and the phone bot (PA1). `background` is anything
    with FastAPI's `add_task(fn, *args)`. Raises HTTPException(404) if the
    project was deleted or moved meanwhile. `answers`: the planner run whose
    questions this answers (R4); it follows that run and may not ask again."""
    project_id = project["id"]
    with closing(connect(core.settings.db_path)) as conn:
        folder = Path(project["path"])
        config = planner.load_config()
        error = route = None
        followed, error = _followed_run(conn, project_id, str(answers or ""))
        if error:
            pass
        elif watch.is_watch_only(get_project(conn, project_id)):
            error = core.WATCH_ONLY_ERROR
        elif not description.strip():
            error = "Describe what to build first."
        elif not folder.is_dir():
            error = f"The project folder is missing: {folder}"
        elif core.hub_why_not(project):
            error = core.hub_why_not(project)
        elif core.busy(conn, project_id):
            error = "This project already has a run in progress. Wait for it to finish."
        else:
            route = _route_agent_step(project, config.task_type)
            if route.agent is None:
                error = "No agent is available to write the plan. Check the CLIs, then press Recheck."
            elif expect_agent is not None and route.agent != expect_agent:
                error = f"{ROUTE_CHANGED} now {route.agent}, not {expect_agent}. Send it again."
        if error:
            return None, error
        model = config.models.get(route.agent)
        if model not in model_choices(route.agent, core.CAPABILITIES_FILE):
            model = run_model(route.agent, core.CAPABILITIES_FILE)
        project_type = load_types(core.TYPES_DIR).get(project["type"], {})
        may_ask = _may_ask(route.agent, followed)
        brief = planner.planner_brief(
            description, dict(project), _plan_workers(project_type),
            config.rules_for(project["type"]), config.max_steps,
            [asset["path"] for asset in list_assets(conn, project_id)][:60], list(config.capabilities),
            reports.PLAN_ASK_RULE if may_ask else "",
            [(one.name, one.path) for one in look.looks(folder)], draws=drawer() is not None)
        if core.adapters[route.agent].extra_rule:        # the planner's prompt skips the output rules
            brief = "\n\n".join([brief, core.adapters[route.agent].extra_rule])
        first_line = description.strip().splitlines()[0][:60]
        # Set up before the run is recorded: a failure here leaves nothing busy.
        adapter = copy.copy(core.adapters[route.agent])
        adapter.run_timeout_s = run_timeout_s(route.agent, core.CAPABILITIES_FILE)
        adapter.model = model
        with core.admission:
            core.still_there(conn, project)
            if core.busy(conn, project_id):
                return None, core.BUSY_ERROR
            task_id = create_task(conn, project_id, f"Plan: {first_line}", description,
                                  config.task_type, AUTO, answers if followed is not None else None)
            run_id = start_run(conn, task_id, route.agent, model, may_ask,
                               answers if followed is not None else None)
    planned_by = {"agent": route.agent, "model": model, "run_id": run_id}
    planner_run = plans.AfterRun(adapter, lambda result, workdir: plans.save_new_plan(
        result, workdir, run_id, description, planned_by, _plan_checker(project), may_ask,
        _makes_pictures))
    note = "; ".join(["writes a plan", route.reason, *route.skipped])
    error = _schedule(background, run_id, _run_and_rescan, run_id, project_id, planner_run, brief,
                      folder, note)
    return (None, error) if error else (run_id, None)


def _makes_pictures(worker: str, text: str) -> bool:
    """IP3: whether a new plan's step makes pictures or models to check."""
    tool = core.tools.get(worker)
    if tool is None or not tool.looked_at:
        return False
    try:
        return tool.makes_pictures(parse_params(text))
    except ParamError:
        return True         # it fails when it runs; marking it costs nothing


class _Threads:
    """`add_task()` for callers without a request: the job runs on its own thread."""

    def add_task(self, fn, *args) -> None:
        threading.Thread(target=fn, args=args, daemon=True).start()


def _can_judge(run) -> bool:
    """A result to say something of: a run that did its work. A failed or
    stopped one says so itself; questions and a captured idea are no result."""
    return (run["finished_at"] is not None and run["exit_code"] == 0 and run["task_status"] != QUESTIONS
            and run["agent"] != ideas.NOTE_AGENT)


def _task_context(form: dict, project) -> dict:
    allowed = [name for name in core.tools if _tool_allowed(project, name)]
    return {
        "form": form,
        "task_types": TASK_TYPES,
        "agents": [AUTO, *core.adapters],
        "tools": allowed,
        "nudge": _tool_nudge(form, project, allowed),
        "quality_positions": quality.POSITIONS,
        "quality_default": quality.load(core.QUALITY_FILE).default,
        **_model_field_context(form.get("agent", AUTO), form.get("model", "")),
    }


def _tool_nudge(form: dict, project, allowed: list[str]) -> dict | None:
    """With the agent on auto, a hint when the planner's keyword rules say
    the task looks like a job for a tool this project may run, and it is up:
    {"tool", "word"}. Only a tool the hub may run (as on the preview). Only
    a hint; nothing switches by itself."""
    if form.get("agent", AUTO) != AUTO:
        return None
    text = form.get("title", "") + "\n" + form.get("description", "")
    rules = planner.load_config().rules_for(project["type"])
    usable = [rule for rule in rules if rule.worker in allowed and core.tool_health.get(rule.worker)
              and "hub" in _drivers(project, rule.worker)]
    found = planner.suggest_worker(text, usable)
    return {"tool": found[0], "word": found[1]} if found else None


def _model_field_context(agent: str, chosen: str) -> dict:
    """What the Model list shows: the agent's models, its default, the pick."""
    if agent not in core.adapters:
        return {"model_agent": None, "models": [], "default_model": None, "chosen_model": ""}
    return {
        "model_agent": agent,
        "models": model_choices(agent, core.CAPABILITIES_FILE),
        "default_model": run_model(agent, core.CAPABILITIES_FILE),
        "chosen_model": chosen,
    }


def _quality_model(agent: str, position: str) -> str | None:
    """The model an agent uses at this quality position: the position's
    model when it is in the agent's list, else the agent's default."""
    model = quality.load(core.QUALITY_FILE).model(agent, position)
    if model and model in model_choices(agent, core.CAPABILITIES_FILE):
        return model
    return run_model(agent, core.CAPABILITIES_FILE)


def _brief_text(run) -> str:
    """The brief the run was sent, or "" if its file is gone."""
    try:
        return (Path(run["project_path"]) / "runs" / f"{run['id']}-brief.md").read_text(encoding="utf-8")
    except OSError:
        return ""


def _reply_context(run) -> dict:
    """AC3: what the reply bar says about a reply to `run`: whether it starts
    ticked as about looks, and the model either way (none for a tool or Ollama)."""
    if run is None or run["agent"] not in core.adapters or run["agent"] == "ollama":
        return {"reply_art": None}
    with closing(connect(core.settings.db_path)) as conn:
        ticked = art_reply.is_art_thread(conn, run["id"])
    return {"reply_art": {"ticked": ticked, "best": _quality_model(run["agent"], "best"), "usual": _usual_model(run)}}


def _usual_model(run) -> str | None:
    """The model a plain reply to `run` goes on with: its own, except after a
    plan's planner or summary, which the cheap planning model wrote (AC3): then
    the quality setting's, or a stronger one if that is the same model."""
    agent, position = run["agent"], quality.load(core.QUALITY_FILE).pick(None)
    kept = run["model"] if run["model"] in model_choices(agent, core.CAPABILITIES_FILE) else None
    planning = planner.load_config().models.get(agent)
    follow_up = run["title"].startswith("Follow-up: ")
    if kept and not (art_reply.CHEAP.match(run["title"]) and (kept == planning or not follow_up)):
        return kept
    stronger = [_quality_model(agent, name) for name in (position, "balanced", "best")]
    return next((model for model in stronger if model != kept), stronger[0])


def _about_looks(form: dict, run_id: int, art: bool | None = None) -> bool:
    """AC3: make a follow-up of `run_id` one about looks, if it is (`art`; None:
    as its conversation says): the best position's model, and a before and after."""
    if art is None:
        with closing(connect(core.settings.db_path)) as conn:
            art = art_reply.is_art_thread(conn, run_id)
    if art and form["agent"] != "ollama":
        form.update(art="1", model="", quality="best")
        return True
    return False


def _pick_model(form: dict, route) -> tuple[str | None, list[str], str | None]:
    """The model for the run: (model or None for the CLI default, notes, error).

    A model picked on the form belongs to the agent picked on the form. If the
    router had to fall back to another agent, that agent uses its own default.
    With none picked, the quality setting picks (v0.4 step 6b).
    """
    chosen = form.get("model", "").strip()
    if not chosen:
        return _quality_model(route.agent, quality.load(core.QUALITY_FILE).pick(form.get("quality"))), [], None
    asked = form["agent"]
    if asked not in core.adapters:
        return None, [], "Pick an agent to choose its model."
    if chosen not in model_choices(asked, core.CAPABILITIES_FILE):
        return None, [], f"{chosen} is not in the model list for {asked} (config/capabilities.yaml)."
    if route.agent == asked:
        return chosen, [], None
    default = run_model(route.agent, core.CAPABILITIES_FILE)
    note = f"{chosen} is a {asked} model, so {route.agent} uses {default or 'its CLI default'}"
    return default, [note], None


def _task_health(form: dict) -> dict[str, bool]:
    """`health`, except that a model picked on the form is checked itself:
    ollama's health asks for its default model, so a missing default must not
    send a task with an installed pick to another agent, nor a healthy default
    send one with a missing pick to ollama (which would try to download it)."""
    agent, chosen = form["agent"], form.get("model", "").strip()
    if (not chosen or agent not in core.adapters
            or not getattr(core.adapters[agent], "health_checks_model", False)):
        return core.health
    probe = copy.copy(core.adapters[agent])
    probe.model = chosen
    return {**core.health, agent: probe.available()}


def _resting() -> dict[str, str]:
    """Agents resting after an "out of usage" reply (app/limits.py), with
    the local time each may run again, for the router."""
    return {agent: until.astimezone().strftime("%H:%M") for agent, until in limits.resting().items()}


def _quota() -> dict[str, tuple[str, float]]:
    """Each agent's fullest usage window, for the router (agents with a known
    percent only)."""
    quota = {}
    for agent, reading in core.current_usage().items():
        tight = reading.tightest
        if tight is not None:
            quota[agent] = (tight.name, tight.pct_used)
    return quota


def _plan_task(conn, project, form: dict) -> dict:
    """Pick the agent and model and pack the brief.

    Returns route, brief, model, model_notes and error (None when it worked).
    """
    plan = {
        "route": None, "brief": None, "model": None, "model_notes": [], "error": None,
        "followed": None, "command": None, "params": "",
        "quality": quality.load(core.QUALITY_FILE).pick(form.get("quality")),
    }
    followed, error = _followed_run(conn, project["id"], form.get("follows", ""))
    plan["followed"] = followed
    if followed is not None:
        form["follows_title"] = followed["title"]
        form["previous_params"] = _previous_params(project, followed)
    if error:
        return plan | {"error": error}
    hub_error = core.hub_why_not(project)
    if hub_error:
        return plan | {"error": hub_error}
    folder = Path(project["path"])
    # RV23: one box. With no title the description's first line is the title, for
    # this brief and task only: the form's Title field stays as Dan left it.
    title = form["title"].strip() or _first_line(form["description"])
    if not title:
        return plan | {"error": "Say what should happen."}
    plan["task_title"] = title
    if form["type"] not in TASK_TYPES:
        return plan | {"error": "Pick a task type."}
    if not folder.is_dir():
        return plan | {"error": f"The project folder is missing: {folder}"}
    if form["agent"] in core.tools:
        if not _tool_allowed(project, form["agent"]):
            return plan | {"error": f"{form['agent']} is a recipe this project's type doesn't list "
                                    "(add it to the type's tools: to use it here)."}
        return plan | _plan_tool(form, folder, plan["quality"])
    project_type = load_types(core.TYPES_DIR).get(project["type"], {})
    route = pick_agent(form["agent"], form["type"], project_type, load_routing(core.ROUTING_FILE),
                       _task_health(form), _quota(), resting=_resting())
    plan["route"] = route
    if project["type"] == core.IDEAS_TYPE and form["agent"] == "ollama" and route.agent != "ollama":
        # Ask Qwen / Reply promise no tokens: never fall through to a paid agent.
        return plan | {"error": core.QWEN_DOWN_ERROR}
    if route.agent is None:
        reason = route.reason if "usage limit" in route.reason else "No agent is available"
        return plan | {"error": f"{reason[:1].upper()}{reason[1:]}. Check the CLIs, then press Recheck."}
    model, notes, error = _pick_model(form, route)
    if error:
        return plan | {"error": error}
    if (followed is not None and not form.get("model") and not form.get("quality") and followed["agent"] == route.agent
            and art_reply.CHEAP.match(followed["title"])):
        model = _usual_model(followed)          # AC3: also from the phone and the task form
    # A fix (app/fixretry.py) runs unattended: it never stops to ask.
    may_ask = not form.get("no_ask") and _may_ask(route.agent, followed)
    brief = build_brief(
        title,
        form["description"] + (art_reply.request(followed["id"] if followed is not None else 0)     # AC3
                               if form.get("art") and route.agent != "ollama" else ""),
        folder,
        list_assets(conn, project["id"]),
        budget_for(route.agent, core.CAPABILITIES_FILE),
        thread_for(conn, followed["id"], core.THREAD_RUNS) if followed is not None else (),
        _output_rules(route.agent, may_ask),
        project_type.get("checklist") if route.agent != "ollama" else (),     # Ollama only writes text
        tool_guides(core.tools, project_type.get("tools"), f"{title}\n{form['description']}")
        if route.agent != "ollama" else None,
        with_look=route.agent != "ollama",      # AC2: Qwen can't see pictures
    )
    return plan | {"brief": brief, "model": model, "model_notes": notes, "may_ask": may_ask}


def _may_ask(agent: str, followed=None) -> bool:
    """Ask first is When unclear (R3), the agent can work (not Ollama), and
    this is not the answer to the followed run's questions: a task asks once."""
    return (agent != "ollama" and reports.load(core.REPORTS_FILE).ask_first == "when_unclear"
            and not (followed is not None and followed["task_status"] == QUESTIONS))


def _output_rules(agent: str, may_ask: bool = False) -> str:
    """A single task's output rules: the agent's own, plus the SUMMARY block
    when Report style is Summary (R2), plus leave to ask first (R3). Never
    for Ollama: it only writes text."""
    rules = core.adapters[agent].output_rules or OUTPUT_RULES
    if agent == "ollama":
        return rules
    if reports.load(core.REPORTS_FILE).style == "summary":
        rules = reports.with_summary(rules)
    return reports.with_ask(rules) if may_ask else rules


def _plan_tool(form: dict, folder: Path, position: str) -> dict:
    """The plan for a task sent to a hub tool: no brief, no model, just the
    command it would run (the description holds name=value parameters, and
    the quality setting adds its own for names the description leaves out)."""
    name = form["agent"]
    route = pick_tool(name, core.tool_health, can_drive(name, core.CAPABILITIES_FILE))
    if route.agent is None:
        return {"route": route, "error": route.reason[0].upper() + route.reason[1:] + "."}
    # A retry (app/fixretry.py) replays the failed run's own parameters
    # exactly, as checked for signing: the quality setting adds nothing now.
    params = (form["description"] if form.get("exact_params") else
              quality.load(core.QUALITY_FILE).tool_params(name, form["description"], position))
    try:
        command = core.tools[name].command_line(params, folder)
    except ParamError as exc:
        if not tool_rewrite.is_params(form["description"]) and _qwen_up():
            return {"route": route, "rewrite": True,
                    "error": f"The description isn't name=value lines. Qwen can turn your words into "
                             f"{name}'s parameters (free, on this computer): press Rewrite with Qwen, "
                             "check the result, then send it."}
        return {"route": route, "error": f"{exc}. Write one name=value per line in the description."}
    return {"route": route, "command": command, "params": params}


def _ask_qwen(brief: str, folder: Path):
    """Qwen's answer to a brief, run here and now (it waits for the
    one-heavy-job lock). Not a run: nothing is recorded or committed."""
    qwen = copy.copy(core.adapters["ollama"])
    qwen.model = run_model("ollama", core.CAPABILITIES_FILE)
    qwen.run_timeout_s = run_timeout_s("ollama", core.CAPABILITIES_FILE)
    return run_with_lock(qwen, brief, folder)


def picture_helpers() -> list[str]:
    """PM3: the agents that can look at a picture now, first choice first."""
    resting = limits.resting()
    return [name for name in planner.load_config().picture_helpers
            if name in core.adapters and core.health.get(name) and name not in resting]


def drawer(chosen: str = "") -> str | None:
    """PM2: the agent that draws a step: the one Dan picked if it can, else
    the first in `picture_agents` that is up and not low on quota (else just up)."""
    out = limits.no_pictures()
    able = [name for name in planner.load_config().picture_agents
            if name in core.adapters and core.health.get(name) and name not in out]
    if chosen in able:
        return chosen
    able = [name for name in able if name not in limits.resting()]
    quota, most = _quota(), 1 - load_routing(core.ROUTING_FILE)["quota_reserve"]
    return next((name for name in able if quota.get(name, ("", 0.0))[1] < most), able[0] if able else None)


def with_words(tool: str, words: str, kept: str, folder: Path, text: str, last_run: int | None, use,
               check=lambda text: "", save=lambda text: None, tries=(), looks=None) -> WithWords:
    """PM3: `tool` (comfyui), run with the settings an agent that looks at run
    `last_run`'s pictures makes of Dan's words, or Qwen makes of them unseen.
    `text` is the input it would run with, `kept` the same as it is saved."""
    helpers = {}
    for name in picture_helpers():
        helpers[name] = copy.copy(core.adapters[name])
        helpers[name].model = run_model(name, core.CAPABILITIES_FILE)
        helpers[name].run_timeout_s = picture_help.TIMEOUT_S
    qwen = None
    if _qwen_up():
        qwen = copy.copy(core.adapters["ollama"])
        qwen.model = run_model("ollama", core.CAPABILITIES_FILE)
        qwen.run_timeout_s = run_timeout_s("ollama", core.CAPABILITIES_FILE)
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, last_run) if last_run else None
    made = outputs.check_files(folder, json.loads(run["files_changed"] or "[]"), run["stdout"], tool=True) if run else []
    start = _param(text, "image")
    if looks is None:
        looks = look.for_step(folder, {"input": text, "title": run["title"] if run else ""})
    pictures = picture_help.Pictures(
        root=folder,
        made=[folder / one.path for one in outputs.choices(folder, made) if one.kind == "image"],
        start=folder / start if start else None, looks=[folder / one.path for one in looks],
        tries=[_try_text(folder, number) for number in tries or ([one["id"] for one in reversed(_chain(run)[1:])
                                                                   if _tool_brief(folder, one["id"])] if run else ())])
    return WithWords(core.tool_for_run(tool), qwen, help_text(core.tools[tool]), words, kept, check, use, save,
                     helpers, pictures)


def _param(text: str, name: str) -> str:
    try:
        return parse_params(text).get(name, "")
    except ParamError:
        return ""


def _tool_brief(folder: Path, run_id: int) -> str:
    """A ComfyUI run's settings, with what Dan asked for on top; "" if it isn't one."""
    try:
        text = (folder / f"runs/{run_id}-brief.md").read_text(encoding="utf-8")
    except OSError:
        return ""
    return text if _param(text, "prompt") else ""


def _try_text(folder: Path, run_id: int) -> str:
    return f"### Run {run_id}\n{_tool_brief(folder, run_id).strip()[:2000]}"


def check_of(run) -> int | None:
    """PM3: the plan waiting for Dan's check of this very run: he answers there, not in a reply."""
    if run["agent"] not in plans.WORD_TOOLS or not run["project_path"] or run["finished_at"] is None:
        return None
    for plan_id, plan in plans.list_plans(Path(run["project_path"]), run["project_id"]):
        if any(s["status"] == plans.CHECKING and (s.get("tries") or [None])[-1] == run["id"] for s in plan["steps"]):
            return plan_id
    return None


def _can_reply(run, is_tool: bool) -> bool:
    """W2: a captured idea goes to an agent only by the Ideas page's own
    button; a tool run has no agent to talk to, except a picture's (PM3)."""
    if run["agent"] in plans.WORD_TOOLS:
        return bool(_saved_params(run)) and check_of(run) is None
    return run["agent"] != ideas.NOTE_AGENT and not is_tool


def _qwen_up() -> bool:
    return bool(core.health.get("ollama")) and "ollama" in core.adapters


def _previous_params(project, run) -> str:
    """The parameters a tool run used (its brief file), for a follow-up of it."""
    if run is None or run["agent"] not in core.tools or not run["brief_path"]:
        return ""
    try:
        text = (Path(project["path"]) / run["brief_path"]).read_text(encoding="utf-8")
    except OSError:
        return ""
    return tool_rewrite.previous_params(text)


def _grant_access(adapter, agent: str, project) -> None:
    """Give the run the project's extra folders and commands (config/access.yaml)."""
    adapter.run_args = access.extend(agent, adapter.run_args, access.for_project(project["name"], project_folder=Path(project["path"])))


def _agent_tools_on(folder: Path) -> bool:
    try:
        return mcp_config.is_enabled(folder)
    except (OSError, ValueError):
        return False


def _followed_run(conn, project_id: int, value: str):
    """The run a follow-up continues: (run or None, error or None)."""
    if not value.strip():
        return None, None
    run = get_run(conn, int(value)) if value.strip().isdigit() else None
    if run is None or run["project_id"] != project_id:
        return None, "The run this follows up on is not in this project any more."
    return run, None


def _run_and_rescan(run_id: int, project_id: int, adapter, brief: str, folder: Path, note: str,
                    announce: bool = True) -> None:
    """The background job: do the run, then bring the asset index up to date.
    `announce` False: a step of a whole plan (M2's fix and retry), which
    announces itself once."""
    execute_run(core.settings.db_path, run_id, adapter, brief, folder, note, announce=announce)
    with closing(connect(core.settings.db_path)) as conn:
        plans.rest_if_limited(get_run(conn, run_id), load_routing(core.ROUTING_FILE)["rest_minutes"])
        if folder.is_dir():
            scan_project(conn, project_id, folder)
    _auto_fix(run_id)


def _run_context(run_id: int, with_thread: bool = True, with_diff: bool = False) -> dict:
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id, diff=with_diff)
        next_runs = followed_by(conn, run_id) if run is not None else []
        answered_by = answering_run(conn, run_id) if run is not None and run["task_status"] == QUESTIONS else None
        limited = run is not None and _limited(run)
        cut_off = run is not None and was_cut_off(run)
        retried = retried_as(conn, run) if limited or cut_off else None
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    brief = _brief_text(run)
    is_tool = _is_tool(run)
    fix_why_not = _fix_why_not(run, is_tool)
    style = reports.load(core.REPORTS_FILE).style
    summary = questions = None      # R2, R3: only an agent's finished run
    if run["finished_at"] is not None and not is_tool:
        if run["task_status"] == QUESTIONS:     # set only when the hub let it ask, and it did
            questions = reports.parse_questions(run["stdout"])
        if questions is None and style == "summary":
            summary = reports.parse_summary(run["stdout"])
    turns, earlier = [], None
    if with_thread:     # C1: the thread as a chat (the page and its poll only)
        with closing(connect(core.settings.db_path)) as conn:
            turns, earlier = chat.thread(conn, run_id, style, _is_tool)
    return {
        "run": run,
        "brief": brief,
        "is_tool": is_tool,
        "stopping": stopping.asked(run_id),
        "in_plan": plans.is_active(run["project_id"]),
        "can_judge": _can_judge(run),
        # RV24: git is asked only when the decision bar shows (not while a pipeline goes on).
        **(_revert_context(run) if not pipeline.is_active(run["project_id"]) else {"can_revert": False, "revert_why_not": None}),
        "sends": run["title"].startswith("Schedule ") and run["title"].endswith(" in Metricool"),
        "files_changed": json.loads(run["files_changed"] or "[]"),
        "next_runs": next_runs,
        # Out of usage: send the same task to another agent (Dan, 2026-12-01).
        "limited": limited,
        "retried": retried,
        "retry_agents": _retry_agents(run["agent"]) if limited and retried is None and not _hub_only(run) else [],
        "hub_only": _hub_only(run),
        # RV17: cut off by a stop of the hub. Offered again by hand, never restarted by itself.
        "cut_off": cut_off,
        "run_again": cut_off and retried is None and _plain_task(run),
        "plan_id": run_id if plans.plan_path(Path(run["project_path"]), run_id).is_file() else None,
        # Keep polling after this run ends while its pipeline starts the next step.
        "pipeline_running": pipeline.is_active(run["project_id"]),
        # R2: the agent's own Done / Needs you / Next, shown on top; the rest folds.
        "summary": summary,
        "questions": questions,
        # R4: answering plans again. None: no brief to tell by.
        "is_planner": brief.startswith(planner.HEADING) if brief else None,
        "answered_by": answered_by,
        "turns": turns,
        "earlier": earlier,
        **_reply_context(run if run["finished_at"] is not None else None),
        # AC3: this run answered a reply about looks: its page shows a before and after.
        "before_after": run["finished_at"] is not None and art_reply.HEADING in brief,
        "can_reply": _can_reply(run, is_tool),
        "redraws": run["agent"] in plans.WORD_TOOLS,        # PM3: a reply draws it again
        "sees": bool(run["agent"] in plans.WORD_TOOLS and picture_helpers()),
        "check_plan": check_of(run),
        "helped": picture_help.seen(run["command"]),
        "is_sketch": run["project_path"] is not None and _is_sketch(run),
        # M1: a failed tool run can go to an agent, then run again.
        "fix_why_not": fix_why_not,
        "can_fix": fix_why_not is None,
        "failed_tool": is_tool and run["finished_at"] is not None and run["exit_code"] != 0,
        # M5: a failure that is the hub's own goes to Hub Maintenance, not the project's agent.
        "hub_report_uid": _hub_report_uid(run),
        # M4a: Run the hub's tests, on Hub Maintenance's runs (button only).
        "hub_run": run["finished_at"] is not None and _project_type(run) == hub_project.TYPE,
    }


def _revert_context(run) -> dict:
    """RV24: whether Revert is offered, and why not. Git is asked only for a
    finished result that changed files (a running page's poll never asks)."""
    revert = core.optional("app.revert")
    if revert is None or not _can_judge(run) or not json.loads(run["files_changed"] or "[]"):
        return {"can_revert": False, "revert_why_not": None}
    folder, branch, tip = Path(run["project_path"]), None, ""
    try:
        why = revert.why_not(folder, run["id"])
        if why is None:
            branch, tip = revert.where(folder)
    except revert.GitError as exc:
        why = str(exc)
    return {"can_revert": why is None, "revert_why_not": why, "revert_branch": branch, "revert_tip": tip}


def _decision_context(run_id: int) -> dict:
    """The decision bar alone (after a Revert)."""
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return {"run": run, "can_judge": _can_judge(run), **_revert_context(run),
            "can_reply": _can_reply(run, _is_tool(run))}


def _project_type(run) -> str | None:
    with closing(connect(core.settings.db_path)) as conn:
        row = get_project(conn, run["project_id"])
    return row["type"] if row is not None else None


def _hub_side(run) -> bool:
    """M5: a failure that is the hub's own (hub_report.is_hub_side), outside
    Hub Maintenance: never the project's agent's to fix."""
    return hub_report.is_hub_side(run) and _project_type(run) != hub_project.TYPE


def _hub_report_uid(run) -> str | None:
    """M5: Hub Maintenance's uid when this run's failure is the hub's own
    and it happened in another project; else None (no link)."""
    if not hub_report.is_hub_side(run):
        return None
    with closing(connect(core.settings.db_path)) as conn:
        row = conn.execute("SELECT id, uid FROM projects WHERE type = ?", (hub_project.TYPE,)).fetchone()
    if row is None or row["id"] == run["project_id"]:
        return None
    return row["uid"]


def _is_sketch(run) -> bool:
    """A Sketchbook run: its picture lives in that project's gallery."""
    with closing(connect(core.settings.db_path)) as conn:
        row = get_project(conn, run["project_id"])
    return row is not None and row["type"] == core.SKETCHBOOK_TYPE


def _is_tool(run) -> bool:
    """A run the hub did with a tool, not an agent."""
    return run["agent"] in core.tools or bool(run["command"])


def _chain(run, limit: int = 12) -> list[dict]:
    """The run, then the run it follows, and so on back (at most `limit`)."""
    chain, seen = [], set()
    with closing(connect(core.settings.db_path)) as conn:
        while run is not None and run["id"] not in seen and len(chain) < limit:
            seen.add(run["id"])
            chain.append({"id": run["id"], "title": run["title"]})
            run = get_run(conn, run["follows_run_id"]) if run["follows_run_id"] else None
    return chain


def _fix_why_not(run, is_tool: bool) -> str | None:
    """Why the page won't offer Fix and retry, and the route refuses it."""
    why = fixretry.why_not(run, is_tool, _chain(run), fixretry.load_config().max_attempts)
    if why is None and _hub_side(run):
        why = ("The hub itself failed here (a traceback in its own code), not the project: "
               "report it to Hub Maintenance instead.")
    if why is None and _saved_params(run) is None:
        why = "This run's parameters can't be read (runs/<id>-brief.md), so it can't be run again the same way."
    return why


def _saved_params(run) -> str | None:
    """A tool run's parameters from its brief file; None if the file is missing or unreadable."""
    if not run["brief_path"] or not run["project_path"]:
        return None
    try:
        text = (Path(run["project_path"]) / run["brief_path"]).read_text(encoding="utf-8")
    except OSError:
        return None
    return tool_rewrite.previous_params(text)


class _Then:
    """`add_task()` that runs `after(run id)` once a run's job is done, on the
    same thread (`_schedule()` passes the run id first)."""

    def __init__(self, background, after):
        self.background, self.after = background, after

    def add_task(self, fn, *args) -> None:
        def both():
            try:
                fn(*args)
            finally:
                self.after(args[0])
        self.background.add_task(both)


class _Now:
    """`add_task()` that runs the job here and now (for a caller already in a background job)."""

    def add_task(self, fn, *args) -> None:
        fn(*args)


_fixing = threading.Lock()      # one fix per failed run, even pressed twice


def fix_run(background, run_id: int, project_uid: str) -> tuple[int | None, str | None]:
    """Start the fix of a failed tool run (app/fixretry.py): an agent follow-up
    that never asks first; when it worked and changed files, the same tool
    runs again with the same parameters, following the fix.
    (fix run id, None) or (None, why not)."""
    with _fixing:
        context = _run_context(run_id, with_thread=False)
        run = context["run"]
        if project_uid != run["project_uid"]:
            return None, "This page is out of date: open the run again."
        if context["fix_why_not"]:
            return None, context["fix_why_not"]
        if context["next_runs"]:
            return None, "This run already has a follow-up: open it below."
        with closing(connect(core.settings.db_path)) as conn:
            row = core.project_or_404(conn, run["project_id"])
        params = _saved_params(run)
        if params is None:      # gone since the page was drawn
            return None, "This run's parameters can't be read (runs/<id>-brief.md), so it can't be run again the same way."
        form = task_form(fixretry.fix_title(run["title"]),
                         fixretry.fix_description(run["agent"], params, run["exit_code"], run["stdout"], run["stderr"]),
                         "code", AUTO, "", str(run_id))
        form["no_ask"] = True
        tool, title, task_type = run["agent"], run["title"], run["task_type"]

        def retry(fix_id: int) -> None:
            with closing(connect(core.settings.db_path)) as conn:
                done = get_run(conn, fix_id)
                current = get_project(conn, row["id"])
            if not fixretry.should_retry(done) or fixretry.signs(tool, params) or stopping.asked(fix_id):
                return
            if current is None or current["uid"] != row["uid"]:
                return
            if tool not in core.tools:       # a recipe removed meanwhile: never let routing pick an agent
                with closing(connect(core.settings.db_path)) as conn:
                    add_note(conn, fix_id, f"Fix and retry: {tool} was not run again: it is no longer a tool.")
                return
            again = task_form(fixretry.retry_title(title), params, task_type, tool, "", str(fix_id))
            again["exact_params"] = True        # exactly what signs() checked
            new_id, plan = _start_task(_Now(), current, again)
            if new_id is None:      # shown on the fix's page, not lost in the console
                with closing(connect(core.settings.db_path)) as conn:
                    add_note(conn, fix_id, f"Fix and retry: {tool} was not run again: {plan['error']}")

        new_id, plan = _start_task(_Then(background, retry), row, form)
        return new_id, plan["error"]


def _auto_fix(run_id: int) -> None:
    """M2: a tool run that just failed starts its own fix and retry, on its
    own thread, unless fixretry.auto_why_not() says no. A failed retry comes
    back here, so the cap in fixretry stops the chain. Never raises: it runs
    at the end of a run's job."""
    try:
        with closing(connect(core.settings.db_path)) as conn:
            run = get_run(conn, run_id)
        if run is None or run["exit_code"] in (0, None) or not _is_tool(run) or stopping.asked(run_id):
            return
        if plans.is_active(run["project_id"]):      # a plan fixes its own steps (_fix_plan_step)
            return
        config = fixretry.load_config()
        chain = _chain(run)
        if fixretry.auto_why_not(run, True, chain, config) is not None or _hub_side(run):
            if config.auto and fixretry.attempts(chain) >= config.max_attempts > 0:
                with closing(connect(core.settings.db_path)) as conn:
                    add_note(conn, run_id, f"Fix and retry stopped after {config.max_attempts} fixes: "
                                           "look at the attempts above, then fix it by hand.")
            return
        new_id, error = fix_run(_Threads(), run_id, run["project_uid"])
        if new_id is None:
            with closing(connect(core.settings.db_path)) as conn:
                add_note(conn, run_id, f"Automatic fix and retry didn't start: {error}")
    except Exception as exc:
        log.warning(f"automatic fix of run {run_id} failed: {exc}")


def _reserve_hub_tests(background: BackgroundTasks, run_id: int, project: str,
                       expected: str | None = None) -> HTMLResponse:
    """`expected`: the commit the page showed (the update panel); the suite
    runs only if the branch is still there."""
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, run_id)
        row = get_project(conn, run["project_id"]) if run is not None else None
    if run is None or row is None or row["uid"] != project:
        return HTMLResponse("This run is gone, or belongs to another project now.")
    if row["type"] != hub_project.TYPE:
        return HTMLResponse("Only Hub Maintenance runs the hub's tests.")
    why = core.hub_why_not(row)
    if why:
        return HTMLResponse(escape(why))
    if instance.quitting.is_set():
        return HTMLResponse("Agent Hub is stopping.")
    folder = Path(row["path"])
    try:
        commit = hub_tests.head(folder)
    except (OSError, subprocess.SubprocessError) as exc:
        return HTMLResponse(escape(f"Couldn't read the branch: {exc}"))
    if expected is not None and commit != expected:
        return HTMLResponse("Hub Maintenance has new changes since this page was drawn: look again.")
    if not hub_tests.reserve(commit):
        return HTMLResponse("The hub's tests are already running; try again when they finish.")
    background.add_task(_hub_tests_job, run_id, folder, commit)
    return _hub_tests_status(run_id, row)


def _hub_tests_status(run_id: int, project) -> HTMLResponse:
    context = {"run_id": run_id, "project": project, "running": hub_tests.running(),
               "commit": None, "result": None, "failures": []}
    try:
        context["commit"] = hub_tests.head(Path(project["path"]))
    except (OSError, subprocess.SubprocessError):
        pass
    if context["commit"]:
        context["result"] = hub_tests.tested(_hub_test_results(), Path(project["path"]), context["commit"])
        context["failures"] = hub_tests.failures(context["result"])
    return HTMLResponse(core.templates.get_template("_hub_tests_status.html").render(context))


def _hub_test_results() -> Path:
    """M4a's results, in the hub's data folder: never where an agent writes."""
    return core.settings.db_path.parent / "hub-tests"


def _hub_tests_job(run_id: int, folder: Path, commit: str) -> None:
    """Holds the reservation made by the button until the result is noted."""
    try:
        _note_hub_tests(run_id, folder, commit)
    finally:
        hub_tests.release()


def _note_hub_tests(run_id: int, folder: Path, commit: str) -> None:
    try:
        line = hub_tests.note(hub_tests.run_tests(folder, commit, _hub_test_results()))
    except hub_tests.Stopped:
        line = "Hub tests stopped: the hub closed during them."
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        line = f"Hub tests didn't run: {exc}"
    with closing(connect(core.settings.db_path)) as conn:
        add_note(conn, run_id, line)


_answering = threading.Lock()   # one answer per question run, even sent twice


def answer_run(background, run_id: int, project_uid: str, answers: str) -> tuple[int | None, str | None]:
    """Answer a run's questions: the same task again, following this run,
    with the questions and answers in its description (R3), or the planner
    again (R4). It won't ask again. (run id, None): the answering run, new or
    the one that already answered; (None, why not). Shared by the run page
    and the phone bot (R6). Raises HTTPException(404) if the run is gone."""
    if not answers.strip():
        return None, "Write your answers first."
    with _answering:
        context = _run_context(run_id, with_thread=False)
        run, questions = context["run"], context["questions"]
        if project_uid != run["project_uid"]:       # a run id SQLite gave to another project's run
            return None, "This page is out of date: open the run again."
        if context["answered_by"] is not None:
            return context["answered_by"], None
        if not questions:
            return None, "This run has no questions to answer."
        if context["is_planner"] is None:       # can't tell a plan from a task: don't guess
            return None, "This run's brief can't be read, so it can't be answered here."
        with closing(connect(core.settings.db_path)) as conn:
            row = core.project_or_404(conn, run["project_id"])
        if row["uid"] != project_uid:           # the project went and its id was given again
            return None, "This page is out of date: open the run again."
        description = reports.answered(run["description"] or "", questions, answers)
        if context["is_planner"]:       # R4: plan again with the answers
            return start_planner(background, row, description, answers=run_id)
        # A model picked with a named agent stays; on auto, routing and Quality pick again.
        named = run["asked_agent"] != AUTO and run["model"] in model_choices(run["asked_agent"], core.CAPABILITIES_FILE)
        form = task_form(run["title"], description, run["task_type"], run["asked_agent"],
                         run["model"] if named else "", str(run_id))
        if context["before_after"]:             # AC3: still a reply about looks
            _about_looks(form, run_id, True)
        new_id, plan = _start_task(background, row, form, answers=run_id)
        return new_id, plan["error"]


def _limited(run) -> bool:
    """True if this finished agent run failed because its agent is out of usage."""
    return (run["finished_at"] is not None and run["agent"] in core.adapters
            and limits.hit_limit(run["exit_code"], run["stdout"], run["stderr"]))


HUB_ONLY_TITLES = ("Trend brief ", "Scripts from ", "Rewrite script ", "Make content ", "Results check ")


NOT_PLAIN_TITLES = ("Plan: ", "Look for a free tool: ")


def _plain_task(run) -> bool:
    """An agent's task sent from the task form (or the phone), which Run again
    can send as it was: not a tool's run (a pipeline step, or tool settings the
    form chose), a planner run, a plan's step or summary, or a run only the hub
    can redo."""
    title = run["title"] or ""
    if _is_tool(run) or _hub_only(run) or title.startswith(NOT_PLAIN_TITLES) or (title.startswith("Plan ") and title.endswith(": summary")):
        return False
    steps = (step for _, plan in plans.list_plans(Path(run["project_path"]), run["project_id"])
             for step in plan.get("steps", []))
    return not any(step.get("run_id") == run["id"] for step in steps)


def _first_line(text: str, size: int = 80) -> str:
    """A task's title from what Dan wrote: its first line, cut at a word."""
    line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return line if len(line) <= size else line[:size].rsplit(" ", 1)[0] + "…"


def _hub_only(run) -> bool:
    """A run only the hub can redo with its tool limits and its own follow-up
    (trend brief, scripts, results check, schedule run): never offered to another agent as an
    ordinary task."""
    title = run["title"] or ""
    return title.startswith(HUB_ONLY_TITLES) or (title.startswith("Schedule ") and title.endswith(" in Metricool"))


def _retry_agents(spent: str) -> list[str]:
    """The agents a usage-limited run can be sent to instead: up, not
    resting, not the one that ran out (never Ollama: it can't edit files)."""
    resting = limits.resting()
    return [name for name in _agents_up() if name != spent and name not in resting]


def _hub_tools(project=None) -> dict[str, list[str]]:
    """Each tool's can_drive, for plans; with a project, a recipe its type
    doesn't list gets none, so plans can't run it there. A tool kept out of
    plans (`in_plans = False`, the installer) gets none either."""
    return {name: [] if not getattr(tool, "in_plans", True)
            else can_drive(name, core.CAPABILITIES_FILE) if project is None else _drivers(project, name)
            for name, tool in core.tools.items()}


def _drivers(project, name: str) -> list[str]:
    """Who may run the tool in this project: its can_drive, or nobody for a
    recipe the project's type doesn't list."""
    return can_drive(name, core.CAPABILITIES_FILE) if _tool_allowed(project, name) else []


def _tool_allowed(project, name: str) -> bool:
    """A recipe may run the project's own scripts, so it is offered only in
    projects whose type lists it in `tools:`. Python tools: always."""
    if not getattr(core.tools.get(name), "is_recipe", False):
        return True
    return name in (load_types(core.TYPES_DIR).get(project["type"], {}).get("tools") or [])


def _plan_workers(project_type: dict) -> dict[str, str]:
    """The tools a plan may use, with what each does (its module docstring):
    the hub-run tools the project type lists (all of them when it lists none)."""
    listed = set(project_type.get("tools") or [n for n in core.tools if not getattr(core.tools[n], "is_recipe", False)])
    drivers = _hub_tools()
    return {name: help_text(tool)
            for name, tool in core.tools.items() if name in listed and "hub" in drivers[name]}


def _plan_checker(project):
    """check_plan with this hub's tools, health and the type's rules."""
    config = planner.load_config()
    rules = config.rules_for(project["type"])
    drivers = _hub_tools(project)

    def check(raw: list[dict]) -> list:
        steps = planner.check_plan(raw, core.tool_health, drivers, core.health.get("ollama", False),
                                   config.max_steps, rules, config.capabilities)
        routed = _route_installed(steps, raw, Path(project["path"]), drivers)
        if routed is not None:      # a needed tool is installed now: check those steps as its steps
            routed_raw, uses = routed
            steps = planner.check_plan(routed_raw, core.tool_health, drivers, core.health.get("ollama", False),
                                       config.max_steps, rules, config.capabilities)
            for step in steps:      # kept, so a recheck starts again from what was asked
                if step.number in uses:
                    step.uses, step.given_input = uses[step.number]
        _add_finder_notes(steps, Path(project["path"]), drivers)
        return steps
    return check


def _needs_finder(folder: Path):
    """(catalog, finder settings, workflow_found) for a project's needs steps."""
    comfyui = core.tools.get("comfyui")
    folders = [folder / "workflows", *getattr(comfyui, "workflow_dirs", [])]

    def workflow_found(name: str) -> bool:
        return comfyui is not None and any(toolfinder.is_file(f / f"{name}.json") for f in folders)
    return toolfinder.load_catalog(), toolfinder.load_settings(), workflow_found


def _installed_route(found, drivers: dict) -> tuple[str, str] | None:
    """(worker, parameters) when the catalog option for a need is installed,
    ready, and what it `becomes` is a tool that is up and the hub may run."""
    if found.kind != toolfinder.INSTALLED or found.option.not_ready or found.missing_workflow:
        return None
    worker, params = toolfinder.becomes_of(found.option)
    if worker not in core.tools or not core.tool_health.get(worker) or "hub" not in drivers.get(worker, []):
        return None
    return worker, params


def _param_line(line: str) -> bool:
    """A `name=value` line, by the tools' own rule (app/tools/base.parse_params)."""
    name, sep, _ = line.strip().partition("=")
    name = name.strip()
    return bool(sep and name and name.replace("_", "").isalnum())


def _with_params(params: str, given: str) -> str:
    """The option's parameters, then the step's own; the step's win. A step
    written as plain text (the planner describes a `needs` step in words,
    G6) gives that text as the prompt."""
    if given.strip() and not any(_param_line(line) for line in given.splitlines()):
        given = "prompt=" + " ".join(given.split())
    names = {line.split("=", 1)[0].strip() for line in given.splitlines() if "=" in line}
    extra = [line for line in params.splitlines() if line.split("=", 1)[0].strip() not in names]
    return "\n".join([*extra, given] if given else extra)


def _route_installed(steps: list, raw: list[dict], folder: Path,
                     drivers: dict) -> tuple[list[dict], dict[int, tuple[str, str]]] | None:
    """raw with each `needs` step whose tool is now installed given to that
    tool (G3b), and for each such step number (option id, its own input);
    None if there is none."""
    needing = [s for s in steps if s.verdict == planner.NEEDS and s.needs and s.number <= len(raw)]
    if not needing:
        return None
    catalog, finder, workflow_found = _needs_finder(folder)
    routed, uses = [dict(entry) for entry in raw], {}
    for step in needing:
        found = toolfinder.resolve(step.needs, catalog, finder, toolfinder.machine, workflow_found)
        route = _installed_route(found, drivers)
        if route is not None:
            entry = routed[step.number - 1]
            given = str(entry.get("input") or "")
            entry["worker"], entry["input"] = route[0], _with_params(route[1], given)
            uses[step.number] = (found.option.id, given)
    return (routed, uses) if uses else None


def _auto_reasons(found, drivers: dict, workflow_found) -> list[str]:
    """Why the hub won't install a need's free option by itself (G3b); empty
    when it will: it fits, passes every `auto_install` rule, the installer
    is up, and what it `becomes` could then run here."""
    if found.kind != toolfinder.FREE_FIT:
        return ["no free option fits this machine"]
    reasons = toolfinder.auto_reasons(found.option, toolfinder.load_auto_rules(), toolfinder.load_settings())
    if not core.tool_health.get("installer"):
        reasons.append("the installer isn't up")
    worker, _ = toolfinder.becomes_of(found.option)
    if worker not in core.tools or not core.tool_health.get(worker) or "hub" not in drivers.get(worker, []):
        reasons.append(f"{worker or 'the tool it becomes'} isn't up or isn't allowed in this project")
    workflow = toolfinder.workflow_of(found.option)
    if workflow and not workflow_found(workflow):
        reasons.append(f"its workflow {workflow} isn't in ComfyUI's workflow folders")
    return reasons


def _auto_option(found, drivers: dict, workflow_found):
    """The option the hub installs by itself for a need (G3b), or None."""
    return None if _auto_reasons(found, drivers, workflow_found) else found.option


def _add_finder_notes(steps: list, folder: Path, drivers: dict) -> None:
    """A step that needs a tool nobody here has gets what the catalog says
    (G2): installed already, a free option to install, why the free ones
    don't fit, or the paid ones. Advice only; nothing is installed."""
    needing = [s for s in steps if s.verdict == planner.NEEDS and s.needs]
    if not needing:
        return
    catalog, finder_settings, workflow_found = _needs_finder(folder)
    for step in needing:
        found = toolfinder.resolve(step.needs, catalog, finder_settings, toolfinder.machine, workflow_found)
        step.note += f" Catalog: {found.note(step.needs)}."
        step.no_free = found.kind in (toolfinder.NONE, toolfinder.NO_FIT)
        auto = _auto_option(found, drivers, workflow_found)
        if auto is not None:
            step.install = auto.id
            step.note += f" The hub installs {auto.id} by itself when this step runs ({auto.size_gb:g} GB, free)."
        target = _disk_short_target(found, catalog.get(step.needs, []), finder_settings)
        if target is not None:
            freeable = inventory.freeable_gb(inventory.load(core.inventory_file())[1], on=target)
            if freeable >= 0.1:
                step.note += (f" Removing the unused, superseded and orphan items in Settings >"
                              f" Tools & disk would free {freeable:.1f} GB.")


def _disk_short_target(found, options: list, finder_settings) -> Path | None:
    """The install folder of the first free option that doesn't fit only
    because of disk space (None if none does, or it has no folder)."""
    if found.kind != toolfinder.NO_FIT:
        return None
    for option in options:
        folder = toolfinder.target(option, finder_settings) if option.free else None
        if folder is None:
            continue
        reasons = toolfinder.fits(option, toolfinder.machine(folder), finder_settings.min_free_gb)
        if reasons and all("kept free" in why for why in reasons):
            return folder
    return None


def _route_agent_step(project, task_type: str, exclude: frozenset | set = frozenset(),
                      given: dict | None = None):
    """The router's pick for an agent step: never Ollama (it can't edit
    files), never an agent in `exclude`; `given` counts the plan's steps
    each agent already has, so a plan spreads its work."""
    project_type = load_types(core.TYPES_DIR).get(project["type"], {})
    up = {name: ok and name != "ollama" and name not in exclude for name, ok in core.health.items()}
    return pick_agent(AUTO, task_type, project_type, load_routing(core.ROUTING_FILE), up, _quota(), given,
                      _resting())


def _agents_up() -> list[str]:
    """Agents that can take a step now (never Ollama)."""
    return [name for name, ok in core.health.items() if ok and name != "ollama" and name in core.adapters]
