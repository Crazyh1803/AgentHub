"""PA1: starting a task or a plan without a web request (for the phone bot)."""

from contextlib import closing

import pytest
from conftest import FakeAgent

from app import main
from app import engine
from app import core
from app.db import connect
from app.runs import create_task, get_run, start_run


class Later:
    """Stands in for FastAPI's BackgroundTasks: keeps what it was given."""

    def __init__(self):
        self.tasks = []

    def add_task(self, fn, *args):
        self.tasks.append((fn, args))

    def run_all(self):
        for fn, args in self.tasks:
            fn(*args)


@pytest.fixture
def project(client, settings, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        return core.project_or_404(conn, 1)


def test_task_form_has_the_web_forms_defaults():
    assert engine.task_form("Say hello") == {
        "title": "Say hello", "description": "", "type": "code", "agent": "auto",
        "model": "", "follows": "", "quality": "",
    }


def test_a_task_starts_from_a_plain_form_outside_a_request(project, settings):
    later = Later()
    run_id, plan = engine._start_task(later, project, engine.task_form("Say hello", type="docs"))
    assert run_id == 1 and not plan["error"]
    assert len(later.tasks) == 1                        # nothing ran yet
    later.run_all()
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
    assert run["title"] == "Say hello"
    assert run["agent"] == "claude_code"                # routed: codex is down in these tests
    assert run["exit_code"] == 0


def test_a_busy_project_refuses_a_plain_form_task(project, settings):
    with closing(connect(settings.db_path)) as conn:
        start_run(conn, create_task(conn, 1, "Slow one", "", "code", "auto"), "claude_code")
    later = Later()
    run_id, plan = engine._start_task(later, project, engine.task_form("Another"))
    assert run_id is None
    assert plan["error"] == core.BUSY_ERROR
    assert later.tasks == []


def test_a_planner_starts_outside_a_request(project, settings):
    later = Later()
    run_id, error = engine.start_planner(later, project, "A farming game\nwith crops")
    assert error is None and len(later.tasks) == 1
    with closing(connect(settings.db_path)) as conn:
        assert get_run(conn, run_id)["title"] == "Plan: A farming game"


def test_a_planner_needs_a_description_and_a_free_project(project, settings):
    assert engine.start_planner(Later(), project, "  ") == (None, "Describe what to build first.")
    with closing(connect(settings.db_path)) as conn:
        start_run(conn, create_task(conn, 1, "Slow one", "", "code", "auto"), "claude_code")
    run_id, error = engine.start_planner(Later(), project, "A farming game")
    assert run_id is None and "already has a run in progress" in error


class Refuses:
    """A scheduler that cannot take the job."""

    def add_task(self, fn, *args):
        raise RuntimeError("no threads left")


def test_a_task_the_scheduler_refuses_fails_and_frees_the_project(project, settings):
    run_id, plan = engine._start_task(Refuses(), project, engine.task_form("Say hello", type="docs"))
    assert run_id is None and "no threads left" in plan["error"]
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, 1)
    assert run["finished_at"] is not None and "no threads left" in run["stderr"]
    run_id, plan = engine._start_task(Later(), project, engine.task_form("Again", type="docs"))
    assert run_id == 2 and not plan["error"]


def test_a_planner_the_scheduler_refuses_fails_and_frees_the_project(project, settings):
    run_id, error = engine.start_planner(Refuses(), project, "A farming game")
    assert run_id is None and "no threads left" in error
    run_id, error = engine.start_planner(Later(), project, "A farming game")
    assert run_id == 2 and error is None


def test_a_run_whose_setup_fails_is_failed_and_frees_the_project(project, settings, monkeypatch):
    real, calls = engine._prepared, []

    def broken_once(*args):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("mcp config is read-only")
        return real(*args)
    monkeypatch.setattr(engine, "_prepared", broken_once)
    run_id, plan = engine._start_task(Later(), project, engine.task_form("Say hello", type="docs"))
    assert run_id is None and "read-only" in plan["error"]
    with closing(connect(settings.db_path)) as conn:
        assert get_run(conn, 1)["finished_at"] is not None
    run_id, plan = engine._start_task(Later(), project, engine.task_form("Again", type="docs"))
    assert run_id == 2


def test_a_planner_whose_setup_fails_records_nothing(project, settings, monkeypatch):
    def broken(*args):
        raise OSError("capabilities.yaml is unreadable")
    monkeypatch.setattr(engine, "run_timeout_s", broken)
    with pytest.raises(OSError):
        engine.start_planner(Later(), project, "A farming game")
    with closing(connect(settings.db_path)) as conn:
        assert get_run(conn, 1) is None                 # nothing recorded, nothing busy
