"""M4a: the hub's tests run after each Hub Maintenance run, on the commit it left."""

import json
import subprocess
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from conftest import FakeAgent
from test_hub_project import hub_client, hub_repo, run_in  # noqa: F401 (fixtures)

from app import events, hub_tests, main
from app.db import connect
from app.projects import create_project, load_types
from app.runs import create_task, execute_run, get_run, start_run
from app.settings import ROOT

PASSING = "def test_ok():\n    assert True\n"
FAILING = "def test_broken():\n    assert False\n"


def git(folder, *args):
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True, check=True).stdout.strip()


def commit_all(folder, message):
    git(folder, "add", "-A")
    git(folder, "commit", "-m", message)
    return git(folder, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, git_identity):
    root = tmp_path / "code"
    root.mkdir()
    (root / "test_one.py").write_text(PASSING, encoding="utf-8")
    git(root, "init", "-b", "main")
    commit_all(root, "code")
    return root


def head(folder):
    return git(folder, "rev-parse", "HEAD")


def test_a_passing_suite_is_recorded_for_its_commit(repo):
    commit = head(repo)
    result = hub_tests.run_tests(repo, 7, commit)
    assert result["passed"] and result["commit"] == commit and "1 passed" in result["summary"]
    saved = json.loads((repo / "runs" / "7-tests.json").read_text(encoding="utf-8"))
    assert saved["passed"] and "earlier" not in saved
    assert hub_tests.passed(repo, commit)
    assert hub_tests.note(result).startswith(f"Hub tests passed on {commit[:7]}: 1 passed")
    assert git(repo, "worktree", "list").count("\n") == 0       # the throwaway checkout is gone


def test_a_failing_suite_is_recorded_as_failed(repo):
    (repo / "test_two.py").write_text(FAILING, encoding="utf-8")
    result = hub_tests.run_tests(repo, 8, commit_all(repo, "broken"))
    assert not result["passed"] and "1 failed, 1 passed" in result["summary"]
    assert "test_broken" in result["tail"]
    assert not hub_tests.passed(repo, result["commit"])
    assert "FAILED" in hub_tests.note(result)


def test_the_commit_given_is_tested_not_the_folder_or_a_later_commit(repo):
    good = head(repo)
    (repo / "test_two.py").write_text(FAILING, encoding="utf-8")
    commit_all(repo, "a later run broke it")                         # the branch moved on
    (repo / "test_three.py").write_text(FAILING, encoding="utf-8")   # and is not committed
    result = hub_tests.run_tests(repo, 9, good)
    assert result["passed"] and result["commit"] == good


def test_a_commit_already_tested_is_not_tested_again(repo, monkeypatch):
    first = hub_tests.run_tests(repo, 1, head(repo))
    monkeypatch.setattr(hub_tests, "_suite", lambda *a: pytest.fail("tested again"))
    again = hub_tests.run_tests(repo, 2, head(repo))
    assert again["earlier"] and again["passed"] and again["commit"] == first["commit"]
    assert "already tested" in hub_tests.note(again)
    assert (repo / "runs" / "2-tests.json").is_file()


def test_two_requests_for_one_commit_run_the_suite_once(repo, monkeypatch):
    suites = []

    def slow(folder, commit):
        suites.append(commit)
        time.sleep(0.5)
        return {"passed": True, "summary": "1 passed", "tail": ""}

    monkeypatch.setattr(hub_tests, "_suite", slow)
    jobs = [threading.Thread(target=hub_tests.run_tests, args=(repo, n, head(repo))) for n in (1, 2)]
    for job in jobs:
        job.start()
    for job in jobs:
        job.join()
    assert len(suites) == 1


def test_a_suite_that_runs_too_long_is_ended_with_what_it_started(repo, monkeypatch):
    # The test starts a child that inherits pytest's output and outlives it.
    (repo / "test_two.py").write_text(
        "import subprocess, sys, time\n\n"
        "def test_slow():\n"
        "    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "    time.sleep(120)\n", encoding="utf-8")
    commit = commit_all(repo, "slow")
    monkeypatch.setattr(hub_tests, "TIMEOUT_S", 3)
    started = time.monotonic()
    result = hub_tests.run_tests(repo, 3, commit)
    assert time.monotonic() - started < 60
    assert not result["passed"] and result["summary"].startswith("stopped after")


@pytest.mark.parametrize("record", [None, [], "x", {"commit": "C", "passed": "false", "summary": "s"},
                                    {"commit": "C", "passed": 1, "summary": "s"}, {"commit": "C"}])
def test_a_malformed_record_never_counts_or_crashes(repo, record):
    (repo / "runs").mkdir()
    (repo / "runs" / "5-tests.json").write_text(json.dumps(record).replace('"C"', json.dumps(head(repo))),
                                                encoding="utf-8")
    assert hub_tests.result_for(repo, head(repo)) is None
    assert not hub_tests.passed(repo, head(repo))


def test_an_unknown_commit_has_not_passed(repo):
    assert not hub_tests.passed(repo, "0" * 40)


def test_checkouts_left_by_a_stopped_hub_are_removed_and_others_kept(repo, tmp_path):
    left = Path(tempfile.mkdtemp(prefix=hub_tests.PREFIX)) / "hub"
    git(repo, "worktree", "add", "--detach", str(left), "HEAD")
    other = tmp_path / "mine"
    git(repo, "worktree", "add", "--detach", str(other), "HEAD")
    hub_tests.clean_up(repo)
    assert not left.parent.exists() and other.is_dir()
    listed = git(repo, "worktree", "list")
    assert "mine" in listed and hub_tests.PREFIX not in listed


class Now:
    def add_task(self, fn, *args):
        fn(*args)


def hub_folder(settings):
    return settings.projects_root / "Hub Maintenance"


def test_every_run_reports_its_commit_plan_steps_too(hub_client, settings):
    seen = []
    events.subscribe(listener := lambda event, data: seen.append((event, data)))
    try:
        with closing(connect(settings.db_path)) as conn:
            task_id = create_task(conn, 1, "Step", "", "code", "auto")
            run_id = start_run(conn, task_id, "fake")
            execute_run(settings.db_path, run_id, FakeAgent(), "brief", hub_folder(settings),
                        announce=False)                     # as plans.py runs a step
    finally:
        events.unsubscribe(listener)
    committed = [data for event, data in seen if event == "run_committed"]
    assert committed == [{"run_id": run_id, "folder": hub_folder(settings), "commit": head(hub_folder(settings))}]


def test_a_hub_maintenance_run_gets_the_test_result_for_its_own_commit(hub_client, settings, monkeypatch):
    seen = []

    def fake(folder, run_id, commit):
        seen.append((folder, run_id, commit))
        return {"commit": commit, "passed": True, "summary": "3 passed"}

    monkeypatch.setattr(hub_tests, "run_tests", fake)
    with closing(connect(settings.db_path)) as conn:
        run = run_in(conn, settings, FakeAgent())
        commit = head(hub_folder(settings))
        (hub_folder(settings) / "later.txt").write_text("x", encoding="utf-8")
        commit_all(hub_folder(settings), "a later run")               # the branch moved on first
        main._test_hub(run["id"], hub_folder(settings), commit, Now())
        assert seen == [(hub_folder(settings), run["id"], commit)]
        assert f"Hub tests passed on {commit[:7]}: 3 passed" in get_run(conn, run["id"])["stderr"]


def test_the_listener_starts_the_tests(hub_client, settings, monkeypatch):
    started = []
    monkeypatch.setattr(main, "_test_hub", lambda *a: started.append(a[:3]))
    main._on_run_committed("run_committed", {"run_id": 4, "folder": hub_folder(settings), "commit": "c"})
    main._on_run_committed("run_finished", {"run": {}, "folder": None})
    assert started == [(4, hub_folder(settings), "c")]


def test_no_tests_for_a_hub_maintenance_folder_off_its_branch(hub_client, settings, monkeypatch):
    monkeypatch.setattr(hub_tests, "run_tests", lambda *a: pytest.fail("tested"))
    with closing(connect(settings.db_path)) as conn:
        run = run_in(conn, settings, FakeAgent())
    git(hub_folder(settings), "switch", "-c", "elsewhere")
    main._test_hub(run["id"], hub_folder(settings), "c", Now())


def test_other_projects_get_no_hub_tests(client, settings, monkeypatch):
    monkeypatch.setattr(hub_tests, "run_tests", lambda *a: pytest.fail("tested"))
    with closing(connect(settings.db_path)) as conn:
        folder = create_project(conn, settings.projects_root, load_types(ROOT / "types")["utility"], "Tool")
        project_id = conn.execute("SELECT id FROM projects WHERE name = 'Tool'").fetchone()[0]
        run_id = start_run(conn, create_task(conn, project_id, "T", "", "code", "auto"), "fake")
    main._test_hub(run_id, folder, "c", Now())


def test_a_git_failure_is_a_note_not_a_crash(hub_client, settings, monkeypatch):
    def broken(folder, run_id, commit):
        raise subprocess.CalledProcessError(128, "git", stderr="bad")

    monkeypatch.setattr(hub_tests, "run_tests", broken)
    with closing(connect(settings.db_path)) as conn:
        run = run_in(conn, settings, FakeAgent())
        main._test_hub(run["id"], hub_folder(settings), head(hub_folder(settings)), Now())
        assert "Hub tests didn't run" in get_run(conn, run["id"])["stderr"]
