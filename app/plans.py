"""Plans on disk and running them (v0.4 steps 3-5).

A plan is a file, `runs/<id>-plan.json`, where <id> is the run of the agent
that wrote it (so still five concepts: the plan's steps become ordinary
tasks and runs). The file holds the description, who planned it, a status
and the steps, each with its verdict (app/planner.py) plus a run status:

    plan status   draft -> running -> done | attention | stopped
    step status   pending, running, done, failed, skipped, cancelled, dropped

Running (`finish()`, in a background thread): the first pending step whose
`after` steps are all done or skipped runs next, as its own task and run,
following the run before it. A failed step stops only the steps that wait
for it; the rest keep going (Dan, 2026-11-27). When nothing more can run the
plan is `done`, or `attention` if a step failed: the plan page then offers
Retry, Skip or Give to agent for it, or Stop.

Usage limits (v0.4, Dan 2026-11-29): a step whose agent replies that it is
out of usage does not fail. The agent rests (app/limits.py) and the step
runs again at once, routed to another agent; it fails only when no other
agent is left. A step can also name its `agent` (picked on the plan page,
or Retry with ... after a failure); that agent is dropped if it hits its
limit.

While a plan runs its project counts as busy (`is_active()`), as with a
pipeline.

One step of a draft (v0.4 W4): `plan["single"]` names it while the plan is
`running`; once that step ends the plan is a draft again. Steps that ran
keep their status and run through edits (matched on title, worker and
input), and Approve runs only what is left.

Step checks (CK1, Dan 2026-12-15): a step with `check` that ran well goes
to `checking`, not `done`, and its run joins `tries`. Only the steps waiting
for it hold. Once nothing more can run the plan is `checking` (or
`attention` if a step also failed). `answer_check()` takes Dan's answer:
Looks good makes it `done`; Change it makes it `pending` again with his
notes (`change`) or a tool's new input, following its last try (`redo_of`).
"""

import dataclasses
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app import events, limits, look, outputs, reports, stopping
from app.adapters.base import RunResult
from app.db import connect
from app.planner import DROPPED, NO_WORKER, PICTURE, PlanError, Step, check_plan, parse_plan
from app.runs import create_task, execute_run, get_run, start_run
from app.stopping import EXIT_STOPPED

DRAFT, RUNNING, DONE, ATTENTION, STOPPED = "draft", "running", "done", "attention", "stopped"
PENDING, FAILED, SKIPPED, CANCELLED = "pending", "failed", "skipped", "cancelled"
CHECKING = "checking"               # CK1: a step waiting for Dan's check, and a plan with one
SWAP_S = 5                          # how long a plan's save waits for a reader of the file
FINISHED_OK = ("done", SKIPPED)     # a step that waits for these may run

_active: set[int] = set()       # project ids with a plan running
_paused: set[int] = set()       # of those, the ones where Dan stopped a run (RV7): nothing more starts
_lock = threading.RLock()       # guards _active and every plan file write


class StepError(Exception):
    """A step can't start (no agent available, the tool is gone...)."""


# --- the file ---------------------------------------------------------------

def plan_path(folder: Path, plan_id: int) -> Path:
    return folder / "runs" / f"{plan_id}-plan.json"


def read_summarizing(folder: Path, plan_id: int, project_id: int) -> tuple[dict | None, bool]:
    """The plan and whether its summary is still being written (R5), read
    together under the lock, so a page never sees the plan from before the
    summary was saved and the project's claim from after."""
    with _lock:
        plan = read_plan(folder, plan_id, project_id)
        return plan, bool(plan and plan.get("summarizing")) and project_id in _active


def read_plan(folder: Path, plan_id: int, project_id: int | None = None) -> dict | None:
    """The plan, or None. A plan left `running` by a hub restart (its project
    is not active) reads as `attention`, its running step as failed."""
    path = plan_path(folder, plan_id)
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not (isinstance(plan, dict) and isinstance(plan.get("steps", []), list)
            and all(isinstance(step, dict) for step in plan.get("steps", []))):
        logging.getLogger("agenthub").warning("plan file %s is not a plan: left out", path)
        return None
    if project_id is not None and not is_active(project_id):
        _recover(plan)
    return plan


def _recover(plan: dict) -> None:
    """A plan left `running` by a hub restart, as it reads (read_plan)."""
    if plan.get("status") == RUNNING:
        plan["status"] = DRAFT if plan.pop("single", None) else ATTENTION
        for step in plan.get("steps", []):
            if step.get("status") == RUNNING:
                step["status"], step["note"] = FAILED, "the hub stopped while this step ran"


def fingerprint(plan: dict) -> str:
    """A short hash of the whole plan: a phone message about it is stale
    once this changes (PA6)."""
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def write_plan(folder: Path, plan_id: int, plan: dict) -> None:
    """Write the file whole, then swap it in, so a reader never sees half."""
    path = plan_path(folder, plan_id)
    path.parent.mkdir(exist_ok=True)
    temp = path.with_suffix(".tmp")
    with _lock:
        temp.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        _swap_in(temp, path)


def _swap_in(temp: Path, path: Path) -> None:
    """Windows refuses the swap while anything reads the file (a page that
    is loading, say), only for a moment: try again for SWAP_S."""
    deadline = time.monotonic() + SWAP_S
    while True:
        try:
            return os.replace(temp, path)
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def plan_ids(folder: Path) -> list[int]:
    """The numbers of the project's plan files, newest first, without reading them."""
    names = (path.name.removesuffix("-plan.json") for path in (folder / "runs").glob("*-plan.json"))
    return sorted((int(name) for name in names if name.isdigit()), reverse=True)


def list_plans(folder: Path, project_id: int | None = None, ids: list[int] | None = None) -> list[tuple[int, dict]]:
    """(id, plan) for every plan in the project, newest first, or for these `ids`."""
    found = ((number, read_plan(folder, number, project_id)) for number in (plan_ids(folder) if ids is None else ids))
    return [(number, plan) for number, plan in found if plan is not None]


def new_plan(description: str, steps: list[Step], planned_by: dict) -> dict:
    return {
        "description": description.strip(),
        "planned_by": planned_by,
        "status": DRAFT,
        "created_at": now(),
        "last_run_id": None,
        "steps": [step_dict(step) for step in steps],
    }


def step_dict(step: Step, status: str | None = None, run_id: int | None = None) -> dict:
    data = dataclasses.asdict(step)
    data["after"] = list(step.after)
    data["status"] = status or (DROPPED if step.verdict == DROPPED else PENDING)
    data["run_id"] = run_id
    return data


def unroute(step: dict) -> None:
    """Forget that a step was given to an installed tool (G3b): its own input
    comes back, for a worker the person picks instead."""
    if step.pop("uses", None):
        step["input"] = step.pop("given_input", None) or ""
    step.pop("given_input", None)


def raw_steps(plan: dict) -> list[dict]:
    """The plan's kept steps as the checker reads them, for a recheck. A step
    given to an installed tool (G3b, `uses`) goes back to what was asked, so
    the tool is found again (or offered again if it was removed). The
    checker numbers the kept steps 1, 2, ... again, so `after` is renumbered
    to match; a wait for a dropped step goes."""
    keys = ("title", "worker", "input", "reason", "after", "file", "task_type", "final", "agent", "needs",
            "check", "look_for", "shows", "look", "draws")
    kept = [step for step in plan["steps"] if step["status"] != DROPPED]
    renumber = {step["number"]: index for index, step in enumerate(kept, 1)}
    raw = []
    for step in kept:
        entry = {key: step.get(key) for key in keys}
        entry["after"] = [renumber[n] for n in step.get("after") or () if n in renumber]
        if step.get("uses"):
            entry["worker"], entry["input"] = "", step.get("given_input") or ""
        raw.append(entry)
    return raw


def recheck(plan: dict, raw: list[dict], check: Callable[[list[dict]], list[Step]]) -> None:
    """Replace the plan's steps with `raw`, checked again. An agent step that
    was moved or given to an agent keeps saying so. Raises PlanError like
    check_plan."""
    noted = {step["title"]: step for step in plan["steps"]
             if step["worker"] == "agent" and step["note"] and step["verdict"] in ("ok", "moved to agent")}
    ran = {_same(step): step for step in plan["steps"]
           if step["status"] in RAN or (step["status"] == PENDING and step.get("redo_of"))}   # CK3: a redo not run yet
    steps = check(raw)
    plan["steps"] = []
    for step in steps:
        old = noted.get(step.title)
        if old and step.worker == "agent" and step.verdict == "ok" and not step.note:
            step.verdict, step.note = old["verdict"], old["note"]
        done = ran.get(_same(dataclasses.asdict(step)))
        if done and step.verdict != DROPPED:
            data = step_dict(step, done["status"], done["run_id"])
            kept = done["status"] in (FAILED, CHECKING) or done.get("redo_of") or done.get("tries")  # IP1: "checked: ..."
            data["note"] = done["note"] if kept else data["note"]
            if done.get("fixed_by"):        # M2: its fixers stay authors after an edit
                data["fixed_by"] = done["fixed_by"]
            for key in ("tries", "change", "redo_of", "picked", "ask", "matched"):    # CK1: earlier drafts and Dan's notes; IP2; AC1
                if key in done:
                    data[key] = done[key]
            plan["steps"].append(data)
        else:
            plan["steps"].append(step_dict(step))


RAN = ("done", "failed", CHECKING)     # statuses a draft's step keeps through a recheck


def _same(step: dict) -> tuple:
    """What makes an edited step the same step that ran. A step given to an
    installed tool (G3b) is matched by what was asked, so it stays done if
    the tool is removed or its parameters change."""
    needs = step.get("needs") or ""
    if step.get("uses"):
        return step["title"], NO_WORKER, (step.get("given_input") or "").strip(), needs
    return step["title"], step["worker"], (step["input"] or "").strip(), needs


SUMMARY_CHARS = 80


def summary(plan: dict) -> str:
    """The plan in one line (v0.4 L5): its description's first line that
    isn't empty, cut to 80 characters. No tokens."""
    line = next((l.strip() for l in plan.get("description", "").splitlines() if l.strip()), "")
    line = line.lstrip("#").strip()
    return line if len(line) <= SUMMARY_CHARS else line[:SUMMARY_CHARS - 1].rstrip() + "…"


# --- a run that does something with its result --------------------------------

class AfterRun:
    """Wraps an adapter or tool: runs it, then calls `after(result, workdir)`
    inside the same run, so anything `after` writes is in the run's commit."""

    def __init__(self, inner, after: Callable[[RunResult, Path], None]):
        self._inner = inner
        self._after = after

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def run(self, text: str, workdir: Path) -> RunResult:
        result = self._inner.run(text, workdir)
        self._after(result, workdir)
        return result


def save_new_plan(result: RunResult, workdir: Path, plan_id: int, description: str,
                  planned_by: dict, check: Callable[[list[dict]], list[Step]],
                  may_ask: bool = False, looked_at: Callable[[str, str], bool] = lambda worker, text: False) -> None:
    """After the planner's run: parse and check its answer and write the plan
    file. An answer that can't be used fails the run, with why in stderr.
    A planner that was let ask and did (R4) writes no plan and doesn't fail.
    `looked_at(worker, input)` (IP3): see `mark_checks()`."""
    if result.exit_code != 0:
        return
    if may_ask and reports.parse_questions(result.stdout):
        return
    try:
        steps = check(parse_plan(result.stdout or ""))
    except PlanError as exc:
        result.exit_code = 1
        result.stderr = f"{result.stderr}\nPlan error: {exc}".strip()
        return
    for step in steps:
        if look.missing(workdir, dataclasses.asdict(step)):     # AC2: a name the planner made up says nothing
            step.look = ""
    mark_checks(steps, looked_at)
    write_plan(workdir, plan_id, new_plan(description, steps, planned_by))


def mark_checks(steps: list[Step], looked_at: Callable[[str, str], bool]) -> None:
    """IP3: a step whose tool makes pictures or models with its input (`looked_at`) stops for
    Dan's check when a later step waits for it, whatever the planner said.
    AC1: such a step must make a picture (`shows`), and a step that only
    writes code doesn't stop: Dan doesn't review code.
    Only for a new plan: Dan can untick it, and an edit keeps his choice."""
    used = {number for step in steps if step.verdict != DROPPED for number in step.after}
    for step in steps:
        if step.number in used and step.verdict != DROPPED and step.worker and looked_at(step.worker, step.input):
            step.check = True
        if step.worker and looked_at(step.worker, step.input):
            step.shows = PICTURE
        elif step.draws or (step.worker == "agent" and step.look and step.look.casefold() != look.NONE
                            and step.task_type not in ("code", "review")):
            step.shows = PICTURE        # AC2: art that must match an approved look: Dan sees it before more is built on it
            step.check = step.check or step.number in used
        elif step.worker == "agent" and step.task_type in ("code", "review") and step.shows != PICTURE:
            step.check = False


CODE = {".py", ".js", ".ts", ".css", ".gd", ".gdshader", ".tscn", ".tres", ".cfg", ".godot", ".cs", ".scad",
        ".toml", ".ini", ".json", ".ps1", ".sh", ".bat"}
READABLE = {".md", ".txt", ".yaml", ".yml", ".csv", ".html"}
LOGS = {"state.md", "decisions.md"}     # every agent run may touch these: nothing to approve


LOOK_BESIDE = "your approved look, shown with it"
PICK_FIRST = "Pick one picture (Use this one)"     # the phone keeps such a check open
STEP_PICTURE = re.compile(r"(?m)^([ \t]*image[ \t]*=[ \t]*)step:[ \t]*(\d+)(?=[ \t]*\r?$)")


def picture_users(plan: dict, number: int) -> list[int]:
    """AC1: the steps still to run whose image=step:<number> starts from one picture of that step."""
    return [s["number"] for s in plan["steps"] if s["status"] in (PENDING, FAILED)
            and any(int(m.group(2)) == number for m in STEP_PICTURE.finditer(s.get("input") or ""))]


def result_files(step: dict, folder: Path, run) -> list[str]:
    """AC1: the files step's check is about (`outputs.check_files()`)."""
    return outputs.check_files(folder, json.loads(run["files_changed"] or "[]"), run["stdout"],
                               tool=step["worker"] not in TEXT_WORKERS)


def after_check(step: dict, folder: Path, run) -> tuple[str, str]:
    """AC1: what a checked step that ran well becomes, and its note: waiting
    for Dan if it made something he can judge, done if it only made code (or
    a 3D file with no picture), failed if it had to make a picture and
    didn't. An empty check was approved by mistake before."""
    waiting = CHECKING, f"waiting for your check (run #{run['id']})"
    if outputs.for_check(folder, result_files(step, folder, run))[0]:
        return waiting
    exists = [Path(f) for f in result_files(step, folder, run) if (folder / f).is_file()]
    if step.get("shows") == PICTURE:
        if any(p.suffix.lower() in outputs.MODELS for p in exists):
            if look.named(folder, step.get("look")):        # AC2: nothing is built on it before Dan compared it
                return FAILED, (f"made a 3D file with no preview picture, so it can't be compared with your approved "
                                f"look {step['look']} (run #{run['id']}): Retry with a preview")
            return "done", f"made a 3D file with no preview picture, so there was nothing to check (run #{run['id']})"
        return FAILED, (f"made no picture to look at (run #{run['id']}): read its report, then Retry. "
                        "Skip it only if nothing had to change")
    if any(p.suffix.lower() in outputs.SOUNDS or (p.suffix.lower() in READABLE and p.name.lower() not in LOGS)
           for p in exists):
        return waiting
    if step["worker"] == "agent" and (step.get("task_type") == "code" or any(p.suffix.lower() in CODE for p in exists)):
        return "done", f"only code to check, so it went on: an AI reviews the code (run #{run['id']})"
    if not (run["stdout"] or "").strip():
        if step["worker"] in TEXT_WORKERS:
            return FAILED, f"made nothing and reported nothing (run #{run['id']}): Retry"
        return "done", f"made nothing to look at, so there was nothing to check (run #{run['id']})"
    return waiting


def check_question(step: dict, folder: Path, run) -> str:
    """AC1: the one question Dan's check asks: the planner's, else a plain one."""
    approved = [one.name for one in look.shown(folder, step)] if step.get("shows") == PICTURE else []
    if step.get("look_for"):
        return f"{step['look_for']}{f' Does it still match {LOOK_BESIDE}?' if approved else ''}"
    files = outputs.choices(folder, result_files(step, folder, run))
    if len(files) > 1 and step["worker"] == "comfyui":
        return "Which one is closest to what you asked for?"
    if files and approved:
        return f"Does this match {LOOK_BESIDE}?"
    if files:
        return "Does this look like what you asked for, and match the look you approved before?"
    return "Is this what you wanted?"


def write_answer(path: str) -> Callable[[RunResult, Path], None]:
    """For a Qwen step: write its answer to `path` in the project."""
    def after(result: RunResult, workdir: Path) -> None:
        if result.exit_code != 0:
            return
        target = workdir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(unfence(result.stdout or "") + "\n", encoding="utf-8")
    return after


def unfence(text: str) -> str:
    """The text inside one ``` fence around the whole answer, else the text."""
    text = text.strip()
    if text.startswith("```") and text.endswith("```") and "\n" in text:
        return text.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    return text


# --- running ------------------------------------------------------------------

def is_active(project_id: int) -> bool:
    with _lock:
        return project_id in _active


def any_active() -> bool:
    with _lock:
        return bool(_active)


def start_unchanged(folder: Path, plan_id: int, project_id: int, plan: dict,
                    expect: str | None = None) -> bool:
    """Write the plan as started, under the lock, only if what was declined
    (G5) is still what the person saw, and (`expect`, the phone, PA6) the
    whole saved plan still has that fingerprint; else release the claim
    and False."""
    with _lock:
        current = read_plan(folder, plan_id)
        if current is not None:     # the caller's claim is the only run: a `running` file is left over
            _recover(current)
        if (current is None or current.get("declined", []) != plan.get("declined", [])
                or (expect is not None and fingerprint(current) != expect)):
            _active.discard(project_id)
            return False
        try:
            write_plan(folder, plan_id, plan)
        except OSError:             # not started: the project must not stay busy
            _active.discard(project_id)
            raise
        return True


def write_draft_unchanged(folder: Path, plan_id: int, project_id: int, plan: dict, read_as: str) -> bool:
    """Write an edited draft, under the lock, only if the saved plan is still
    the one the edit started from (`read_as`, its fingerprint) and isn't
    running: an approval that landed meanwhile (the phone, PA6, or another
    tab) is never overwritten. False if it changed."""
    with _lock:
        current = read_plan(folder, plan_id, project_id)
        if current is None or fingerprint(current) != read_as or project_id in _active:
            return False
        write_plan(folder, plan_id, plan)
        return True


def write_keeping_declined(folder: Path, plan_id: int, project_id: int, plan: dict,
                           read_as: str) -> bool:
    """Write a draft back (a recheck, an approval that didn't start) only if
    the saved plan is still the one read (`read_as`, its fingerprint) and
    isn't running, so an approval that landed meanwhile (the phone, PA6, or
    another tab) is never overwritten. What was declined (G5) is kept from
    the saved file. False if it changed."""
    with _lock:
        current = read_plan(folder, plan_id, project_id)
        if current is None or fingerprint(current) != read_as or project_id in _active:
            return False
        plan["declined"] = current.get("declined", [])
        write_plan(folder, plan_id, plan)
        return True


def claim(project_id: int) -> bool:
    """Mark the project as running a plan; False if it already is."""
    with _lock:
        if project_id in _active:
            return False
        _active.add(project_id)
        return True


def stop_run(project_id: int, run_id: int, going: Callable[[], bool]) -> bool:
    """RV7: ask a run to stop, if `going()` says it hasn't ended; whether it
    was asked. If a plan is running here the run is that plan's (a project does
    one thing at a time): its thread starts no other step, fix or summary. The
    plan then needs Dan, and Carry on starts it again. Under the lock the
    plan's thread picks its next step with, so it can't slip in between."""
    with _lock:
        if not stopping.ask(run_id, going):
            return False
        if project_id in _active:
            _paused.add(project_id)
        return True


def _is_paused(project_id: int) -> bool:
    with _lock:
        return project_id in _paused


def next_step(plan: dict) -> dict | None:
    """The first pending step whose `after` steps all finished well (only
    `plan["single"]` when one step of a draft runs)."""
    status = {step["number"]: step["status"] for step in plan["steps"]}
    for step in plan["steps"]:
        if plan.get("single") not in (None, step["number"]):
            continue
        if step["status"] == PENDING and all(status.get(n) in FINISHED_OK for n in step["after"]):
            return step
    return None


STOPPED_NOTE = "you stopped it"


def was_stopped(plan: dict) -> bool:
    """RV7: it needs Dan only because he stopped a step, not for a failure."""
    failed = [step for step in plan["steps"] if step["status"] == FAILED]
    return bool(failed) and all((step.get("note") or "").startswith(STOPPED_NOTE) for step in failed)


def can_carry_on(plan: dict) -> bool:
    """CK3: a settled plan (`checking` or `attention`) with a step that can
    run now, or a `checking` plan with no step left waiting for a check
    (starting it settles it): an answer was saved while the plan couldn't
    start again."""
    if plan["status"] not in (CHECKING, ATTENTION):
        return False
    return next_step(plan) is not None or (
        plan["status"] == CHECKING and not any(s["status"] == CHECKING for s in plan["steps"]))


def can_run_alone(plan: dict, step: dict) -> list[int] | None:
    """For one step of a draft: None if it can run now, else the steps it
    still waits for (empty if it can't run for another reason)."""
    fails_with_advice = step.get("no_free") or (step.get("needs") in plan.get("declined", []))   # G5
    if step["status"] not in (PENDING, FAILED) or step["verdict"] == "blocked" or (
            step["verdict"] == "needs tool" and not step.get("install") and not fails_with_advice):
        return []
    status = {s["number"]: s["status"] for s in plan["steps"]}
    waits = [n for n in step["after"] if status.get(n) not in FINISHED_OK]
    return waits or None


def settle(plan: dict) -> None:
    """The plan's status once nothing more can run."""
    if plan["status"] == STOPPED:
        return
    if plan.pop("single", None):
        plan["status"] = DRAFT
        return
    live = [s for s in plan["steps"] if s["status"] not in (DROPPED, CANCELLED)]
    if all(s["status"] in FINISHED_OK for s in live):
        plan["status"] = DONE
    elif any(s["status"] == CHECKING for s in live) and not any(s["status"] == FAILED for s in live):
        plan["status"] = CHECKING       # CK1: only Dan's check holds it
    else:
        plan["status"] = ATTENTION


def waiting_on(plan: dict, step: dict) -> list[int]:
    """The failed or cancelled steps this pending step waits for, directly."""
    status = {s["number"]: s["status"] for s in plan["steps"]}
    return [n for n in step["after"] if status.get(n) in (FAILED, CANCELLED, PENDING)]


Prepare = Callable[[dict, dict], tuple[object, str, str, str, str | None, str]]


def rest_if_limited(run, minutes: int = limits.DEFAULT_REST_MINUTES) -> bool:
    """If this finished run failed because its agent is out of usage, rest
    the agent so the router passes it over; True if so."""
    if run is None or not limits.hit_limit(run["exit_code"], run["stdout"], run["stderr"]):
        return False
    limits.rest(run["agent"], minutes)
    return True


def _cannot_draw(step: dict, folder: Path, run, minutes: int) -> bool:
    """PM2: whether a drawing step made no picture as its agent's picture tool
    is out; that agent then draws nothing until it is back. The run itself may say it went well."""
    if not step.get("draws") or run["exit_code"] == EXIT_STOPPED or not limits.pictures_out(run["stdout"], run["stderr"]):
        return False
    if any(Path(name).suffix.lower() in outputs.IMAGES and (folder / name).is_file() for name in result_files(step, folder, run)):
        return False
    limits.rest_pictures(run["agent"], f"{run['stdout']}\n{run['stderr']}", minutes)
    return True


def finish(db_path: Path, project_id: int, folder: Path, plan_id: int, prepare: Prepare,
           after_run: Callable[[], None], rest_minutes: int = limits.DEFAULT_REST_MINUTES,
           summarize: Callable[[dict], int | None] | None = None,
           fix: Callable[[int, Callable[[], bool], bool], tuple[int | None, list[str]]] | None = None) -> None:
    """Run the plan's steps until none can run. `prepare(step, plan)` gives
    (runner, text, asked, agent, model, note) or raises StepError;
    `after_run()` follows each run (the asset rescan). The caller has
    claim()ed the project. Never raises for a failed step. An agent step
    that failed for its agent's usage limit goes back to pending, for
    another agent (see the module docstring). `summarize(plan)` (R5), for a
    plan that settled done or needing Dan, runs its summary and gives the
    run's id (or None); it must not raise. It runs before the plan is
    announced, with the project still claimed. `fix(failed run id,
    still_running, announce)` (M2) may fix a failed step and run it again before the
    step counts as failed: (the id of the run that worked, or None; the
    agents that made fixes). It must not raise, and must start nothing once
    `still_running()` is False (Stop)."""
    to_check = None         # CK5: (step, run) that just began waiting for a check
    try:
        while True:
            with _lock:
                plan = read_plan(folder, plan_id)
                if plan is None:
                    return
                paused = _is_paused(project_id)
                step = next_step(plan) if plan["status"] == RUNNING and not paused else None
                if step is None:
                    settle(plan)
                    if summarize is not None and not paused and plan["status"] in (DONE, ATTENTION):
                        plan["summarizing"] = True      # the plan page keeps polling meanwhile
                    write_plan(folder, plan_id, plan)
                    break           # settled: summary and announcement below
                try:
                    runner, text, asked, agent, model, note = prepare(step, plan)
                except StepError as exc:
                    step["status"], step["note"] = FAILED, str(exc)
                    write_plan(folder, plan_id, plan)
                    continue
                with closing(connect(db_path)) as conn:
                    title = f"Plan {plan_id}, step {step['number']}: {step['title']}"
                    if step.get("phase") == "install":
                        title = f"Plan {plan_id}, step {step['number']}: install {step['install_tried']}"
                    task_id = create_task(conn, project_id, title, step["input"] or step["title"],
                                          step["task_type"] if step["worker"] == "agent" else "other",
                                          asked, step.get("redo_of") or plan.get("last_run_id"))
                    run_id = start_run(conn, task_id, agent, model)
                step["status"], step["run_id"] = RUNNING, run_id
                plan["last_run_id"] = run_id
                write_plan(folder, plan_id, plan)
            note = f"step {step['number']} of plan {plan_id}; {note}".rstrip("; ")
            # One step of a draft is announced as a run; a whole plan announces itself once.
            execute_run(db_path, run_id, runner, text, folder, note, announce=bool(plan.get("single")))
            after_run()
            fixed_by, fixers = _try_fix(db_path, project_id, folder, plan_id, step, run_id, fix,
                                          bool(plan.get("single")))
            if fixed_by is not None:
                run_id = fixed_by
            with _lock, closing(connect(db_path)) as conn:
                run = get_run(conn, run_id)
                ok = run["exit_code"] == 0
                undrawn = _cannot_draw(step, folder, run, rest_minutes)
                # Out of pictures only: the agent still gets other work, which says so if it is out of that too.
                limited = undrawn or (step["worker"] == "agent" and rest_if_limited(run, rest_minutes))
                plan = read_plan(folder, plan_id)
                for saved in plan["steps"]:
                    if saved["number"] != step["number"]:
                        continue
                    if saved.pop("phase", None) == "install":     # G3b: the step itself runs next
                        saved["status"] = PENDING if ok else FAILED
                        saved["note"] = (f"installed {saved['install_tried']} (run #{run_id})" if ok else
                                         f"installing {saved['install_tried']} failed: see run #{run_id}")
                        if plan["status"] == STOPPED:      # Stop: the step itself never starts
                            saved["status"] = CANCELLED
                            saved["note"] += "; the plan was stopped before the step ran"
                    elif limited:
                        saved["status"] = PENDING
                        saved["note"] = (f"{run['agent']} hit its {'picture' if undrawn else 'usage'} limit (run #{run_id}), "
                                         "so another agent takes it")
                        if saved.get("agent") == run["agent"]:     # a pick that can't run now
                            saved["agent"] = ""
                        if saved.get("reviewer") == run["agent"]:
                            saved.pop("reviewer")
                    else:
                        saved["status"] = "done" if ok else FAILED
                        if run["exit_code"] == EXIT_STOPPED:
                            saved["note"] = f"{STOPPED_NOTE} (run #{run_id})"
                        if ok and saved.get("check"):       # CK1: Dan looks first
                            saved["status"], checked = after_check(saved, folder, run)
                            if saved["status"] == CHECKING:
                                saved["tries"] = [*saved.get("tries", ()), run_id]
                                saved["ask"] = check_question(saved, folder, run)
                            else:
                                saved["note"] = checked
                        if saved["status"] in ("done", CHECKING):   # a redo that made nothing keeps his notes
                            saved.pop("change", None)
                            saved.pop("redo_of", None)
                            saved.pop("picked", None)       # IP2: a pick names a picture of an older try
                        if fixers:
                            saved["fixed_by"] = sorted({*saved.get("fixed_by", ()), *fixers})
                        if fixed_by is not None:
                            saved["run_id"] = plan["last_run_id"] = run_id
                            saved["note"] = f"failed, then fixed and run again (run #{run_id})"
                        if saved["status"] == CHECKING:
                            saved["note"] = f"{saved['note']}; {checked}" if fixed_by is not None else checked
                            if not plan.get("single"):      # CK5: a whole plan says so at once
                                to_check = (dict(saved), dict(run))
                write_plan(folder, plan_id, plan)
            if to_check:
                _announce_check(db_path, project_id, folder, plan_id, *to_check,
                                picture_users(plan, to_check[0]["number"]))
                to_check = None
        # Settled. Outside the lock: a summary run takes a while.
        if plan.get("summarizing"):
            summary_run = summarize(plan)
            with _lock:
                plan = read_plan(folder, plan_id) or plan
                plan.pop("summarizing", None)
                if summary_run is not None:
                    plan["summary_run"] = summary_run
                write_plan(folder, plan_id, plan)
        _announce(db_path, project_id, folder, plan_id, plan)
    finally:
        with _lock:
            _active.discard(project_id)
            _paused.discard(project_id)


def _try_fix(db_path: Path, project_id: int, folder: Path, plan_id: int, step: dict,
             run_id: int, fix, announce: bool) -> tuple[int | None, list[str]]:
    """M2: a step's run that failed, not while installing and not in a
    stopped plan, goes to `fix`: (the run that worked instead, or None; the
    agents that made fixes)."""
    if fix is None or step.get("phase") == "install":
        return None, []
    if step.get("change") and step["worker"] in WORD_TOOLS:
        return None, []         # PS1: a retry there would draw without his words
    with closing(connect(db_path)) as conn:
        run = get_run(conn, run_id)
    if run is None or run["exit_code"] == 0:
        return None, []

    def still_running() -> bool:
        with _lock:
            plan = read_plan(folder, plan_id)
        return plan is not None and plan["status"] == RUNNING and not _is_paused(project_id)

    if not still_running():
        return None, []
    return fix(run_id, still_running, announce)     # a whole plan announces itself once


def _announce(db_path: Path, project_id: int, folder: Path, plan_id: int, plan: dict) -> None:
    """A `plan_settled` event (app/events.py) for a plan that is done or needs Dan."""
    if plan["status"] not in (DONE, ATTENTION):
        return
    report = None       # R5/R6: the plan's summary run, as {"Done", "Needs you", "Next"}
    with closing(connect(db_path)) as conn:
        row = conn.execute("SELECT name, uid FROM projects WHERE id = ?", (project_id,)).fetchone()
        run = get_run(conn, plan["summary_run"]) if plan.get("summary_run") else None
    if run is not None and run["project_id"] == project_id and run["exit_code"] == 0:
        report = reports.parse_summary(run["stdout"])
    events.emit("plan_settled", project_id=project_id, project_name=row["name"] if row else "",
                project_uid=row["uid"] if row else None,
                plan_id=plan_id, status=plan["status"], stopped=was_stopped(plan), summary=summary(plan), report=report,
                folder=folder)


def _announce_check(db_path: Path, project_id: int, folder: Path, plan_id: int, step: dict, run,
                    pick_for: list[int]) -> None:
    """CK5: a `step_checking` event (app/events.py) for a step of a whole plan
    that began waiting for Dan's check; other steps may still be running."""
    with closing(connect(db_path)) as conn:
        row = conn.execute("SELECT name, uid FROM projects WHERE id = ?", (project_id,)).fetchone()
    try:
        files = json.loads(run["files_changed"] or "[]")
    except (TypeError, ValueError):
        files = []
    files = outputs.check_files(folder, files, run["stdout"],       # AC1: what the page shows
                                tool=step["worker"] not in TEXT_WORKERS)
    events.emit("step_checking", project_id=project_id, project_name=row["name"] if row else "",
                project_uid=row["uid"] if row else None, plan_id=plan_id, step=step["number"],
                title=step["title"], worker=step["worker"], run_id=run["id"], files=files, folder=folder,
                ask=step.get("ask", ""), pick_for=pick_for,
                looks=[(one.name, one.path) for one in look.shown(folder, step)])


def set_declined(folder: Path, plan_id: int, project_id: int, capability: str, declined: bool) -> str | None:
    """Go on without the free option for a capability (G5), or take that
    back, on a draft read again under the lock, so a plan approved meanwhile
    is never written over. Why not, or None."""
    with _lock:
        plan = read_plan(folder, plan_id, project_id)     # the page's restart recovery too
        if plan is None or plan["status"] != DRAFT or project_id in _active:
            return "Only a draft plan can change that."
        needed = {s["needs"] for s in plan["steps"] if s["verdict"] == "needs tool" and s.get("needs")
                  and s["status"] == PENDING}
        if declined and capability not in needed:
            return f"No step of this plan needs {capability} now. Press Recheck."
        plan["declined"] = [c for c in plan.get("declined", []) if c != capability] + (
            [capability] if declined else [])
        write_plan(folder, plan_id, plan)
        return None


def set_agent(folder: Path, plan_id: int, number: int, agent: str) -> bool:
    """Pick the agent for a pending or failed agent step ("" lets the router
    pick), even while the plan runs. False if the step can't change now."""
    with _lock:
        plan = read_plan(folder, plan_id)
        step = next((s for s in plan["steps"] if s["number"] == number), None) if plan else None
        if step is None or step["worker"] != "agent" or step["status"] not in (PENDING, FAILED):
            return False
        step["agent"] = agent
        if step.get("final"):
            step.pop("reviewer", None)
        write_plan(folder, plan_id, plan)
        return True


TEXT_WORKERS = ("agent", "ollama")     # workers that read Dan's notes; a tool takes new input instead
WORD_TOOLS = ("comfyui",)       # PS1, PM3: tools that take his words too (app/plain_change.py)


def answer_check(folder: Path, plan_id: int, project_id: int, number: int, seen_run: int,
                 change: str | None = None, new_input: str | None = None,
                 picked: str | None = None) -> tuple[str | None, dict | None]:
    """CK1: Dan's answer to a step waiting for his check, written under the
    lock, only if its last try is still the run he looked at (`seen_run`).
    `change` and `new_input` both None: Looks good, the step is done. Otherwise
    Change it: the step is pending again, following that run (`redo_of`),
    with his notes (`change`, for an agent or Qwen) or a tool's new input;
    a WORD_TOOLS step takes either, or both (PS1).
    `picked` (IP2): Looks good, and the one picture of that run Dan chose
    (a path in the project; the caller checks the run made it).
    (Why not, or None; the plan as written.) The caller starts the plan
    again unless it is still running."""
    looks_good = change is None and new_input is None      # an empty change is never an approval
    change = (change or "").strip()
    new_input = None if new_input is None else "\n".join(new_input.strip().splitlines())    # a form's CRLF
    with _lock:
        plan = read_plan(folder, plan_id, project_id)
        step = next((s for s in plan["steps"] if s["number"] == number), None) if plan else None
        if step is None or step["status"] != CHECKING or plan["status"] == STOPPED:
            return "That step isn't waiting for a check.", None
        if project_id in _active and (plan["status"] != RUNNING or plan.get("single")):
            # CK2: a settled plan still summing up, or one step of a draft running: nothing would run it
            return "The plan is busy finishing a step; try again in a moment.", None
        if (step.get("tries") or [None])[-1] != seen_run:
            return "That step ran again meanwhile. Look at its latest try.", None
        if looks_good and picked:
            step["status"], step["picked"] = "done", picked
            step["note"] = f"checked: picked {Path(picked).name} (run #{seen_run})"
        elif looks_good:
            step["status"], step["note"] = "done", f"checked: looks good (run #{seen_run})"
            step.pop("picked", None)
        elif step["worker"] in TEXT_WORKERS or (change and step["worker"] in WORD_TOOLS):
            if not change:
                return "Say what to change.", None
            if new_input and step["worker"] in WORD_TOOLS:
                step["input"] = new_input
                if step.get("uses"):
                    step["given_input"] = new_input
            step["status"], step["change"], step["redo_of"] = PENDING, change, seen_run
            step["note"] = f"to change (run #{seen_run}): {_cut(change)}"
        else:
            if not new_input or new_input == "\n".join((step["input"] or "").strip().splitlines()):
                return "A tool can't read notes: change its input (prompt, seed...).", None
            step["status"], step["input"], step["redo_of"] = PENDING, new_input, seen_run
            if step.get("uses"):        # G3b: a recheck rebuilds the input from given_input; Dan's wins
                step["given_input"] = new_input
            step.pop("change", None)
            step["note"] = f"to run again with new input (after run #{seen_run})"
        write_plan(folder, plan_id, plan)
        return None, plan


def last_try_back(folder: Path, plan_id: int, project_id: int, number: int, seen_run: int,
                  restore: Callable[[int], tuple[str | None, str]]) -> str | None:
    """PM3: a new try can be worse, and saves over the last one's pictures: the
    check goes back to the try before `seen_run`. `restore(run id)` puts its
    files back and gives (why not or None, its settings). Why not, or None."""
    with _lock:
        plan = read_plan(folder, plan_id, project_id)
        step = next((s for s in plan["steps"] if s["number"] == number), None) if plan else None
        if step is None or step["status"] != CHECKING or plan["status"] == STOPPED or step["worker"] not in WORD_TOOLS:
            return "That step isn't waiting for a check."
        tries = step.get("tries") or []
        if len(tries) < 2:
            return "There is no earlier try."
        if tries[-1] != seen_run:
            return "That step ran again meanwhile. Look at its latest try."
        if project_id in _active:       # what is put back would count as the running step's work
            return "The plan is busy with a step; try again when it is done."
        error, settings = restore(tries[-2])
        if error:
            return error
        step["tries"], step["run_id"] = tries[:-1], tries[-2]
        step["input"] = settings or step["input"]
        if step.get("uses"):            # G3b: as in answer_check()
            step["given_input"] = step["input"]
        step["note"] = f"waiting for your check (run #{tries[-2]}, brought back)"
        write_plan(folder, plan_id, plan)
        return None


def note_settings(folder: Path, plan_id: int, number: int, text: str) -> None:
    """PS1: the settings a step's running run really uses go into its brief
    file, which Run again, a follow-up and Fix and retry read."""
    plan = read_plan(folder, plan_id)
    step = next((s for s in plan["steps"] if s["number"] == number), None) if plan else None
    if step and step.get("run_id"):
        (folder / f"runs/{step['run_id']}-brief.md").write_text(text, encoding="utf-8")


def save_input(folder: Path, plan_id: int, number: int, text: str) -> None:
    """PS1: the settings a step's picture was made with, for his next change."""
    with _lock:
        plan = read_plan(folder, plan_id)
        for step in plan["steps"] if plan else ():
            if step["number"] == number:
                step["input"] = text
                if step.get("uses"):        # G3b: a recheck rebuilds the input from given_input
                    step["given_input"] = text
        if plan:
            write_plan(folder, plan_id, plan)


def _cut(text: str, size: int = 80) -> str:
    line = " ".join(text.split())
    return line if len(line) <= size else line[:size - 1].rstrip() + "…"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def stop(folder: Path, plan_id: int) -> None:
    """Stop a running plan, or one that needs attention or a check: the step
    running now finishes, every step not run yet is cancelled (a step
    waiting for a check stays as it ran)."""
    with _lock:
        plan = read_plan(folder, plan_id)
        if plan is None or plan["status"] not in (RUNNING, ATTENTION, CHECKING) or plan.get("single"):
            return      # one step of a draft: it finishes, nothing follows it
        plan["status"] = STOPPED
        for step in plan["steps"]:
            if step["status"] in (PENDING, FAILED):
                step["status"] = CANCELLED
        write_plan(folder, plan_id, plan)
