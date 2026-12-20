"""RV17: a run the hub cut off when it stopped is offered again by hand, never restarted by itself."""

from contextlib import closing

from conftest import FakeAgent

from app import core
from app.db import connect
from app.runs import CUT_OFF, fail_unfinished_runs


def _cut_off(settings, run_id: int) -> None:
    """As if the hub had stopped while the run was going, then started again."""
    with closing(connect(settings.db_path)) as conn:
        conn.execute("UPDATE runs SET finished_at = NULL, exit_code = NULL WHERE id = ?", (run_id,))
        conn.commit()
        fail_unfinished_runs(conn)


def _runs(settings) -> int:
    with closing(connect(settings.db_path)) as conn:
        return conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]


def test_a_cut_off_run_offers_run_again_and_nothing_restarts_it(client, settings, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Add jumping", "description": "Space jumps.",
                                           "type": "code", "agent": "codex"})
    _cut_off(settings, 1)
    assert _runs(settings) == 1                     # the start ran no work again
    page = client.get("/runs/1").text
    assert "The hub stopped while this run was going" in page
    assert CUT_OFF in client.get("/runs/1/record").text          # the run's log says so too
    assert 'name="agent" value="codex">Run again with codex' in page

    client.post("/projects/1/tasks", data={"title": "Add jumping", "description": "Space jumps.",
                                           "type": "code", "agent": "codex", "follows_run_id": ""})
    page = client.get("/runs/1").text
    assert 'sent again as <a href="/runs/2">run #2</a> (codex)' in page
    assert "Run again with" not in page


def test_only_a_cut_off_plain_task_offers_run_again(client, settings, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(exit_code=1), "codex": FakeAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Hi", "type": "docs", "agent": "claude_code"})
    assert "Run again with" not in client.get("/runs/1").text        # failed, but not cut off
    client.post("/projects/1/tasks", data={"title": "Plan: a farm game", "type": "docs", "agent": "codex"})
    _cut_off(settings, 2)
    page = client.get("/runs/2").text
    assert "The hub stopped while this run was going" in page and "Run again with" not in page
    assert "Start it again where it came from" in page
