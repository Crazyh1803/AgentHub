"""SQLite schema + connection. Queries are added by the steps that need them."""

import sqlite3
from pathlib import Path

TASK_TYPES = ("code", "review", "docs", "other")

# Timestamps are ISO 8601 text in UTC.
SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    type        TEXT NOT NULL,              -- a file name in types/, without .yaml
    status      TEXT NOT NULL DEFAULT 'parked',  -- the workbench bucket (app/workbench.py)
    pinned      INTEGER NOT NULL DEFAULT 0,   -- 1: kept at the top of the sidebar
    path        TEXT NOT NULL UNIQUE,       -- the project folder
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    type        TEXT NOT NULL CHECK (type IN ('code', 'review', 'docs', 'other')),
    agent       TEXT NOT NULL DEFAULT 'auto',   -- an adapter name, or 'auto'
    status      TEXT NOT NULL DEFAULT 'pending',
    created_at  TEXT NOT NULL,
    -- A follow-up task continues the thread of this run (NULL: a new thread).
    follows_run_id INTEGER REFERENCES runs(id) ON DELETE SET NULL
);

-- A run row is inserted when the run starts and filled in when it ends,
-- so everything known only afterwards is nullable.
CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY,
    task_id       INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    agent         TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    duration_s    REAL,
    exit_code     INTEGER,
    model         TEXT,                     -- NULL: the CLI's own default
    stdout        TEXT,
    stderr        TEXT,
    brief_path    TEXT,
    diff          TEXT,
    files_changed TEXT,                     -- JSON list of paths
    tokens_in     INTEGER,
    tokens_out    INTEGER,
    tokens_cached INTEGER,                  -- the part of tokens_in that was cached
    command       TEXT,                     -- tool runs: the command line the hub ran
    accepted      INTEGER,                  -- Dan's word on the result: 1 accepted, 0 rejected, NULL not said
    accept_reason TEXT                      -- why, if he said
);

CREATE TABLE IF NOT EXISTS assets (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    path        TEXT NOT NULL,              -- relative to the project folder
    type        TEXT NOT NULL,
    size        INTEGER NOT NULL,           -- bytes
    tags        TEXT NOT NULL DEFAULT '',   -- comma-separated
    UNIQUE (project_id, path)
);
"""

# The highest run number ever used, in one row (RV2). Numbers name files in the
# projects' folders (runs/<id>.md), so one is never used again after its run
# is gone: its project was deleted, or an older backup was restored.
ID_FLOOR = """
CREATE TABLE IF NOT EXISTS id_floor (
    one         INTEGER PRIMARY KEY CHECK (one = 1),
    runs        INTEGER NOT NULL
);
"""
_FLOOR_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS runs_raise_floor AFTER INSERT ON runs BEGIN
    INSERT INTO id_floor (one, runs) VALUES (1, NEW.id)
    ON CONFLICT (one) DO UPDATE SET runs = max(runs, excluded.runs);
END;
"""
# The `id` of a new run, inside an INSERT.
NEXT_RUN_ID = ("(SELECT max(coalesce((SELECT max(id) FROM runs), 0), "
               "coalesce((SELECT runs FROM id_floor), 0)) + 1)")


def raise_floor(conn: sqlite3.Connection, runs: int) -> None:
    conn.execute("INSERT INTO id_floor (one, runs) VALUES (1, ?) "
                 "ON CONFLICT (one) DO UPDATE SET runs = max(runs, excluded.runs)", (runs,))


def connect(db_path: Path) -> sqlite3.Connection:
    """Open the database with foreign keys on and rows readable by column name."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create any missing tables. Safe to run on every startup."""
    conn.executescript(SCHEMA + ID_FLOOR + _FLOOR_TRIGGER)
    raise_floor(conn, conn.execute("SELECT coalesce(max(id), 0) FROM runs").fetchone()[0])
    _add_missing_columns(conn)
    conn.execute("CREATE INDEX IF NOT EXISTS runs_answers ON runs(answers)")    # R3's lookup
    _give_projects_uids(conn)
    # Workbench home (W1): the old 'active' status means "not sorted yet".
    conn.execute("UPDATE projects SET status = 'parked' WHERE status = 'active'")
    conn.commit()


# Columns added after a table was first created: (table, column, type).
# CREATE TABLE IF NOT EXISTS leaves an older database's tables as they were.
ADDED_COLUMNS = [
    ("runs", "model", "TEXT"),
    ("tasks", "follows_run_id", "INTEGER REFERENCES runs(id) ON DELETE SET NULL"),
    ("projects", "pinned", "INTEGER NOT NULL DEFAULT 0"),
    ("runs", "command", "TEXT"),
    # A project's permanent identity (GH1): SQLite may give a removed
    # project's id to a new one, a uid is never reused.
    ("projects", "uid", "TEXT"),
    # Workbench home (W1): Dan's own notes on where a project stands.
    ("projects", "next_action", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "breadcrumb", "TEXT NOT NULL DEFAULT ''"),
    # Workbench (W3): a Live project's check-in interval and last check.
    ("projects", "check_days", "INTEGER"),
    ("projects", "checked_at", "TEXT"),
    # Workbench (W5): 1 = a folder the board only watches (app/watch.py).
    ("projects", "watch_only", "INTEGER NOT NULL DEFAULT 0"),
    # Ask first (R3): 1 = the hub let this run ask before starting; the run
    # whose questions this run answers (set in the same insert as the run).
    ("runs", "may_ask", "INTEGER NOT NULL DEFAULT 0"),
    ("runs", "answers", "INTEGER REFERENCES runs(id) ON DELETE SET NULL"),
    # RV6: the cached part of tokens_in. NULL in any of the three: unknown.
    ("runs", "tokens_cached", "INTEGER"),
    # RV8: Dan's word on the result (1, 0, or NULL: not said), and why.
    ("runs", "accepted", "INTEGER"),
    ("runs", "accept_reason", "TEXT"),
]


def _give_projects_uids(conn: sqlite3.Connection) -> None:
    """Projects made before the uid column get one, and no two may share one."""
    conn.execute("UPDATE projects SET uid = lower(hex(randomblob(16))) WHERE uid IS NULL")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS projects_uid ON projects(uid)")
    # Any insert that leaves it out still gets one.
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS projects_uid_fill AFTER INSERT ON projects "
        "WHEN NEW.uid IS NULL BEGIN "
        "UPDATE projects SET uid = lower(hex(randomblob(16))) WHERE id = NEW.id; END"
    )


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    for table, column, sql_type in ADDED_COLUMNS:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")
