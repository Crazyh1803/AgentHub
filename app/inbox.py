"""RV22: what needs Dan, and what is running, for Home.

Needs you, most urgent first:
  - questions: a finished run that asked and has no answer yet
  - checks: a plan stopped at a step for Dan's OK (CK1)
  - plans: a draft plan waiting for approval, or one that needs attention
  - results: an agent's run that did its work in the last RESULT_DAYS days,
    with no Accept or Reject and no follow-up (RV8)
  - cut off: a run the hub's stop cut off in the last CUT_OFF_DAYS days,
    not yet sent again (RV17)
Plans are read only from the projects worth reading: the Workbench, Live and
the standing ones, so Home stays quick however many projects are parked.
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import plans
from app.runs import CUT_OFF, EXIT_HUB_ERROR, LIST_QUERY, QUESTIONS

FREE_TOOL = "Look for a free tool: "     # the title the hub gives a free-tool search (engine.NOT_PLAIN_TITLES)
RESULT_DAYS = 3
CUT_OFF_DAYS = 7
SHOWN = 8                       # the rest are counted, not listed
PLAN_BUCKETS = ("workbench", "live")
ORDER = ("questions", "check", "plan", "result", "cut_off")


@dataclass
class Item:
    kind: str                   # one of ORDER
    title: str
    detail: str
    project: str
    project_uid: str
    href: str
    when: str                   # ISO time, for the newest first within a kind
    run_id: int | None = None   # a result's run: Accept on Home


def _since(days: int, now: datetime | None) -> str:
    return ((now or datetime.now(timezone.utc)) - timedelta(days=days)).isoformat()


def _runs(conn: sqlite3.Connection, where: str, args: tuple, project_id: int | None = None) -> list[sqlite3.Row]:
    """Every eligible run, newest finished first: Home lists the first SHOWN
    of all kinds and counts the rest, so nothing is cut off before that.
    With project_id, only that project's (RV23's project page)."""
    if project_id is not None:
        where, args = f"tasks.project_id = ? AND ({where})", (project_id, *args)
    return conn.execute(LIST_QUERY + "WHERE " + where + " ORDER BY runs.finished_at DESC, runs.id DESC", args).fetchall()


def questions(conn: sqlite3.Connection, project_id: int | None = None) -> list[Item]:
    rows = _runs(conn, "tasks.status = ? AND runs.finished_at IS NOT NULL AND NOT EXISTS "
                       "(SELECT 1 FROM runs AS a WHERE a.answers = runs.id "
                       "AND NOT (a.exit_code IS ? AND a.duration_s IS NULL))", (QUESTIONS, EXIT_HUB_ERROR), project_id)
    return [Item("questions", f"Answer: {row['title']}", f"{row['agent']} asked before going on",
                 row["project_name"], row["project_uid"], f"/runs/{row['id']}", row["finished_at"])
            for row in rows]


def results(conn: sqlite3.Connection, tools: set[str], now: datetime | None = None,
            project_id: int | None = None) -> list[Item]:
    # The hub's own runs are no result to accept: a plan's steps and summary
    # ("Plan 4, step 2: ...", "Plan 4: summary") and a free-tool search, by
    # the titles the hub gives them; a planner run ("Plan: ...") only when its
    # plan is there, so Dan's own "Plan: ..." task still shows.
    marks = ",".join("?" * len(tools)) or "''"
    rows = _runs(conn, "runs.finished_at >= ? AND runs.exit_code = 0 AND runs.accepted IS NULL "
                       f"AND runs.agent != 'note' AND runs.agent NOT IN ({marks}) "
                       "AND COALESCE(runs.command, '') = '' AND tasks.status != ? "
                       "AND NOT EXISTS (SELECT 1 FROM tasks AS f WHERE f.follows_run_id = runs.id) "
                       "AND tasks.title NOT GLOB 'Plan [0-9]*, step *' AND tasks.title NOT GLOB 'Plan [0-9]*: summary' "
                       "AND substr(tasks.title, 1, ?) != ?",
                 (_since(RESULT_DAYS, now), *sorted(tools), QUESTIONS, len(FREE_TOOL), FREE_TOOL), project_id)
    return [Item("result", f"Accept: {row['title']}", f"{row['agent']} · done", row["project_name"],
                 row["project_uid"], f"/runs/{row['id']}", row["finished_at"], run_id=row["id"])
            for row in rows if not _is_planner(row)]


def _is_planner(row) -> bool:
    if not row["title"].startswith("Plan: "):
        return False
    try:
        return plans.plan_path(Path(row["project_path"]), row["id"]).is_file()
    except OSError:
        return False


def cut_off(conn: sqlite3.Connection, now: datetime | None = None, project_id: int | None = None) -> list[Item]:
    """In one query: only stderr is read (runs.was_cut_off()), and a run sent
    again is left out as runs.retried_as() tells it."""
    rows = _runs(conn, "runs.exit_code = ? AND runs.finished_at >= ? "
                       "AND substr((SELECT unpack(stderr) FROM run_texts WHERE run_texts.run_id = runs.id), 1, ?) = ? "
                       "AND NOT EXISTS (SELECT 1 FROM runs AS r JOIN tasks AS t ON t.id = r.task_id "
                       "WHERE t.project_id = tasks.project_id AND t.title = tasks.title "
                       "AND t.description = tasks.description AND r.id > runs.id AND r.agent != 'note')",
                 (EXIT_HUB_ERROR, _since(CUT_OFF_DAYS, now), len(CUT_OFF), CUT_OFF), project_id)
    return [Item("cut_off", f"Cut off: {row['title']}", CUT_OFF.removeprefix("Hub error: "),
                 row["project_name"], row["project_uid"], f"/runs/{row['id']}", row["finished_at"])
            for row in rows]


def plan_items(projects: list[sqlite3.Row], read: list[tuple[int, dict]] | None = None) -> list[Item]:
    """With `read` (one project's plans, already read), only those are looked at."""
    items = []
    for project in projects:
        for plan_id, plan in read if read is not None else plans.list_plans(Path(project["path"]), project["id"]):
            status = plan.get("status")
            first = (plan.get("description") or "").strip().splitlines()
            name = first[0][:80] if first else f"plan {plan_id}"
            href = f"/projects/{project['uid']}/plans/{plan_id}"
            steps = plan.get("steps", [])
            if status == plans.CHECKING:
                step = next((s for s in steps if s.get("status") == plans.CHECKING), None)
                what = f"step {step.get('number')}: {step.get('title')}" if step else "a step"
                items.append(Item("check", f"Check: {name}", f"Stopped for your OK at {what}",
                                  project["name"], project["uid"], href, plan.get("created_at", "")))
            elif status == plans.DRAFT:
                items.append(Item("plan", f"Approve plan: {name}", f"{len(steps)} steps, nothing runs until you approve",
                                  project["name"], project["uid"], href, plan.get("created_at", "")))
            elif status == plans.ATTENTION:
                items.append(Item("plan", f"Plan needs you: {name}", "A step failed or can't run",
                                  project["name"], project["uid"], href, plan.get("created_at", "")))
    return items


def plan_projects(conn: sqlite3.Connection, standing_types: set[str]) -> list[sqlite3.Row]:
    marks = ",".join("?" * len(standing_types)) or "''"
    return conn.execute(f"SELECT * FROM projects WHERE status IN ({','.join('?' * len(PLAN_BUCKETS))}) "
                        f"OR type IN ({marks}) ORDER BY id", (*PLAN_BUCKETS, *standing_types)).fetchall()


def needs_you(conn: sqlite3.Connection, tools: set[str], standing_types: set[str],
              now: datetime | None = None) -> list[Item]:
    """Everything waiting for Dan: by kind (ORDER), newest first within one."""
    items = (questions(conn) + plan_items(plan_projects(conn, standing_types))
             + results(conn, tools, now) + cut_off(conn, now))
    items.sort(key=lambda item: item.when or "", reverse=True)
    items.sort(key=lambda item: ORDER.index(item.kind))
    return items


def for_project(conn: sqlite3.Connection, project: sqlite3.Row, tools: set[str],
                read: list[tuple[int, dict]], now: datetime | None = None) -> list[Item]:
    """RV23: what needs Dan in one project, for the top of its page. Plans:
    only those the Plans tab's first page read (RV12 reads no more)."""
    pid = project["id"]
    items = (questions(conn, pid) + results(conn, tools, now, pid) + cut_off(conn, now, pid)
             + plan_items([project], read))
    items.sort(key=lambda item: item.when or "", reverse=True)
    items.sort(key=lambda item: ORDER.index(item.kind))
    return items


def running(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The runs going now, oldest first."""
    return conn.execute(LIST_QUERY + "WHERE runs.finished_at IS NULL ORDER BY runs.id").fetchall()
