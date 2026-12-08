"""The workbench board on the home page (W1, Dan 2026-12-08).

Every project sits in one bucket, kept in `projects.status`: a few on the
Workbench (capped by `config/workbench.yaml`), the rest Parked, On ice or
Live. Each project also has Dan's own notes: the next small action and a
breadcrumb of where things were left. Standing projects (Ideas, Sketchbook)
are not on the board.

Deleting this module means removing its calls in main.py and the board in
index.html; the columns it uses stay harmless.
"""

import sqlite3
from pathlib import Path

import yaml

from app.projects import is_standing
from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "workbench.yaml"

# (key stored in projects.status, label). The board shows them in this order.
# Parked is the Parking lot: it also lists open ideas (W2, main.py).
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

DEFAULT_CAP = 3
NOTE_LIMITS = {"next_action": 200, "breadcrumb": 2000}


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


def bucket_of(status: str | None) -> str:
    return status if status in KEYS else UNSORTED


def board(conn: sqlite3.Connection, types: dict[str, dict]) -> list[dict]:
    """The board's columns, in BUCKETS order: {"key", "label", "items"}.
    Items are the non-standing projects, most recently active first."""
    rows = conn.execute(
        """
        SELECT p.id, p.name, p.type, p.status, p.next_action, p.breadcrumb,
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
        columns[bucket_of(row["status"])]["items"].append(dict(row))
    return list(columns.values())


def on_workbench(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, name FROM projects WHERE status = ? ORDER BY name", (WORKBENCH,)
    ).fetchall()


def move(conn: sqlite3.Connection, project_id: int, bucket: str, cap: int,
         swap_with: int | None = None) -> None:
    """Put a project in `bucket`. Moving onto a full Workbench raises
    WorkbenchFull unless `swap_with` names a Workbench project, which then
    takes the moving project's old place."""
    if bucket not in KEYS:
        raise ValueError(f"Not a bucket: {bucket}")
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")      # no other move reads the same free slot
    try:
        row = conn.execute("SELECT status FROM projects WHERE id = ?", (project_id,)).fetchone()
        if row is None:
            raise LookupError("Project not found")
        old = bucket_of(row["status"])
        if old != bucket:
            if bucket == WORKBENCH:
                current = {r["id"] for r in on_workbench(conn)}
                if swap_with is not None:
                    if swap_with not in current:
                        raise ValueError("That project is not on the Workbench.")
                    conn.execute("UPDATE projects SET status = ? WHERE id = ?", (old, swap_with))
                elif len(current) >= cap:
                    raise WorkbenchFull(f"The Workbench holds {cap}. Pick one to swap out.")
            conn.execute("UPDATE projects SET status = ? WHERE id = ?", (bucket, project_id))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def save_note(conn: sqlite3.Connection, project_id: int, field: str, text: str) -> str:
    """Save Dan's next action or breadcrumb. Returns the text as saved
    (trimmed, cut to the field's limit; the next action is one line)."""
    if field not in NOTE_LIMITS:
        raise ValueError(f"Not a note field: {field}")
    text = text.strip()
    if field == "next_action":
        text = " ".join(text.split())
    text = text[:NOTE_LIMITS[field]]
    cursor = conn.execute(f"UPDATE projects SET {field} = ? WHERE id = ?", (text, project_id))
    if cursor.rowcount == 0:
        raise LookupError("Project not found")
    conn.commit()
    return text
