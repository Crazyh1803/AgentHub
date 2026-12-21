"""RV22: Home's Needs you and Running now (app/inbox.py), and the compact usage strip."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from conftest import FakeAgent

from app import core, inbox, plans
from app.db import connect
from app.runs import QUESTIONS, fail_unfinished_runs


def _sql(settings, query: str, args: tuple = ()) -> None:
    with closing(connect(settings.db_path)) as conn:
        conn.execute(query, args)
        conn.commit()


def _project_with_run(client, monkeypatch, title: str = "Add jumping"):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": title, "type": "code", "agent": "codex"})


def test_home_says_when_nothing_needs_you(client):
    page = client.get("/").text
    assert "Nothing needs you" in page and "Nothing running" in page
    assert 'hx-get="/usage?compact=1"' in page                  # Home's gauges are the compact ones


def test_a_result_is_accepted_from_home_and_leaves_the_list(client, settings, monkeypatch):
    _project_with_run(client, monkeypatch)
    page = client.get("/").text
    assert "Accept: Add jumping" in page
    with closing(connect(settings.db_path)) as conn:
        uid = conn.execute("SELECT uid FROM projects WHERE id = 1").fetchone()[0]
    assert "changed since Home was opened" in client.post("/home/accept/1", data={"project": "wrong"}).text
    after = client.post("/home/accept/1", data={"project": uid}).text
    assert "Accept: Add jumping" not in after and "Nothing needs you" in after
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT accepted FROM runs WHERE id = 1").fetchone()[0] == 1


def test_an_old_result_or_one_followed_up_is_not_listed(client, settings, monkeypatch):
    _project_with_run(client, monkeypatch)
    with closing(connect(settings.db_path)) as conn:
        later = datetime.now(timezone.utc) + timedelta(days=inbox.RESULT_DAYS + 1)
        assert inbox.results(conn, set(), now=later) == []
        assert [item.run_id for item in inbox.results(conn, set())] == [1]
        assert inbox.results(conn, {"codex"}) == []                 # a tool's run is no result to accept
    client.post("/projects/1/tasks", data={"title": "Follow-up", "type": "code", "agent": "codex",
                                           "follows_run_id": "1"})
    with closing(connect(settings.db_path)) as conn:
        assert [item.run_id for item in inbox.results(conn, set())] == [2]


def test_questions_come_first_and_a_cut_off_run_is_listed(client, settings, monkeypatch):
    _project_with_run(client, monkeypatch, "Ask me")
    client.post("/projects/1/tasks", data={"title": "Cut me", "type": "code", "agent": "codex"})
    _sql(settings, "UPDATE tasks SET status = ? WHERE title = 'Ask me'", (QUESTIONS,))
    _sql(settings, "UPDATE runs SET finished_at = NULL, exit_code = NULL WHERE id = 2")
    with closing(connect(settings.db_path)) as conn:
        assert [row["id"] for row in inbox.running(conn)] == [2]
    assert "Stop" in client.get("/home/inbox").text
    with closing(connect(settings.db_path)) as conn:
        fail_unfinished_runs(conn)
    page = client.get("/home/inbox").text
    assert page.index("Answer: Ask me") < page.index("Cut off: Cut me")
    assert "Nothing running" in page


def test_plans_waiting_for_dan_are_listed(monkeypatch):
    waiting = [(4, {"status": plans.DRAFT, "description": "Crops and seasons\nmore", "steps": [{}, {}]}),
               (5, {"status": plans.CHECKING, "description": "Sprites",
                    "steps": [{"status": "done"}, {"status": plans.CHECKING, "number": 2, "title": "Pick one"}]}),
               (6, {"status": plans.DONE, "description": "Finished", "steps": []})]
    monkeypatch.setattr(plans, "list_plans", lambda folder, project_id: waiting)
    items = inbox.plan_items([{"id": 1, "name": "Farm", "uid": "abc", "path": "."}])
    assert [(item.kind, item.title) for item in items] == [
        ("plan", "Approve plan: Crops and seasons"), ("check", "Check: Sprites")]
    assert items[1].detail == "Stopped for your OK at step 2: Pick one"
    assert items[0].href == "/projects/abc/plans/4"


def test_the_compact_usage_strip_is_one_line_per_agent(client):
    compact = client.get("/usage", params={"compact": 1}).text
    assert 'class="usage compact"' in compact and "usage-data" not in compact
    assert "usage-data" in client.get("/usage").text                  # the other pages keep the full gauges


def test_a_plan_file_of_the_wrong_shape_leaves_home_working(client, settings, monkeypatch):
    """Codex's RV22 review: valid JSON that is no plan (null, a list) once made Home a 500."""
    _project_with_run(client, monkeypatch)
    _sql(settings, "UPDATE projects SET status = 'workbench' WHERE id = 1")
    with closing(connect(settings.db_path)) as conn:
        folder = conn.execute("SELECT path FROM projects WHERE id = 1").fetchone()[0]
    from pathlib import Path
    for plan_id, text in ((90, "null"), (91, "[1, 2]"), (92, '{"steps": [3]}')):
        path = plans.plan_path(Path(folder), plan_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        assert plans.read_plan(Path(folder), plan_id) is None
    plans.plan_path(Path(folder), 93).write_text('{"status": "running", "steps": [{}]}', encoding="utf-8")
    assert plans.read_plan(Path(folder), 93, project_id=1)["status"] == plans.ATTENTION   # recovered, no KeyError
    response = client.get("/")
    assert response.status_code == 200 and "Accept: Add jumping" in response.text


def test_accept_and_stop_interrupt_a_poll_rather_than_wait_behind_it(client, settings, monkeypatch):
    _project_with_run(client, monkeypatch)
    client.post("/projects/1/tasks", data={"title": "Going", "type": "code", "agent": "codex"})
    _sql(settings, "UPDATE runs SET finished_at = NULL, exit_code = NULL WHERE id = 2")
    page = client.get("/home/inbox").text
    assert page.count('hx-sync="#inbox:drop"') == 2           # Accept on run 1, Stop on run 2
    assert 'hx-sync="this:abort"' in page                      # the poll is the one that gives way


def test_every_eligible_result_is_counted_newest_finished_first(client, settings, monkeypatch):
    """Codex's RV22 review: more than the old 50-row cut, and finish order unlike id order."""
    _project_with_run(client, monkeypatch, "Result 1")
    with closing(connect(settings.db_path)) as conn:
        task = conn.execute("SELECT task_id FROM runs WHERE id = 1").fetchone()[0]
        start = datetime.now(timezone.utc) - timedelta(hours=2)
        for n in range(2, 61):
            new_task = conn.execute("INSERT INTO tasks (project_id, title, type, agent, status, created_at) "
                                    "SELECT project_id, ?, type, agent, 'done', created_at FROM tasks WHERE id = ?",
                                    (f"Result {n}", task)).lastrowid
            finished = start + timedelta(minutes=(61 - n))           # a higher id finished earlier
            conn.execute("INSERT INTO runs (task_id, agent, started_at, finished_at, duration_s, exit_code) "
                         "VALUES (?, 'codex', ?, ?, 60, 0)", (new_task, start.isoformat(), finished.isoformat()))
        conn.commit()
    page = client.get("/home/inbox").text
    assert "And 52 more" in page                                # 60 results, 8 shown
    assert page.index("Accept: Result 1<") < page.index("Accept: Result 2<") < page.index("Accept: Result 3<")


def test_the_hubs_own_runs_are_no_result_to_accept(client, settings, monkeypatch):
    """RV26's phone check, and Codex's RV26 review: a planner run (with its
    plan), a plan's step and summary, and a free-tool search are the hub's
    own; Dan's own task titled "Plan: ..." still shows."""
    from app import engine
    assert inbox.FREE_TOOL in engine.NOT_PLAIN_TITLES
    _project_with_run(client, monkeypatch)
    _sql(settings, "UPDATE tasks SET title = 'Plan: Add a settings screen' WHERE id = 1")
    assert "Accept: Plan: Add a settings screen" in client.get("/home/inbox").text      # no plan file: his own task
    with closing(connect(settings.db_path)) as conn:
        folder = Path(conn.execute("SELECT path FROM projects WHERE id = 1").fetchone()[0])
    plans.plan_path(folder, 1).parent.mkdir(parents=True, exist_ok=True)
    plans.plan_path(folder, 1).write_text('{"status": "draft", "steps": []}', encoding="utf-8")
    assert "Accept: Plan:" not in client.get("/home/inbox").text                         # the planner's: its plan shows
    for title in ("Plan 7: summary", "Plan 7, step 2: Tint the night", "Look for a free tool: crops"):
        _sql(settings, f"UPDATE tasks SET title = '{title}' WHERE id = 1")
        assert f"Accept: {title}" not in client.get("/home/inbox").text, title
    _sql(settings, "UPDATE tasks SET title = 'Planner tweaks' WHERE id = 1")
    assert "Accept: Planner tweaks" in client.get("/home/inbox").text
