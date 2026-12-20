"""RV9: the Value page, and a check's answer as Accept / Reject."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest

from app import db, main, value
from app.routes import planning as planning_routes

AGENTS = {"codex", "claude_code", "gemini", "ollama", "opencode"}
NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)


@pytest.fixture
def conn(tmp_path):
    with closing(db.connect(tmp_path / "hub.db")) as conn:
        db.init_db(conn)
        for number, name in ((1, "Game"), (2, "Site")):
            conn.execute("INSERT INTO projects (id, name, type, path, created_at) VALUES (?, ?, 'game', ?, 'x')",
                         (number, name, name))
        yield conn


def add(conn, agent="codex", project=1, title=None, text="", code=0, tokens=None, accepted=None, day="2026-12-19",
        status="done", command=None, finished=True, follows=None):
    number = conn.execute("SELECT count(*) + 1 FROM runs").fetchone()[0]
    conn.execute("INSERT INTO tasks (id, project_id, title, description, type, status, created_at, "
                 "follows_run_id) VALUES (?, ?, ?, ?, 'code', ?, 'x', ?)",
                 (number, project, title or f"Task {number}", text, status, follows))
    conn.execute("INSERT INTO runs (id, task_id, agent, started_at, finished_at, exit_code, tokens_in, tokens_out, "
                 "accepted, command) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (number, number, agent, f"{day}T10:00:00+00:00", "x" if finished else None, code,
                  tokens and tokens - 10, tokens and 10, accepted, command))


def report(conn, days=30):
    return value.report(conn, AGENTS, days, NOW)


def test_tokens_per_accepted_result_counts_the_rejected_ones_too(conn):
    add(conn, tokens=1000, accepted=1)
    add(conn, tokens=2000, accepted=0)
    add(conn, tokens=5000)              # not judged: spent, but says nothing of the price
    add(conn, accepted=1)               # accepted, tokens unknown: in neither part
    total = report(conn).total
    assert (total.tokens, total.unknown, total.counted) == (8000, 1, 3)
    assert (total.accepted, total.rejected, total.judged) == (2, 1, 3)
    assert total.per_accepted == 3000


def test_nothing_known_is_not_zero(conn):
    add(conn)
    add(conn, tokens=100, accepted=0)
    assert report(conn).total.per_accepted is None
    assert value.Row("x").failed_pct is None and value.Row("x").redone_pct is None


def test_failed_stopped_and_asked_are_told_apart(conn):
    add(conn)
    for code in (1, 124, 130):
        add(conn, code=code)
    add(conn, status="questions")
    total = report(conn).total
    assert (total.worked, total.failed, total.stopped, total.asked) == (1, 2, 1, 1)
    assert total.failed_pct == 67


def test_redone_is_the_same_work_run_again(conn):
    add(conn, title="Write it", text="a page")
    add(conn, title="Write it", text="a page", agent="claude_code")     # redone by another agent
    add(conn, title="Write it", text="another page")
    add(conn, title="Write it", text="a page", project=2)
    add(conn, title="Plan 5, step 2: Icons", text="red")
    add(conn, title="Plan 5, step 2: Icons", text="blue")               # changed at a check
    add(conn, title="Try", code=1)
    add(conn, title="Try")                                              # a retry: failed, not redone
    add(conn, title="Ask", status="questions")
    add(conn, title="Ask")                                              # it answers the questions
    result = report(conn)
    assert result.total.redone == 2
    assert {row.name: row.redone for row in result.agents} == {"codex": 2, "claude_code": 0}


def test_the_next_plan_step_with_the_same_title_is_no_redo(conn):
    add(conn, title="Plan 5, step 1: Icons", text="red")
    add(conn, title="Plan 5, step 2: Icons", text="blue", follows=1)
    assert report(conn).total.redone == 0


def test_opencode_on_this_pcs_model_spends_nothing_paid(conn):
    for model, tokens in (("ollama/qwen", 500), ("ollama/qwen", None), ("other/model", 70)):
        add(conn, agent="opencode", tokens=tokens)
        conn.execute("UPDATE runs SET model = ? WHERE id = (SELECT max(id) FROM runs)", (model,))
    total = report(conn).total
    assert (total.tokens, total.local, total.unknown) == (70, 2, 0)


def test_the_same_reply_twice_is_no_redo(conn):
    add(conn, title="Follow-up: Game", text="go on")
    add(conn, title="Follow-up: Game", text="go on", follows=1)
    assert report(conn).total.redone == 0


def test_a_redo_outside_the_period_still_counts_only_the_periods_runs(conn):
    add(conn, title="Old", day="2026-11-01")
    add(conn, title="Old")
    assert (report(conn).total.runs, report(conn).total.redone) == (1, 0)
    assert (report(conn, 0).total.runs, report(conn, 0).total.redone) == (2, 1)


def test_tools_ideas_and_unfinished_runs_are_left_out_and_local_is_no_unknown(conn):
    add(conn, agent="blender")
    add(conn, agent="codex", command="an old tool of that name")
    add(conn, agent="social_create", code=1)        # the hub's own tool, failed before it had a command
    add(conn, agent="note")
    add(conn, finished=False, code=None)
    add(conn, agent="ollama")
    total = report(conn).total
    assert (total.runs, total.local, total.unknown) == (1, 1, 0)


def test_rows_are_per_project_and_agent_most_tokens_first(conn):
    add(conn, tokens=100)
    add(conn, project=2, agent="gemini", tokens=900)
    result = report(conn)
    assert [(row.name, row.tokens) for row in result.projects] == [("Site", 900), ("Game", 100)]
    assert [row.name for row in result.agents] == ["gemini", "codex"]
    assert result.projects[0].uid and not result.agents[0].uid


def test_the_page(client, settings):
    assert "No agent run finished" in client.get("/value").text
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    today = datetime.now(timezone.utc).date().isoformat()
    with closing(db.connect(settings.db_path)) as conn:
        add(conn, tokens=12_000, accepted=1, day=today)
        add(conn, day=today)
        conn.commit()
    page = client.get("/value").text
    assert "12k+" in page and "1 run has no count" in page and "1 accepted, 0 rejected" in page and "MyGame</a>" in page
    assert 'href="/value?days=30" class="current"' in client.get("/value?days=12").text      # not a period
    assert 'href="/value"' in client.get("/").text


def test_an_answer_at_a_check_is_his_word_on_the_run(client, settings, monkeypatch, capsys):
    client.post("/projects", data={"name": "MyGame", "type": "game"})

    def said():
        with closing(db.connect(settings.db_path)) as conn:
            return tuple(conn.execute("SELECT accepted, accept_reason FROM runs WHERE id = 1").fetchone())

    with closing(db.connect(settings.db_path)) as conn:
        add(conn)
        conn.commit()
    planning_routes._judge_at_check(1, 1, False, "too dark")
    assert said() == (0, "too dark")
    client.post("/runs/1/judge", data={"verdict": "clear", "seen": "0", "project": uid(settings)})
    client.post("/runs/1/judge", data={"verdict": "accept", "reason": "lovely", "project": uid(settings)})
    planning_routes._judge_at_check(1, 1, True, "")
    assert said() == (1, "lovely")          # his own reason stays
    planning_routes._judge_at_check(1, 1, False, "changed my mind")
    assert said() == (0, "changed my mind")
    planning_routes._judge_at_check(1, 99, True, "")      # a run that is gone
    planning_routes._judge_at_check(2, 1, True, "")    # another project's plan names it
    assert said() == (0, "changed my mind")

    def locked(*args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(planning_routes, "judge", locked)
    planning_routes._judge_at_check(1, 1, True, "")       # the plan goes on all the same
    assert "not kept on run 1: database is locked" in capsys.readouterr().err


def uid(settings):
    with closing(db.connect(settings.db_path)) as conn:
        return conn.execute("SELECT uid FROM projects").fetchone()["uid"]
