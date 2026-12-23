"""RV17: a run the hub cut off when it stopped is offered again by hand, never restarted by itself."""

import re
from contextlib import closing

from conftest import FakeAgent

from app import core, engine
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


def _send(client, page: str):
    """Submit the Run again form as the page renders it."""
    action = re.search(r'<form hx-post="(/runs/\d+/run-again)"', page).group(1)
    fields = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', page[page.index(action):]))
    return client.post(action, data=fields)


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
    assert ">Run again with codex</button>" in page

    assert _send(client, page).headers["HX-Redirect"] == "/runs/2"
    with closing(connect(settings.db_path)) as conn:
        again = conn.execute("SELECT runs.agent, tasks.title, tasks.description, tasks.type FROM runs "
                             "JOIN tasks ON tasks.id = runs.task_id WHERE runs.id = 2").fetchone()
    assert tuple(again) == ("codex", "Add jumping", "Space jumps.", "code")
    page2 = client.get("/runs/1").text
    assert 'sent again as <a href="/runs/2">run #2</a> (codex)' in page2
    assert "Run again with" not in page2
    assert "already sent again as run #2" in _send(client, page).text      # a stale page starts nothing
    assert _runs(settings) == 2


def test_run_again_never_sends_the_task_to_another_agent(client, settings, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Add jumping", "type": "code", "agent": "codex"})
    _cut_off(settings, 1)
    page = client.get("/runs/1").text
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": False})
    assert "not codex" in _send(client, page).text
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    with closing(connect(settings.db_path)) as conn:
        conn.execute("UPDATE runs SET model = 'gone-model' WHERE id = 1")
        conn.commit()
    assert "no longer offers gone-model" in _send(client, page).text       # nor to another model
    assert _runs(settings) == 1


def test_a_tools_run_is_never_offered_run_again(monkeypatch):
    monkeypatch.setattr(core, "tools", {"faketool": object()})
    assert not engine._plain_task({"title": "Make a bracket", "agent": "faketool", "command": "faketool x"})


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
