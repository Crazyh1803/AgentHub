"""RV13: numbered migrations, and the long texts in their own table."""

import sqlite3
import threading
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app import backup, db, instance, main
from app.runs import add_note, get_run

LONG = "line é\n" * 500_000
TEXTS = {1: ("out", "", LONG), 2: (None, None, None), 3: ("", "log\x00end", "d")}


@pytest.fixture
def old(tmp_path, monkeypatch):
    """A database as the hub made it before RV13: the texts are in runs."""
    path = tmp_path / "data" / "hub.db"
    path.parent.mkdir()
    with monkeypatch.context() as before:
        before.setattr(db, "MIGRATIONS", [])
        with closing(db.connect(path)) as conn:
            db.init_db(conn)
            conn.execute("INSERT INTO projects (name, type, path, created_at) VALUES ('A', 'game', 'a', 'x')")
            conn.execute("INSERT INTO tasks (project_id, title, type, created_at) VALUES (1, 'T', 'code', 'x')")
            for number, texts in TEXTS.items():
                conn.execute("INSERT INTO runs (id, task_id, agent, started_at, finished_at, accepted, "
                             "stdout, stderr, diff) VALUES (?, 1, 'codex', 'x', 'y', 1, ?, ?, ?)", (number, *texts))
            conn.commit()
    return path


def test_the_texts_move_whole_and_the_file_shrinks(old):
    size = old.stat().st_size
    assert db.needs_migration(old)
    with closing(db.connect(old)) as conn:
        db.init_db(conn)
        for number, texts in TEXTS.items():
            run = get_run(conn, number)
            assert (run["stdout"], run["stderr"], run["diff"]) == texts and run["accepted"] == 1
        assert not set(db.RUN_TEXTS) & {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
        assert db.schema_version(conn) == len(db.MIGRATIONS)
        db.init_db(conn)            # again: nothing left to do
        assert get_run(conn, 1)["diff"] == LONG
        conn.execute("DELETE FROM projects")
        assert conn.execute("SELECT count(*) FROM run_texts").fetchone()[0] == 0
    assert not db.needs_migration(old) and old.stat().st_size < size / 5


def test_a_failed_migration_changes_nothing_and_runs_again(old, monkeypatch):
    with monkeypatch.context() as broken:
        broken.setattr(db, "unpack", lambda data: "something else")
        with closing(db.connect(old)) as conn, pytest.raises(sqlite3.DataError):
            db.init_db(conn)
    with closing(sqlite3.connect(old)) as conn:
        assert conn.execute("SELECT diff FROM runs WHERE id = 1").fetchone()[0] == LONG
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'run_texts'").fetchone()
        assert db.schema_version(conn) == 0
    with closing(db.connect(old)) as conn:
        db.init_db(conn)
        assert get_run(conn, 1)["diff"] == LONG


def test_a_migration_gets_its_backup_first_even_under_the_same_code(old, monkeypatch):
    monkeypatch.setattr(instance, "code_version", lambda: "main (abc1234)")
    backup.make(old, "daily")
    backup.before_start(old)
    assert [b.kind for b in backup.backups(old)].count("upgrade") == 1
    with closing(db.connect(old)) as conn:
        db.init_db(conn)
    backup.before_start(old)
    assert [b.kind for b in backup.backups(old)].count("upgrade") == 1
    backup.restore(old, next(b.path for b in backup.backups(old) if b.kind == "upgrade"))
    with closing(db.connect(old)) as conn:          # an older backup migrates again
        db.init_db(conn)
        assert get_run(conn, 1)["diff"] == LONG


def test_a_newer_hubs_database_is_refused_untouched(client, settings):
    with closing(db.connect(settings.db_path)) as conn:
        conn.execute("PRAGMA user_version = 99")
        conn.execute("INSERT INTO projects (name, type, status, path, created_at) VALUES ('A', 'game', 'active', 'a', 'x')")
        conn.commit()
    with pytest.raises(db.NewerDatabase):
        with TestClient(main.app):
            pass
    assert "newer Agent Hub" in main.start_problem
    with closing(sqlite3.connect(settings.db_path)) as conn:
        assert conn.execute("SELECT status FROM projects").fetchone()[0] == "active"     # a start would change it


def test_texts_survive_odd_characters_and_a_note_is_added(old):
    with closing(db.connect(old)) as conn:
        db.init_db(conn)
        db.save_texts(conn, 2, stdout="half \ud83d pair")
        add_note(conn, 2, "first")
        add_note(conn, 2, "second")
        run = get_run(conn, 2)
    assert run["stdout"] == "half ? pair" and run["stderr"] == "first\nsecond" and run["diff"] is None


def test_notes_added_at_once_all_stay(old):
    with closing(db.connect(old)) as conn:
        db.init_db(conn)

    def write(name):
        with closing(db.connect(old)) as conn:
            for n in range(15):
                add_note(conn, 2, f"{name}{n}")
    threads = [threading.Thread(target=write, args=(name,)) for name in "ab"]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with closing(db.connect(old)) as conn:
        assert sorted(get_run(conn, 2)["stderr"].split("\n")) == sorted(f"{name}{n}" for name in "ab" for n in range(15))
