"""M4a: the hub's tests run after each Hub Maintenance run, on the commit it left."""

import json
import subprocess
from contextlib import closing

import pytest
from conftest import FakeAgent
from test_hub_project import hub_client, hub_repo, run_in  # noqa: F401 (fixtures)

from app import hub_tests, main
from app.db import connect
from app.projects import create_project, load_types
from app.runs import get_run
from app.settings import ROOT

PASSING = "def test_ok():\n    assert True\n"
FAILING = "def test_broken():\n    assert False\n"


def git(folder, *args):
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, git_identity):
    root = tmp_path / "code"
    root.mkdir()
    (root / "test_one.py").write_text(PASSING, encoding="utf-8")
    git(root, "init", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-m", "code")
    return root


def test_a_passing_suite_is_recorded_for_its_commit(repo):
    result = hub_tests.run_tests(repo, 7)
    commit = git(repo, "rev-parse", "HEAD")
    assert result["passed"] and result["commit"] == commit and "1 passed" in result["summary"]
    saved = json.loads((repo / "runs" / "7-tests.json").read_text(encoding="utf-8"))
    assert saved["passed"] and "earlier" not in saved
    assert hub_tests.passed(repo, commit)
    assert hub_tests.note(result).startswith(f"Hub tests passed on {commit[:7]}: 1 passed")
    assert git(repo, "worktree", "list").count("\n") == 0       # the throwaway checkout is gone


def test_a_failing_suite_is_recorded_as_failed(repo):
    (repo / "test_two.py").write_text(FAILING, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "broken")
    result = hub_tests.run_tests(repo, 8)
    assert not result["passed"] and "1 failed, 1 passed" in result["summary"]
    assert "test_broken" in result["tail"]
    assert not hub_tests.passed(repo, result["commit"])
    assert "FAILED" in hub_tests.note(result)


def test_only_committed_code_is_tested(repo):
    (repo / "test_two.py").write_text(FAILING, encoding="utf-8")     # not committed
    assert hub_tests.run_tests(repo, 9)["passed"]


def test_a_commit_already_tested_is_not_tested_again(repo, monkeypatch):
    first = hub_tests.run_tests(repo, 1)
    monkeypatch.setattr(hub_tests, "_suite", lambda *a: pytest.fail("tested again"))
    again = hub_tests.run_tests(repo, 2)
    assert again["earlier"] and again["passed"] and again["commit"] == first["commit"]
    assert "already tested" in hub_tests.note(again)
    assert (repo / "runs" / "2-tests.json").is_file()


def test_a_suite_that_runs_too_long_fails(repo, monkeypatch):
    (repo / "test_two.py").write_text("import time\n\ndef test_slow():\n    time.sleep(30)\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "slow")
    monkeypatch.setattr(hub_tests, "TIMEOUT_S", 3)
    result = hub_tests.run_tests(repo, 3)
    assert not result["passed"] and result["summary"].startswith("stopped after")


def test_an_unknown_commit_has_not_passed(repo):
    assert not hub_tests.passed(repo, "0" * 40)


class Now:
    def add_task(self, fn, *args):
        fn(*args)


def test_a_hub_maintenance_run_gets_the_test_result_as_a_note(hub_client, settings, monkeypatch):
    seen = []

    def fake(folder, run_id):
        seen.append((folder, run_id))
        return {"commit": "abcdef1234", "passed": True, "summary": "3 passed"}

    monkeypatch.setattr(hub_tests, "run_tests", fake)
    with closing(connect(settings.db_path)) as conn:
        run = run_in(conn, settings, FakeAgent())
        main._test_hub(run["id"], 1, Now())
        assert seen == [(settings.projects_root / "Hub Maintenance", run["id"])]
        assert "Hub tests passed on abcdef1: 3 passed" in get_run(conn, run["id"])["stderr"]


def test_no_tests_for_a_hub_maintenance_folder_off_its_branch(hub_client, settings, monkeypatch, hub_repo):
    monkeypatch.setattr(hub_tests, "run_tests", lambda *a: pytest.fail("tested"))
    git(settings.projects_root / "Hub Maintenance", "switch", "-c", "elsewhere")
    main._test_hub(1, 1, Now())


def test_other_projects_get_no_hub_tests(client, settings, monkeypatch):
    monkeypatch.setattr(hub_tests, "run_tests", lambda *a: pytest.fail("tested"))
    with closing(connect(settings.db_path)) as conn:
        create_project(conn, settings.projects_root, load_types(ROOT / "types")["utility"], "Tool")
        project_id = conn.execute("SELECT id FROM projects WHERE name = 'Tool'").fetchone()[0]
    main._test_hub(1, project_id, Now())


def test_a_git_failure_is_a_note_not_a_crash(hub_client, settings, monkeypatch):
    def broken(folder, run_id):
        raise subprocess.CalledProcessError(128, "git", stderr="bad")

    monkeypatch.setattr(hub_tests, "run_tests", broken)
    with closing(connect(settings.db_path)) as conn:
        run = run_in(conn, settings, FakeAgent())
        main._test_hub(run["id"], 1, Now())
        assert "Hub tests didn't run" in get_run(conn, run["id"])["stderr"]
