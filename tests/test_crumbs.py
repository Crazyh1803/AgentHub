from contextlib import closing
from datetime import datetime

import pytest

from app import crumbs, events
from app.db import connect, init_db

NOW = datetime(2026, 12, 9, 10, 0)
STATE = """# State

## Where things stand
- Stuff.

## Next
- Test-print the slot fit.
- Something later.

## Recent runs
- #1 x: codex, done
"""


@pytest.fixture
def hub(tmp_path):
    db = tmp_path / "hub.db"
    folder = tmp_path / "Proj"
    folder.mkdir()
    with closing(connect(db)) as conn:
        init_db(conn)
        conn.execute("INSERT INTO projects (name, type, path, created_at, breadcrumb) "
                     "VALUES ('Proj', 'game', ?, '2026-12-01T00:00:00+00:00', 'Dan wrote this')",
                     (str(folder),))
        conn.commit()
    return db, folder


def crumb(db):
    with closing(connect(db)) as conn:
        return conn.execute("SELECT breadcrumb FROM projects WHERE id = 1").fetchone()[0]


def run(**extra):
    return {"id": 333, "project_id": 1, "title": "Follow-up: Revision", "agent": "codex",
            "exit_code": 0, "description": "Make the mounts snap fit.", **extra}


def test_a_finished_run_replaces_the_breadcrumb_with_state_next(hub):
    db, folder = hub
    (folder / "STATE.md").write_text(STATE, encoding="utf-8")
    crumbs.on_event(db, "run_finished", {"run": run(), "folder": folder}, now=NOW)
    assert crumb(db) == ("9 Dec, run 333: Follow-up: Revision (codex, done).\n"
                         "Asked: Make the mounts snap fit.\n"
                         "Next (STATE.md): Test-print the slot fit.")


def test_a_failed_run_says_so_and_an_ask_equal_to_the_title_is_left_out(hub):
    db, _ = hub
    crumbs.on_event(db, "run_finished",
                    {"run": run(exit_code=1, title="Build APK", description="Build  APK"), "folder": None},
                    now=NOW)
    assert crumb(db) == "9 Dec, run 333: Build APK (codex, failed)."


def test_a_settled_plan_writes_its_summary_and_finds_the_folder_itself(hub):
    db, folder = hub
    (folder / "STATE.md").write_text(STATE, encoding="utf-8")
    crumbs.on_event(db, "plan_settled", {"project_id": 1, "plan_id": 308, "status": "done",
                                         "summary": "Coming Soon page"}, now=NOW)
    assert crumb(db) == "9 Dec, plan 308 done: Coming Soon page\nNext (STATE.md): Test-print the slot fit."
    crumbs.on_event(db, "plan_settled", {"project_id": 1, "plan_id": 309, "status": "attention",
                                         "summary": ""}, now=NOW)
    assert crumb(db).startswith("9 Dec, plan 309 needs you.")


def test_next_line_is_empty_without_a_next_section(tmp_path):
    assert crumbs.next_line(None) == ""
    assert crumbs.next_line(tmp_path) == ""                    # no STATE.md
    (tmp_path / "STATE.md").write_text("## Next\n\n## Watch out for\n- x\n", encoding="utf-8")
    assert crumbs.next_line(tmp_path) == ""


def test_other_events_and_deleted_projects_change_nothing(hub):
    db, _ = hub
    crumbs.on_event(db, "something_else", {"project_id": 1})
    crumbs.on_event(db, "run_finished", {"run": run(project_id=99), "folder": None})
    assert crumb(db) == "Dan wrote this"


def test_start_listens_until_stopped(hub):
    db, _ = hub
    stop = crumbs.start(db)
    events.emit("run_finished", run=run(), folder=None)
    assert crumb(db).endswith("(codex, done).\nAsked: Make the mounts snap fit.")
    stop()
    events.emit("run_finished", run=run(id=400), folder=None)
    assert "run 333" in crumb(db)


def test_long_text_is_cut_to_the_note_limit(hub):
    db, _ = hub
    crumbs.on_event(db, "run_finished", {"run": run(title="t" * 500, description="d" * 5000),
                                         "folder": None}, now=NOW)
    text = crumb(db)
    assert len(text) < 400 and text.count("…") == 2


def test_a_project_whose_id_was_reused_keeps_its_note(hub):
    db, _ = hub
    crumbs.on_event(db, "run_finished", {"run": run(project_uid="0" * 32), "folder": None})
    crumbs.on_event(db, "plan_settled", {"project_id": 1, "project_uid": "0" * 32, "plan_id": 1,
                                         "status": "done", "summary": "x"})
    assert crumb(db) == "Dan wrote this"


def test_a_state_file_that_is_not_utf8_still_gives_a_breadcrumb(hub):
    db, folder = hub
    (folder / "STATE.md").write_bytes(b"## Next\n- caf\xe9 run\n")
    crumbs.on_event(db, "run_finished", {"run": run(), "folder": folder}, now=NOW)
    assert crumb(db).endswith("Next (STATE.md): caf� run")
