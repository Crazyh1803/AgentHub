"""SQLite schema + connection. Queries are added by the steps that need them."""

import sqlite3
import zlib
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from app.log import log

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
    conn.create_function("pack", 1, pack, deterministic=True)
    conn.create_function("unpack", 1, unpack, deterministic=True)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create any missing tables and bring an older database up to date
    (MIGRATIONS). Safe to run on every startup; backup.before_start() has
    made its backup before. Raises NewerDatabase, changing nothing."""
    if schema_version(conn) > len(MIGRATIONS):
        raise NewerDatabase(NEWER)
    conn.executescript(SCHEMA + ID_FLOOR + _FLOOR_TRIGGER)
    raise_floor(conn, conn.execute("SELECT coalesce(max(id), 0) FROM runs").fetchone()[0])
    _add_missing_columns(conn)
    conn.execute("CREATE INDEX IF NOT EXISTS runs_answers ON runs(answers)")    # R3's lookup
    conn.execute("CREATE INDEX IF NOT EXISTS tasks_follows ON tasks(follows_run_id)")   # RV22: Home's results
    _give_projects_uids(conn)
    # Workbench home (W1): the old 'active' status means "not sorted yet".
    conn.execute("UPDATE projects SET status = 'parked' WHERE status = 'active'")
    conn.commit()
    _migrate(conn)
    _give_room_back(conn)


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


# --- numbered migrations (RV13) ---------------------------------------------------
#
# The database's `user_version` says how many of MIGRATIONS it has had. Each
# runs once, whole or not at all. Never change or reorder one that was
# released: add the next. Everything above stays as databases older than RV13
# need it.

NEWER = ("This database was made by a newer Agent Hub, so this one did not open it. Nothing was changed. "
         "Update the hub, or restore a backup made before the update (README, Backups).")


class NewerDatabase(Exception):
    """The database has had migrations this code doesn't know."""


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def needs_migration(db_path: Path) -> bool:
    with closing(sqlite3.connect(db_path)) as conn:
        return schema_version(conn) < len(MIGRATIONS)


def pack(text: str | None) -> bytes | None:
    """A long text as it is kept in run_texts; unpack() gives it back."""
    return None if text is None else zlib.compress(text.encode("utf-8", "replace"))


def unpack(data: bytes | None) -> str | None:
    return None if data is None else zlib.decompress(data).decode("utf-8")


RUN_TEXTS = ("stdout", "stderr", "diff")


def save_texts(conn: sqlite3.Connection, run_id: int, **texts: str | None) -> None:
    """Keep some of a run's RUN_TEXTS; the others stay as they are."""
    assert texts.keys() <= set(RUN_TEXTS)
    conn.execute("INSERT OR IGNORE INTO run_texts (run_id) VALUES (?)", (run_id,))
    conn.execute(f"UPDATE run_texts SET {', '.join(f'{name} = ?' for name in texts)} WHERE run_id = ?",
                 (*map(pack, texts.values()), run_id))


def _move_texts_out_of_runs(conn: sqlite3.Connection) -> None:
    """1: output, log and diff were nearly the whole database, in the table
    every page reads. They get their own, compressed."""
    conn.execute("CREATE TABLE run_texts (run_id INTEGER PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE, "
                 "stdout BLOB, stderr BLOB, diff BLOB)")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
    had = [name for name in RUN_TEXTS if name in columns]       # a very old table lacks some
    for (run_id,) in conn.execute("SELECT id FROM runs").fetchall() if had else ():
        row = conn.execute(f"SELECT {', '.join(had)} FROM runs WHERE id = ?", (run_id,)).fetchone()
        save_texts(conn, run_id, **dict(zip(had, row)))
        kept = conn.execute(f"SELECT {', '.join(had)} FROM run_texts WHERE run_id = ?", (run_id,)).fetchone()
        if any(unpack(data) != text for data, text in zip(kept, row)):
            raise sqlite3.DataError(f"run {run_id}'s texts could not be moved")
    for name in had:
        conn.execute(f"ALTER TABLE runs DROP COLUMN {name}")


def _index_the_history(conn: sqlite3.Connection) -> None:
    """2: one project's runs without reading everyone's."""
    conn.execute("CREATE INDEX tasks_project ON tasks(project_id)")
    conn.execute("CREATE INDEX runs_task ON runs(task_id)")


MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [_move_texts_out_of_runs, _index_the_history]


def _migrate(conn: sqlite3.Connection) -> None:
    for number in range(schema_version(conn) + 1, len(MIGRATIONS) + 1):
        conn.execute("BEGIN IMMEDIATE")
        try:
            MIGRATIONS[number - 1](conn)
            conn.execute(f"PRAGMA user_version = {number}")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def _give_room_back(conn: sqlite3.Connection) -> None:
    """Shrink the file when most of it is empty, as after migration 1.
    It needs free disk space for a moment; without it, the next start tries again."""
    pages, free = (conn.execute(f"PRAGMA {name}").fetchone()[0] for name in ("page_count", "freelist_count"))
    if free <= pages // 2:
        return
    try:
        conn.execute("VACUUM")
    except sqlite3.OperationalError as exc:
        log.warning(f"the database file could not be made smaller: {exc}")
