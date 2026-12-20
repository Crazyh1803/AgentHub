"""The hub fills in a project's breadcrumb when work finishes (Dan, 2026-12-09).

A listener on `app/events.py`: after a run (`run_finished`) or a whole plan
(`plan_settled`) the project's breadcrumb becomes one short line of what was
just done, plus STATE.md's first Next line. No tokens. The newest wins: it
replaces whatever the breadcrumb held, Dan's own words included (his choice),
and Dan can still type over it. In Summary style it adds the agent's own
Done / Needs you / Next (R6), and a run that asked first lists its
questions. Deleting this module means deleting it and its lifespan line in
app/main.py.
"""

import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from datetime import datetime
from pathlib import Path

from app import events, reports, state, workbench
from app.db import connect
from app.stopping import EXIT_STOPPED

TITLE_CHARS = 120
ASKED_CHARS = 200
NEXT_CHARS = 200


def start(db_path: Path) -> Callable[[], None]:
    """Listen from now on; returns the call that stops listening."""
    def listener(event: str, data: dict) -> None:
        on_event(db_path, event, data)
    events.subscribe(listener)
    return lambda: events.unsubscribe(listener)


def on_event(db_path: Path, event: str, data: Mapping, now: datetime | None = None) -> None:
    if event == "run_finished":
        run = data.get("run") or {}
        project_id, uid, text = run.get("project_id"), run.get("project_uid"), run_text(run, now)
        folder = data.get("folder") or _path(run.get("project_path"))
    elif event == "plan_settled":
        project_id, uid, text = data.get("project_id"), data.get("project_uid"), plan_text(data, now)
        folder = None
    else:
        return
    if project_id is None:
        return
    with closing(connect(db_path)) as conn:
        if uid is not None and conn.execute("SELECT 1 FROM projects WHERE id = ? AND uid = ?",
                                            (project_id, uid)).fetchone() is None:
            return      # deleted meanwhile, maybe with its id reused: not this project
        if folder is None:
            folder = _project_folder(conn, project_id)
        upcoming = next_line(folder)
        if upcoming:
            text += f"\nNext (STATE.md): {upcoming}"
        try:
            workbench.save_note(conn, project_id, "breadcrumb", text, uid=uid)
        except LookupError:      # the project was deleted meanwhile
            pass


def run_text(run: Mapping, now: datetime | None = None) -> str:
    """"9 Dec, run 333: Follow-up: Revision (codex, done).\nAsked: ..." """
    questions = reports.parse_questions(run.get("stdout")) if run.get("task_status") == "questions" else None
    status = "has questions" if questions else "done" if run.get("exit_code") == 0 else "stopped" if run.get("exit_code") == EXIT_STOPPED else "failed"
    line = f"{_day(now)}, run {run.get('id')}: {_cut(run.get('title') or '', TITLE_CHARS)} " \
           f"({run.get('agent')}, {status})."
    asked = " ".join((run.get("description") or "").split())
    if asked and asked != " ".join((run.get("title") or "").split()):
        line += f"\nAsked: {_cut(asked, ASKED_CHARS)}"
    if questions:       # R6: answered on the run's page or from the phone
        line += "".join(f"\n{n}. {_cut(' '.join(q.split()), ASKED_CHARS)}" for n, q in enumerate(questions, 1))
    else:
        line += summary_lines(reports.run_summary(run))
    return line


def plan_text(data: Mapping, now: datetime | None = None) -> str:
    """"9 Dec, plan 308 done: Add a Coming Soon page." """
    status = "done" if data.get("status") == "done" else "needs you"
    line = f"{_day(now)}, plan {data.get('plan_id')} {status}"
    summary = data.get("summary") or ""
    text = f"{line}: {summary}" if summary else f"{line}."
    return text + summary_lines(data.get("report"))


def summary_lines(summary: Mapping | None) -> str:
    """R6: "\nDone: ...\nNeeds you: ...\nNext: ..." in Summary style, else ""."""
    if not summary or reports.load().style != "summary":
        return ""
    return "".join(f"\n{name}: {_cut(' '.join(text.split()), ASKED_CHARS)}"
                   for name, text in summary.items() if text)


def next_line(folder: Path | None) -> str:
    """The first line under STATE.md's `## Next` that isn't empty, or ""."""
    if folder is None:
        return ""
    try:
        text = (Path(folder) / state.FILE).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    inside = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            if inside:
                return ""
            inside = line == "## Next"
        elif inside and line and not line.startswith("<!--"):
            return _cut(line.lstrip("-* ").strip(), NEXT_CHARS)
    return ""


def _project_folder(conn: sqlite3.Connection, project_id: int) -> Path | None:
    row = conn.execute("SELECT path FROM projects WHERE id = ?", (project_id,)).fetchone()
    return _path(row[0]) if row else None


def _path(value) -> Path | None:
    return Path(value) if value else None


def _day(now: datetime | None) -> str:
    now = now or datetime.now()
    return f"{now.day} {now:%b}"


def _cut(text: str, chars: int) -> str:
    return text if len(text) <= chars else text[:chars - 1].rstrip() + "…"
