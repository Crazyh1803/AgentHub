"""RV8: Accept / Reject on a run's result."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from app import db, ideas, main, runs
from app.routes import runs as runs_routes


@pytest.fixture
def hub(client, settings):
    """A project with one finished run."""
    client.post("/projects", data={"name": "MyGame", "type": "game"})

    def change(sql, *values):
        with closing(db.connect(settings.db_path)) as conn:
            conn.execute(sql, values)
            conn.commit()

    def said():
        with closing(db.connect(settings.db_path)) as conn:
            return tuple(conn.execute("SELECT accepted, accept_reason FROM runs WHERE id = 1").fetchone())

    with closing(db.connect(settings.db_path)) as conn:
        uid = conn.execute("SELECT uid FROM projects").fetchone()["uid"]
    change("INSERT INTO tasks (id, project_id, title, type, status, created_at) VALUES (1, 1, 'Work', 'code', 'done', 'x')")
    change("INSERT INTO runs (id, task_id, agent, started_at, finished_at, duration_s, exit_code) "
           "VALUES (1, 1, 'codex', '2026-12-20T10:00:00+00:00', '2026-12-20T10:01:00+00:00', 60, 0)")

    def press(verdict, reason="", project=uid, seen=None):
        """As the page does it: `seen` is what it showed, by default what is so now."""
        if seen is None:
            now = said()[0]
            seen = "" if now is None else str(now)
        return client.post("/runs/1/judge", data={"verdict": verdict, "reason": reason, "seen": seen,
                                                  "project": project}).text

    return SimpleNamespace(client=client, change=change, said=said, press=press, uid=uid)


def test_accept_reject_and_change(hub):
    page = hub.client.get("/runs/1").text
    assert ">Accept<" in page and ">Reject<" in page and hub.said() == (None, None)

    html = hub.press("reject", "  wrong <b>colour</b>\n again ")
    assert hub.said() == (0, "wrong <b>colour</b> again")
    assert "You rejected this result: wrong &lt;b&gt;colour" in html and ">Accept<" not in html
    assert "You rejected this result" in hub.client.get("/runs/1").text

    assert ">Accept<" in hub.press("clear", "ignored") and hub.said() == (None, None)
    assert "You accepted this result<" in hub.press("accept") and hub.said() == (1, None)


def test_the_run_lists_say_it(hub):
    assert "· accepted" not in hub.client.get("/runs/recent").text
    hub.press("accept", "just right")
    for page in ("/runs/recent", f"/projects/{hub.uid}/runs"):
        html = hub.client.get(page).text
        assert "· accepted" in html and 'title="just right"' in html


@pytest.mark.parametrize("sql", [
    "UPDATE runs SET finished_at = NULL, exit_code = NULL",
    "UPDATE runs SET exit_code = 1",
    "UPDATE runs SET exit_code = 130",
    "UPDATE tasks SET status = 'questions'",
    f"UPDATE runs SET agent = '{ideas.NOTE_AGENT}'"])
def test_a_run_without_a_result_is_not_judged(hub, sql):
    hub.change(sql)
    assert ">Accept<" not in hub.client.get("/runs/1").text
    assert ">Accept<" not in hub.press("accept") and hub.said() == (None, None)


def test_another_projects_page_or_an_unknown_word_changes_nothing(hub):
    hub.press("accept", project="someone-else")
    hub.press("perhaps")
    assert hub.said() == (None, None)
    assert hub.client.post("/runs/99/judge", data={"verdict": "accept"}).status_code == 404


def test_an_old_tab_does_not_change_a_newer_answer(hub):
    assert 'name="seen" value=""' in hub.client.get("/runs/1").text
    assert 'name="seen" value="0"' in hub.press("reject", "broken")
    assert "You rejected this result: broken" in hub.press("accept", seen="")       # shows what is so now
    hub.press("clear", seen="1")
    assert hub.said() == (0, "broken")


def test_a_project_deleted_meanwhile_is_not_found(hub, monkeypatch):
    monkeypatch.setattr(runs_routes, "judge", lambda conn, *args: conn.execute("DELETE FROM projects WHERE id = 1"))
    reply = hub.client.post("/runs/1/judge", data={"verdict": "accept", "project": hub.uid})
    assert reply.status_code == 404


def test_a_long_reason_is_cut(hub):
    hub.press("accept", "x" * 2000)
    assert len(hub.said()[1]) == runs.REASON_LIMIT


def test_an_older_database_gets_the_columns(tmp_path):
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as old:
        old.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, task_id INTEGER, agent TEXT, started_at TEXT)")
        old.execute("INSERT INTO runs (id, agent) VALUES (7, 'codex')")
        old.commit()
    with closing(db.connect(path)) as conn:
        db.init_db(conn)
        assert tuple(conn.execute("SELECT id, accepted, accept_reason FROM runs").fetchone()) == (7, None, None)
