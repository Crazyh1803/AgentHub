"""A project type's one-button pipeline (v0.3 step 5).

The type's `pipeline` list names tools in order, e.g. for 3d-print:
openscad, then creality_print, then printer. Pressing the button runs each
step that has a tool as an ordinary tool run (its own task, run and git
commit), each step's task following the run before it, and stops at the
first step that fails. No agent and no tokens.

A step whose tool does not exist yet (printer, until v0.3 step 6) is shown
as "not built yet" and skipped. A step whose tool exists but cannot run
(unavailable, or not `can_drive: [hub]`) stops the pipeline from starting.

While a pipeline runs, its project counts as busy (`is_active()`), so no
task can slip in between two steps.
"""

import sqlite3
import threading
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from app import stopping
from app.db import connect
from app.router import pick_tool
from app.runs import create_task, execute_run, get_run, start_run

_active: set[int] = set()       # project ids with a pipeline in progress
_lock = threading.Lock()


@dataclass
class Step:
    tool: str
    note: str           # the type's description of the step
    # "ready", "blocked" (exists but can't run), "missing" (not built yet) or
    # "skipped" (an optional tool, such as the printer, that can't run now)
    state: str
    reason: str = ""


def load_steps(project_type: Mapping, tools: Mapping, tool_health: Mapping[str, bool],
               drivers: Callable[[str], list[str]]) -> list[Step]:
    """The type's pipeline as steps. `drivers(tool)` is the tool's can_drive."""
    steps = []
    for entry in project_type.get("pipeline") or []:
        if isinstance(entry, Mapping) and len(entry) == 1:
            tool, note = next(iter(entry.items()))
        else:
            tool, note = str(entry), ""
        tool, note = str(tool), str(note or "")
        if tool not in tools:
            steps.append(Step(tool, note, "missing", "not built yet, skipped"))
            continue
        route = pick_tool(tool, tool_health, drivers(tool))
        if route.agent is None and getattr(tools[tool], "optional", False):
            steps.append(Step(tool, note, "skipped", route.reason + "; skipped"))
        elif route.agent is None:
            steps.append(Step(tool, note, "blocked", route.reason))
        else:
            steps.append(Step(tool, note, "ready"))
    return steps


def is_active(project_id: int) -> bool:
    with _lock:
        return project_id in _active


def any_active() -> bool:
    with _lock:
        return bool(_active)


def start(conn: sqlite3.Connection, project_id: int, title: str, steps: list[tuple[str, str]]) -> int:
    """Mark the project busy and create the first step's task and run.
    `steps` is [(tool, parameters)] for the steps that will run. Returns the
    first run's id; finish() does the rest in the background."""
    with _lock:
        _active.add(project_id)
    return _new_run(conn, project_id, title, steps, 0, None)


def finish(db_path: Path, project_id: int, folder: Path, title: str, steps: list[tuple[str, str]],
           first_run_id: int, prepare: Callable[[str], object], after_run: Callable[[], None]) -> None:
    """Run the steps one after another, starting with the run start() made.
    `prepare(tool)` gives the tool object for a run; `after_run()` is called
    after each run (the asset rescan). Stops at the first failure. Meant for
    a background thread; never raises for a failed step."""
    try:
        run_id = first_run_id
        for index, (tool, params) in enumerate(steps):
            note = f"step {index + 1} of {len(steps)} of the pipeline"
            execute_run(db_path, run_id, prepare(tool), params, folder, note)
            after_run()
            if index == len(steps) - 1:
                break
            with closing(connect(db_path)) as conn:
                if get_run(conn, run_id)["exit_code"] != 0 or stopping.asked(run_id):
                    break
                run_id = _new_run(conn, project_id, title, steps, index + 1, run_id)
    finally:
        with _lock:
            _active.discard(project_id)


def _new_run(conn, project_id: int, title: str, steps: list[tuple[str, str]], index: int,
             follows: int | None) -> int:
    tool, params = steps[index]
    task_title = f"{title}: step {index + 1} of {len(steps)}, {tool}"
    task_id = create_task(conn, project_id, task_title, params, "other", tool, follows)
    return start_run(conn, task_id, tool)
