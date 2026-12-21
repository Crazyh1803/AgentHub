"""Search (RV25, Dan 2026-12-21): projects, runs, plans and files by words.

Every word typed must appear (in any order, any case, in any alphabet) in what a kind is
searched by: a project's name and type, a run's task title and description
(a plan is its planner run, whose task is "Plan: ..."), a file's path and
tags. Only the database is read, never a project folder, so a search stays
quick over thousands of runs and files. Deleting this module only removes
search and the Ctrl+K palette.
"""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app import plans

LIMIT = 8           # hits of each kind
MAX_CHARS = 200     # of what is typed; the rest is cut, for matching and showing alike
WORDS = 6           # words looked at; the rest are ignored
MIN_CHARS = 2       # shorter text finds nothing


@dataclass
class Hit:
    kind: str           # project, run, plan, file
    title: str
    detail: str
    href: str


def words(text: str) -> list[str]:
    """casefold, not lower: SQLite's own lower() and LIKE fold only A-Z."""
    return [word for word in text[:MAX_CHARS].casefold().split() if word][:WORDS]


def _like(columns: str, terms: list[str]) -> tuple[str, list[str]]:
    """Each term somewhere in `columns` joined, both casefolded; % and _ typed are literal."""
    escaped = ["%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for term in terms]
    return " AND ".join(f"fold({columns}) LIKE ? ESCAPE '\\'" for _ in terms), escaped


def search(conn: sqlite3.Connection, text: str) -> list[Hit]:
    terms = words(text)
    if len(" ".join(terms)) < MIN_CHARS:
        return []
    conn.create_function("fold", 1, lambda value: value.casefold() if isinstance(value, str) else value,
                         deterministic=True)
    return projects(conn, terms) + runs(conn, terms) + files(conn, terms)


def _is_plan(row) -> bool:
    """A planner run whose plan file is there. A folder the hub can't read
    makes it a plain run, never a failed search."""
    if not row["title"].startswith("Plan: "):
        return False
    try:
        return plans.plan_path(Path(row["project_path"]), row["id"]).is_file()
    except OSError:
        return False


def projects(conn: sqlite3.Connection, terms: list[str]) -> list[Hit]:
    where, args = _like("name || ' ' || type", terms)
    rows = conn.execute(f"SELECT name, type, status, uid FROM projects WHERE {where} "
                        "ORDER BY name COLLATE NOCASE LIMIT ?", (*args, LIMIT)).fetchall()
    return [Hit("project", row["name"], f"{row['type']} · {row['status']}", f"/projects/{row['uid']}")
            for row in rows]


_RUN_ROWS = ("SELECT runs.id, runs.agent, runs.finished_at, runs.started_at, runs.exit_code, tasks.title, "
             "projects.name AS project_name, projects.uid AS project_uid, projects.path AS project_path "
             "FROM runs JOIN tasks ON tasks.id = runs.task_id JOIN projects ON projects.id = tasks.project_id ")


def runs(conn: sqlite3.Connection, terms: list[str]) -> list[Hit]:
    """Plans, then runs, newest first, LIMIT of each: plans are planner runs
    ("Plan: ..."), asked for apart, so many newer runs never hide an older
    plan, and at most LIMIT plan files are looked for."""
    where, args = _like("tasks.title || ' ' || tasks.description", terms)
    planners = conn.execute(_RUN_ROWS + f"WHERE substr(tasks.title, 1, 6) = 'Plan: ' AND {where} "
                            "ORDER BY runs.id DESC LIMIT ?", (*args, LIMIT)).fetchall()
    others = conn.execute(_RUN_ROWS + f"WHERE substr(tasks.title, 1, 6) != 'Plan: ' AND {where} "
                          "ORDER BY runs.id DESC LIMIT ?", (*args, LIMIT)).fetchall()
    found = [_hit(row) for row in planners]
    return [hit for hit in found if hit.kind == "plan"] + [hit for hit in found if hit.kind == "run"] + \
        [_hit(row) for row in others]


def _hit(row) -> Hit:
    day = (row["finished_at"] or row["started_at"] or "")[:10]
    if _is_plan(row):
        return Hit("plan", row["title"].removeprefix("Plan: "), f"{row['project_name']} · plan #{row['id']} · {day}",
                   f"/projects/{row['project_uid']}/plans/{row['id']}")
    state = "running" if row["finished_at"] is None else "done" if row["exit_code"] == 0 else "failed"
    return Hit("run", row["title"], f"{row['project_name']} · run #{row['id']} · {row['agent']} · {state} · {day}",
               f"/runs/{row['id']}")


def files(conn: sqlite3.Connection, terms: list[str]) -> list[Hit]:
    where, args = _like("assets.path || ' ' || assets.tags", terms)
    rows = conn.execute(
        "SELECT assets.path, assets.type, projects.name AS project_name, projects.uid AS project_uid "
        f"FROM assets JOIN projects ON projects.id = assets.project_id WHERE {where} "
        "ORDER BY assets.id DESC LIMIT ?", (*args, LIMIT)).fetchall()
    return [Hit("file", row["path"].rsplit("/", 1)[-1], f"{row['project_name']} · {row['path']}",
                f"/projects/{row['project_uid']}#assets") for row in rows]
