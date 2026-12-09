"""The workbench board on the home page (W1, Dan 2026-12-08).

Every project sits in one bucket, kept in `projects.status`: a few on the
Workbench (capped by `config/workbench.yaml`), the rest Parked, On ice or
Live. Each project also has Dan's own notes: the next small action and a
breadcrumb of where things were left. Standing projects (Ideas, Sketchbook)
are not on the board.

W3: a project can have a check-in interval (`check_days`) and the time it
was last checked (`checked_at`). Live cards show OK, Due soon (85% of the
interval gone) or Overdue, and the most urgent sort first.

Deleting this module means removing its calls in main.py and the board in
index.html; the columns it uses stay harmless.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import yaml

from app.projects import is_standing, sidebar_groups
from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "workbench.yaml"

# (key stored in projects.status, label), in this order on a card's move buttons.
# The board shows Workbench and Live (ON_BOARD); Parked and On ice live in
# the project bar on the left (B1, bar() below), which also holds the ideas.
BUCKETS = (
    ("workbench", "Workbench"),
    ("parked", "Parking lot"),
    ("ice", "On ice"),
    ("live", "Live"),
)
KEYS = tuple(key for key, _ in BUCKETS)
LABELS = dict(BUCKETS)
WORKBENCH = "workbench"
UNSORTED = "parked"        # where a project with any other status shows
ICE = "ice"
ON_BOARD = ("workbench", "live")
ICE_GROUP = {"key": "on-ice", "label": "On ice"}

DEFAULT_CAP = 3
NOTE_LIMITS = {"next_action": 200, "breadcrumb": 2000}
DEFAULT_CADENCES = (30, 60, 90, 180, 365)      # days, the choices on a Live card
DUE_SOON = 0.85                                # of the interval gone: Due soon
LIVE = "live"


class WorkbenchFull(Exception):
    """The Workbench has `cap` projects; one must leave before another comes in."""


def load_cap(path: Path = CONFIG_FILE) -> int:
    """How many projects the Workbench holds. Read at each use, so editing
    the file needs no restart. A missing file or a bad value gives 3."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        cap = int(data.get("cap", DEFAULT_CAP))
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, yaml.YAMLError):
        return DEFAULT_CAP
    return cap if cap >= 1 else DEFAULT_CAP


def load_cadences(path: Path = CONFIG_FILE) -> tuple[int, ...]:
    """The check-in intervals offered, in days (`cadences:` in the file).
    A missing or bad list gives 30, 60, 90, 180 and 365."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        listed = data.get("cadences", DEFAULT_CADENCES)
    except (OSError, AttributeError, yaml.YAMLError):
        return DEFAULT_CADENCES
    good = (isinstance(listed, (list, tuple)) and listed
            and all(type(d) is int and 0 < d <= 3650 for d in listed))   # no bools, floats or text
    return tuple(sorted(set(listed))) if good else DEFAULT_CADENCES


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def due(check_days: int | None, checked_at: str | None, now: datetime) -> dict | None:
    """Where a check-in stands: {"state": ok/soon/overdue, "days_left"} (negative
    when overdue, "never"), or None without an interval. No (readable) last
    check counts as overdue, with "never" set."""
    if not check_days:
        return None
    try:
        last = datetime.fromisoformat(checked_at) if checked_at else None
    except ValueError:
        last = None
    if last is None:
        return {"state": "overdue", "days_left": 0, "never": True}
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    elapsed = int((now - last).total_seconds() // 86400)
    state = ("overdue" if elapsed >= check_days
             else "soon" if elapsed >= DUE_SOON * check_days else "ok")
    return {"state": state, "days_left": check_days - elapsed, "never": False}


def _row(project_id: int, uid: str | None) -> tuple[str, tuple]:
    """WHERE for one project: with `uid`, only if the row still has it (a
    project deleted and its id given to a new one is not found)."""
    return ("id = ? AND uid = ?", (project_id, uid)) if uid is not None else ("id = ?", (project_id,))


def set_cadence(conn: sqlite3.Connection, project_id: int, days: int | None,
                cadences: tuple[int, ...], now: datetime | None = None, uid: str | None = None) -> None:
    """Give a project a check-in interval (one of `cadences`), or none. The
    first interval starts the clock now, so a new one is not overdue at once."""
    if days is not None and days not in cadences:
        raise ValueError("Pick one of the intervals offered.")
    start = None if days is None else _stamp(now or _now())     # clearing starts no clock
    where, args = _row(project_id, uid)
    cursor = conn.execute(
        f"UPDATE projects SET check_days = ?, checked_at = COALESCE(checked_at, ?) WHERE {where}",
        (days, start, *args))
    if cursor.rowcount == 0:
        raise LookupError("Project not found")
    conn.commit()


def mark_checked(conn: sqlite3.Connection, project_id: int, now: datetime | None = None,
                 uid: str | None = None) -> None:
    """Checked today: the interval starts again."""
    where, args = _row(project_id, uid)
    cursor = conn.execute(f"UPDATE projects SET checked_at = ? WHERE {where}",
                          (_stamp(now or _now()), *args))
    if cursor.rowcount == 0:
        raise LookupError("Project not found")
    conn.commit()


def bucket_of(status: str | None) -> str:
    return status if status in KEYS else UNSORTED


def board(conn: sqlite3.Connection, types: dict[str, dict],
          now: datetime | None = None) -> list[dict]:
    """The board's columns, in BUCKETS order: {"key", "label", "items"}.
    Items are the non-standing projects, most recently active first; each
    has `due` (see due()). Live sorts by urgency: fewest days left first,
    projects with no interval last."""
    now = now or _now()
    rows = conn.execute(
        """
        SELECT p.id, p.uid, p.name, p.type, p.status, p.next_action, p.breadcrumb,
               p.check_days, p.checked_at, p.watch_only,
               (SELECT t.status FROM tasks t WHERE t.project_id = p.id
                ORDER BY t.id DESC LIMIT 1) AS state,
               COALESCE((SELECT MAX(t.created_at) FROM tasks t WHERE t.project_id = p.id),
                        p.created_at) AS active_at
        FROM projects p
        ORDER BY active_at DESC, p.id DESC
        """
    ).fetchall()
    columns = {key: {"key": key, "label": label, "items": []} for key, label in BUCKETS}
    for row in rows:
        if is_standing(types.get(row["type"])):
            continue
        item = dict(row)
        item["due"] = due(row["check_days"], row["checked_at"], now)
        columns[bucket_of(row["status"])]["items"].append(item)
    live = columns[LIVE]["items"]
    live.sort(key=lambda i: (i["due"] is None, i["due"]["days_left"] if i["due"] else 0))
    return list(columns.values())


def bar(rows, types: dict[str, dict]) -> dict:
    """The project bar (B1, Dan 2026-12-09): the Parking lot. `rows` come
    from sidebar_projects(). Standing projects (Ideas, Sketchbook) sit on
    top; Parked projects are grouped by type as before; On ice is one last
    group. Workbench and Live projects are on the board, not here."""
    standing, parked, ice = [], [], []
    for row in rows:
        if is_standing(types.get(row["type"])):
            standing.append(row)
        elif bucket_of(row["status"]) == UNSORTED:
            parked.append(row)
        elif row["status"] == ICE:
            ice.append(row)
    groups = sidebar_groups(parked, types)
    if ice:
        groups.append(ICE_GROUP | {"items": ice})
    return {"standing": standing, "groups": groups}


def on_workbench(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, uid, name FROM projects WHERE status = ? ORDER BY name", (WORKBENCH,)
    ).fetchall()


def move(conn: sqlite3.Connection, project_id: int, bucket: str, cap: int,
         swap_with: int | None = None, uid: str | None = None, swap_uid: str | None = None) -> None:
    """Put a project in `bucket`. Moving onto a full Workbench raises
    WorkbenchFull unless `swap_with` names a Workbench project, which then
    takes the moving project's old place. With `uid` / `swap_uid`, each row
    must still have it, checked inside the transaction."""
    if bucket not in KEYS:
        raise ValueError(f"Not a bucket: {bucket}")
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")      # no other move reads the same free slot
    try:
        where, args = _row(project_id, uid)
        row = conn.execute(f"SELECT status FROM projects WHERE {where}", args).fetchone()
        if row is None:
            raise LookupError("Project not found")
        old = bucket_of(row["status"])
        if old != bucket:
            if bucket == WORKBENCH:
                current = {r["id"] for r in on_workbench(conn)}
                if swap_with is not None:
                    if swap_with not in current:
                        raise ValueError("That project is not on the Workbench.")
                    where, args = _row(swap_with, swap_uid)
                    if conn.execute(f"SELECT 1 FROM projects WHERE {where}", args).fetchone() is None:
                        raise LookupError("Project not found")
                    conn.execute("UPDATE projects SET status = ? WHERE id = ?", (old, swap_with))
                elif len(current) >= cap:
                    raise WorkbenchFull(f"The Workbench holds {cap}. Pick one to swap out.")
            conn.execute("UPDATE projects SET status = ? WHERE id = ?", (bucket, project_id))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def save_note(conn: sqlite3.Connection, project_id: int, field: str, text: str,
              uid: str | None = None) -> str:
    """Save Dan's next action or breadcrumb. Returns the text as saved
    (trimmed, cut to the field's limit; the next action is one line)."""
    if field not in NOTE_LIMITS:
        raise ValueError(f"Not a note field: {field}")
    text = text.strip()
    if field == "next_action":
        text = " ".join(text.split())
    text = text[:NOTE_LIMITS[field]]
    where, args = _row(project_id, uid)
    cursor = conn.execute(f"UPDATE projects SET {field} = ? WHERE {where}", (text, *args))
    if cursor.rowcount == 0:
        raise LookupError("Project not found")
    conn.commit()
    return text
