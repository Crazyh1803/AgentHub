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

from app import outputs, plans, reports
from app.runs import QUESTIONS

MAX_TURNS = 20
MAX_PICTURES = 4
PICTURE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ASKED_HEADING = "## You asked, before starting\n"
ANSWERS_HEADING = "\n\n## Answers\n"
ANSWERS_END = "\n\nDon't ask again: go ahead with the work."
# Only what a bubble shows: never the diff or stderr, on every 2 s poll.
TURN_QUERY = """
SELECT runs.id, runs.agent, runs.command, runs.exit_code, runs.finished_at, runs.files_changed,
       unpack(run_texts.stdout) AS stdout, runs.answers, tasks.title, tasks.description, tasks.status AS task_status,
       tasks.project_id, tasks.follows_run_id, projects.path AS project_path
FROM runs
JOIN tasks ON tasks.id = runs.task_id
JOIN projects ON projects.id = tasks.project_id
LEFT JOIN run_texts ON run_texts.run_id = runs.id
WHERE runs.id = ?
"""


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
    pictures: list[str] = field(default_factory=list)   # images it made, still on disk
    videos: list[str] = field(default_factory=list)     # videos it made, the same


def pictures(folder: Path, files: list[str], types: set[str] = PICTURE_TYPES) -> list[str]:
    """The images (or other `types`) among a run's changed files that are still in the project,
    at most MAX_PICTURES, for its bubble (C1: a sketch shows itself)."""
    found = []
    for rel in files:
        if Path(rel).suffix.lower() in types and (folder / rel).is_file():
            found.append(rel)
            if len(found) == MAX_PICTURES:
                break
    return found


def request_only(description: str) -> str:
    """A plan's goal without the questions and answers the planner was given
    (R4 put them after it), for its "you" bubble."""
    return (description or "").split("\n\n" + ASKED_HEADING, 1)[0].strip()


def you_said(run, questions: list[str] | None = None) -> tuple[str, bool]:
    """(text, is_answers): the answers if this run answers another's
    questions, else the request. `reports.answered()` wrote the answers
    between the questions it lists (`questions`, the asking run's) and a
    fixed last line, so a heading inside the answers stays theirs."""
    description = (run["description"] or "").strip()
    if run["answers"] is not None and description.endswith(ANSWERS_END.strip()):
        body = description.removesuffix(ANSWERS_END.strip())
        if questions:
            asked = "\n".join(f"{n}. {q}" for n, q in enumerate(questions, 1))
            marker = f"{ASKED_HEADING}{asked}{ANSWERS_HEADING}"
        else:
            marker = ANSWERS_HEADING
        if marker in body:
            return body.split(marker, 1)[1].strip(), True
    return description or run["title"], False


def turn(run, style: str, is_tool: Callable[[sqlite3.Row], bool],
         asked: list[str] | None = None) -> Turn:
    """One run as a chat turn. `style`: the report style (detailed or summary);
    `asked`: the questions this run answers, if it does."""
    text, answered = you_said(run, asked)
    item = Turn(dict(run), text, answered, is_tool=is_tool(run),
                files=json.loads(run["files_changed"] or "[]"))
    if run["finished_at"] is None:
        item.working = True
        return item
    item.pictures = pictures(Path(run["project_path"]), item.files)
    item.videos = pictures(Path(run["project_path"]), item.files, outputs.VIDEOS)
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
    def load(some_id):
        return conn.execute(TURN_QUERY, (some_id,)).fetchone() if some_id else None

    turns, seen = [], set()
    run = load(run_id)
    project_id = run["project_id"] if run is not None else None
    while run is not None and run["id"] not in seen and run["project_id"] == project_id:
        if len(turns) == MAX_TURNS:
            return list(reversed(turns)), run["id"]
        seen.add(run["id"])
        asking = load(run["answers"]) if run["answers"] else None
        asked = reports.parse_questions(asking["stdout"]) if asking is not None else None
        turns.append(turn(run, style, is_tool, asked))
        run = load(run["follows_run_id"])
    return list(reversed(turns)), None
