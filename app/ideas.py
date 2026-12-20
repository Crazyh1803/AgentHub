"""The Ideas project (Dan, 2026-12-02): idea threads and Make this a project.

An idea is an ordinary task thread in the standing Ideas project: the first
run is the idea, each follow-up continues it. Nothing here is a new concept;
this module only reads those runs and turns one thread into a new project.
Deleting it removes the Ideas page's list and the promote button, nothing else.
"""

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.db import NEXT_RUN_ID
from app.projects import NAME_PATTERN, addable_types

PROMOTED_FILE = Path("notes") / "promoted.json"     # idea root run id -> project name
FALLBACK_TYPE = "utility"
NOTE_AGENT = "note"      # W2: a captured idea's run; no agent or tool was asked
TITLE_LIMIT = 80
CAPTURE_LIMIT = 4000


def capture(conn: sqlite3.Connection, project_id: int, text: str) -> int:
    """Save a quick idea (the home page's Squirrel bar, W2) as a new thread
    with no agent call: a done `docs` task and a finished run whose agent is
    `note`. Reply and Make this a project work on it as on any idea.
    Returns the run id. The title is the first line, cut at a word."""
    text = text.strip()[:CAPTURE_LIMIT]
    if not text:
        raise ValueError("Type the idea first.")
    first = " ".join(text.splitlines()[0].split())
    title = first if len(first) <= TITLE_LIMIT else first[:TITLE_LIMIT - 1].rsplit(" ", 1)[0] + "…"
    description = text if text != first else ""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with conn:
        task = conn.execute(
            "INSERT INTO tasks (project_id, title, description, type, agent, status, created_at) "
            "VALUES (?, ?, ?, 'docs', ?, 'done', ?)",
            (project_id, title, description, NOTE_AGENT, now)).lastrowid
        run = conn.execute(
            "INSERT INTO runs (id, task_id, agent, started_at, finished_at, duration_s, exit_code, stdout) "
            f"VALUES ({NEXT_RUN_ID}, ?, ?, ?, ?, 0, 0, '')",
            (task, NOTE_AGENT, now, now)).lastrowid
    return run


def open_ideas(threads_: list[dict], promoted_: dict) -> list[dict]:
    """The threads that have not become projects, newest first."""
    return [t for t in threads_ if t["root"] not in promoted_]


def threads(runs) -> list[dict]:
    """The project's runs grouped into idea threads, newest idea first.

    `runs` are run rows (runs.whole_runs). Each thread is {"root": run id of
    the idea, "title", "runs": oldest first, "last": the newest run}."""
    by_id = {run["id"]: run for run in runs}
    groups: dict[int, list] = {}
    for run in sorted(runs, key=lambda r: r["id"]):
        groups.setdefault(_root(run, by_id), []).append(run)
    found = [{"root": root, "title": items[0]["title"], "runs": items, "last": items[-1]}
             for root, items in groups.items()]
    return sorted(found, key=lambda t: t["last"]["id"], reverse=True)


def _root(run, by_id: dict) -> int:
    """The first run of the thread this run belongs to."""
    seen = set()
    while run["follows_run_id"] in by_id and run["id"] not in seen:
        seen.add(run["id"])
        run = by_id[run["follows_run_id"]]
    return run["id"]


def find(runs, root: int) -> dict | None:
    return next((t for t in threads(runs) if t["root"] == root), None)


def transcript(thread: dict) -> str:
    """The whole thread as Markdown, for the new project's notes/idea.md."""
    lines = [f"# {thread['title']}", "",
             "From the Ideas project. The messages, oldest first.", ""]
    for run in thread["runs"]:
        lines += [f"## You (run #{run['id']})", "", (run["description"] or run["title"]).strip(), ""]
        if run["stdout"]:
            lines += [f"## {run['agent']}", "", run["stdout"].strip(), ""]
    return "\n".join(lines).rstrip() + "\n"


def defaults(thread: dict, types: dict[str, dict], projects_root: Path) -> dict:
    """The Make this a project form, prefilled: name, type, goal."""
    first = thread["runs"][0]
    return {
        "name": suggest_name(thread["title"], projects_root),
        "type": guess_type(f"{thread['title']} {first['description'] or ''}", types),
        "goal": (first["description"] or thread["title"]).strip(),
    }


def suggest_name(title: str, projects_root: Path) -> str:
    """The idea's title as a valid project name that no folder uses yet."""
    words = re.sub(r"[^A-Za-z0-9 _-]+", " ", title).split()
    base = " ".join(words)[:56].strip(" _-") or "New project"
    if not base[0].isalnum():
        base = "Project " + base
    name, number = base, 2
    while (projects_root / name).exists():
        name, number = f"{base} {number}", number + 1
    return name if NAME_PATTERN.fullmatch(name) else "New project"


def guess_type(text: str, types: dict[str, dict]) -> str:
    """The addable type whose name or label words appear most in the idea.
    No match: utility (or the first addable type). Dan can change it."""
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    best, best_score = None, 0
    for project_type in addable_types(types):
        keys = set(re.findall(r"[a-z0-9]+", f"{project_type['name']} {project_type.get('label', '')}".lower()))
        keys -= {"app", "media", "and"}
        score = len(keys & words)
        if score > best_score:
            best, best_score = project_type["name"], score
    if best:
        return best
    names = [t["name"] for t in addable_types(types)]
    return FALLBACK_TYPE if FALLBACK_TYPE in names else (names[0] if names else "")


def promoted(folder: Path) -> dict[int, str]:
    """Which ideas became projects: root run id -> project name."""
    try:
        data = json.loads((folder / PROMOTED_FILE).read_text(encoding="utf-8"))
        return {int(key): str(value) for key, value in data.items()}
    except (OSError, ValueError, AttributeError):
        return {}


def mark_promoted(folder: Path, root: int, project_name: str) -> None:
    data = promoted(folder) | {root: project_name}
    path = folder / PROMOTED_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({str(k): v for k, v in sorted(data.items())}, indent=2) + "\n",
                    encoding="utf-8")


def plan_text(goal: str) -> str:
    """What the new project's Make a plan box starts with."""
    return f"{goal.strip()}\n\nThe discussion that led here is in notes/idea.md."
