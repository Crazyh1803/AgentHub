"""A run's thread as a chat (C1, Dan 2026-12-09).

`thread()` walks a run's follow-up chain back (tasks.follows_run_id) and gives each
run as one turn: what you said (the request, or the answers you gave) and what the
agent said (still working, its questions, its summary or its output). Only the
run page uses it; deleting this module means deleting that part of `_run.html`
and its lines in app/main.py.
"""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app import plans, reports
from app.runs import QUESTIONS, get_run

MAX_TURNS = 20
ANSWERS_HEADING = "\n## Answers\n"
ANSWERS_END = "\n\nDon't ask again: go ahead with the work."


@dataclass
class Turn:
    run: dict
    you: str                        # what you said: the request, or your answers
    answered: bool = False          # `you` is the answers to the run before
    working: bool = False           # not finished yet
    failed: bool = False
    is_tool: bool = False
    questions: list[str] | None = None
    summary: dict[str, str] | None = None
    output: str = ""                # shown when there is no summary or questions
    plan_id: int | None = None      # a planner run that wrote a plan file
    files: list[str] = field(default_factory=list)


def you_said(run) -> tuple[str, bool]:
    """(text, is_answers): the answers if this run answers another's
    questions (R3: they sit at the end of its description), else the request."""
    description = (run["description"] or "").strip()
    if run["answers"] is not None and ANSWERS_HEADING in description:
        text = description.rsplit(ANSWERS_HEADING, 1)[1].removesuffix(ANSWERS_END.strip()).strip()
        return text, True
    return description or run["title"], False


def turn(run, style: str, is_tool: Callable[[sqlite3.Row], bool]) -> Turn:
    """One run as a chat turn. `style`: the report style (detailed or summary)."""
    text, answered = you_said(run)
    item = Turn(dict(run), text, answered, is_tool=is_tool(run),
                files=json.loads(run["files_changed"] or "[]"))
    if run["finished_at"] is None:
        item.working = True
        return item
    item.failed = run["exit_code"] != 0
    if not item.is_tool and run["task_status"] == QUESTIONS:
        item.questions = reports.parse_questions(run["stdout"])
    if item.questions is None and not item.is_tool and style == "summary":
        item.summary = reports.parse_summary(run["stdout"])
    if item.questions is None and item.summary is None:
        item.output = run["stdout"] or ""
    if plans.plan_path(Path(run["project_path"]), run["id"]).is_file():
        item.plan_id = run["id"]
    return item


def thread(conn: sqlite3.Connection, run_id: int, style: str,
           is_tool: Callable[[sqlite3.Row], bool]) -> tuple[list[Turn], int | None]:
    """(turns oldest first, ending with `run_id`; the run before the oldest
    shown, if the thread is longer than MAX_TURNS). Stays in one project."""
    turns, seen = [], set()
    run = get_run(conn, run_id)
    project_id = run["project_id"] if run is not None else None
    while run is not None and run["id"] not in seen and run["project_id"] == project_id:
        if len(turns) == MAX_TURNS:
            return list(reversed(turns)), run["id"]
        seen.add(run["id"])
        turns.append(turn(run, style, is_tool))
        run = get_run(conn, run["follows_run_id"]) if run["follows_run_id"] else None
    return list(reversed(turns)), None
