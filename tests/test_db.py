import sqlite3

import pytest

from app.db import TASK_TYPES, connect, init_db

NOW = "2026-11-16T12:00:00+00:00"


@pytest.fixture
def conn(tmp_path):
    conn = connect(tmp_path / "hub.db")
    init_db(conn)
    yield conn
    conn.close()


def add_project(conn, name="MyGame"):
    cur = conn.execute(
        "INSERT INTO projects (name, type, path, created_at) VALUES (?, ?, ?, ?)",
        (name, "game", f"/projects/{name}", NOW),
    )
    return cur.lastrowid


def add_task(conn, project_id, type="code"):
    cur = conn.execute(
        "INSERT INTO tasks (project_id, title, type, created_at) VALUES (?, ?, ?, ?)",
        (project_id, "Add a menu", type, NOW),
    )
    return cur.lastrowid


def test_init_creates_the_tables(conn):
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    assert {row["name"] for row in rows} == {"projects", "tasks", "runs", "assets", "id_floor", "run_texts"}


def test_init_is_safe_to_run_twice(conn):
    add_project(conn)
    init_db(conn)
    assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1


def test_defaults(conn):
    task_id = add_task(conn, add_project(conn))
    project = conn.execute("SELECT * FROM projects").fetchone()
    task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    assert project["status"] == "parked"
    assert (task["agent"], task["status"]) == ("auto", "pending")


def test_project_names_are_unique(conn):
    add_project(conn)
    with pytest.raises(sqlite3.IntegrityError):
        add_project(conn)


def test_every_v01_task_type_is_accepted(conn):
    project_id = add_project(conn)
    for task_type in TASK_TYPES:
        add_task(conn, project_id, task_type)


def test_unknown_task_type_is_rejected(conn):
    project_id = add_project(conn)
    with pytest.raises(sqlite3.IntegrityError):
        add_task(conn, project_id, "images")


def test_task_needs_an_existing_project(conn):
    with pytest.raises(sqlite3.IntegrityError):
        add_task(conn, project_id=999)


def test_run_can_start_unfinished_and_be_completed(conn):
    task_id = add_task(conn, add_project(conn))
    run_id = conn.execute(
        "INSERT INTO runs (task_id, agent, started_at) VALUES (?, ?, ?)",
        (task_id, "claude_code", NOW),
    ).lastrowid
    conn.execute("UPDATE runs SET exit_code = 0, duration_s = 1.5 WHERE id = ?", (run_id,))
    run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    assert (run["exit_code"], run["duration_s"], run["finished_at"]) == (0, 1.5, None)


def test_asset_path_is_unique_per_project(conn):
    first, second = add_project(conn, "A"), add_project(conn, "B")
    insert = "INSERT INTO assets (project_id, path, type, size) VALUES (?, ?, ?, ?)"
    conn.execute(insert, (first, "assets/logo.png", "image", 1024))
    conn.execute(insert, (second, "assets/logo.png", "image", 1024))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (first, "assets/logo.png", "image", 2048))


def test_deleting_a_project_removes_its_rows(conn):
    project_id = add_project(conn)
    add_task(conn, project_id)
    conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0


def test_an_older_database_gets_the_model_column(tmp_path):
    import sqlite3

    from app.db import connect, init_db

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, task_id INTEGER, agent TEXT, started_at TEXT)")
    old.commit()
    old.close()
    conn = connect(path)
    init_db(conn)
    init_db(conn)       # safe to run twice
    columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
    conn.close()
    assert "model" in columns


def test_an_older_database_gets_the_follows_column(tmp_path):
    import sqlite3

    from app.db import connect, init_db

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, project_id INTEGER, title TEXT, "
                "description TEXT, type TEXT, agent TEXT, status TEXT, created_at TEXT)")
    old.execute("INSERT INTO tasks (title) VALUES ('kept')")
    old.commit()
    old.close()
    conn = connect(path)
    init_db(conn)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
    row = conn.execute("SELECT title, follows_run_id FROM tasks").fetchone()
    conn.close()
    assert "follows_run_id" in columns
    assert tuple(row) == ("kept", None)


def test_an_older_database_gets_the_pinned_column(tmp_path):
    import sqlite3

    from app.db import connect, init_db

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, type TEXT, "
                "status TEXT, path TEXT, created_at TEXT)")
    old.execute("INSERT INTO projects (name) VALUES ('kept')")
    old.commit()
    old.close()
    conn = connect(path)
    init_db(conn)
    row = conn.execute("SELECT name, pinned FROM projects").fetchone()
    conn.close()
    assert tuple(row) == ("kept", 0)


def test_every_project_has_its_own_uid(tmp_path):
    """GH1: a permanent identity, since SQLite may reuse a removed id."""
    from contextlib import closing
    from app.db import connect, init_db
    db = tmp_path / "hub.db"
    with closing(connect(db)) as conn:
        init_db(conn)
        for name in ("a", "b"):
            conn.execute("INSERT INTO projects (name, type, path, created_at) VALUES (?, 'game', ?, 'now')",
                         (name, str(tmp_path / name)))
        conn.commit()
        uids = [row[0] for row in conn.execute("SELECT uid FROM projects ORDER BY id")]
        assert all(len(uid) == 32 for uid in uids) and uids[0] != uids[1]
        conn.execute("DELETE FROM projects WHERE name = 'b'")
        conn.execute("INSERT INTO projects (name, type, path, created_at) VALUES ('b', 'game', ?, 'now')",
                     (str(tmp_path / "b"),))
        again = conn.execute("SELECT id, uid FROM projects WHERE name = 'b'").fetchone()
        assert again["id"] == 2 and again["uid"] != uids[1]      # same id, new identity


def test_projects_from_before_the_uid_column_get_one(tmp_path):
    import sqlite3
    from contextlib import closing
    from app.db import connect, init_db
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, type TEXT NOT NULL, "
                "status TEXT NOT NULL DEFAULT 'active', path TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)")
    old.execute("INSERT INTO projects (name, type, path, created_at) VALUES ('kept', 'game', 'x', 'now')")
    old.commit()
    old.close()
    with closing(connect(db)) as conn:
        init_db(conn)
        assert len(conn.execute("SELECT uid FROM projects").fetchone()[0]) == 32
        # Workbench (W1): the old default status is moved to the Parked bucket.
        assert conn.execute("SELECT status FROM projects").fetchone()[0] == "parked"
