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

from app import hub_tests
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


def RESULTS(repo):
    """The hub's data folder stand-in: outside the repo an agent writes to."""
    return repo.parent / "hub-tests"


@pytest.fixture(autouse=True)
def hub_open():
    hub_tests.start()
    yield
    hub_tests.start()


def test_a_passing_suite_is_recorded_for_its_commit(repo):
    commit = head(repo)
    result = hub_tests.run_tests(repo, commit, RESULTS(repo))
    assert result["passed"] and result["commit"] == commit and "1 passed" in result["summary"]
    saved = json.loads((RESULTS(repo) / f"{commit}.json").read_text(encoding="utf-8"))
    assert saved["passed"] and "earlier" not in saved
    assert hub_tests.passed(RESULTS(repo), commit)
    assert not (repo / "runs").exists()                         # nothing in the agent's folder
    assert hub_tests.note(result).startswith(f"Hub tests passed on {commit[:7]}: 1 passed")
    assert git(repo, "worktree", "list").count("\n") == 0       # the throwaway checkout is gone


def test_a_failing_suite_is_recorded_as_failed(repo):
    (repo / "test_two.py").write_text(FAILING, encoding="utf-8")
    result = hub_tests.run_tests(repo, commit_all(repo, "broken"), RESULTS(repo))
    assert not result["passed"] and "1 failed, 1 passed" in result["summary"]
    assert "test_broken" in result["tail"]
    assert not hub_tests.passed(RESULTS(repo), result["commit"])
    assert "FAILED" in hub_tests.note(result)


def test_the_commit_given_is_tested_not_the_folder_or_a_later_commit(repo):
    good = head(repo)
    (repo / "test_two.py").write_text(FAILING, encoding="utf-8")
    commit_all(repo, "a later run broke it")                         # the branch moved on
    (repo / "test_three.py").write_text(FAILING, encoding="utf-8")   # and is not committed
    result = hub_tests.run_tests(repo, good, RESULTS(repo))
    assert result["passed"] and result["commit"] == good


def test_a_commit_already_tested_is_not_tested_again(repo, monkeypatch):
    first = hub_tests.run_tests(repo, head(repo), RESULTS(repo))
    monkeypatch.setattr(hub_tests, "_suite", lambda *a: pytest.fail("tested again"))
    again = hub_tests.run_tests(repo, head(repo), RESULTS(repo))
    assert again["earlier"] and again["passed"] and again["commit"] == first["commit"]
    assert "already tested" in hub_tests.note(again)


def test_two_requests_for_one_commit_run_the_suite_once(repo, monkeypatch):
    suites = []

    def slow(folder, commit):
        suites.append(commit)
        time.sleep(0.5)
        return {"passed": True, "summary": "1 passed", "tail": ""}

    monkeypatch.setattr(hub_tests, "_suite", slow)
    jobs = [threading.Thread(target=hub_tests.run_tests, args=(repo, head(repo), RESULTS(repo))) for _ in (1, 2)]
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
    result = hub_tests.run_tests(repo, commit, RESULTS(repo))
    assert time.monotonic() - started < 60
    assert not result["passed"] and result["summary"].startswith("stopped after")


@pytest.mark.parametrize("record", [None, [], "x", {"commit": "C", "passed": "false", "summary": "s"},
                                    {"commit": "C", "passed": 1, "summary": "s"}, {"commit": "C"}])
def test_a_malformed_record_never_counts_or_crashes(repo, record):
    RESULTS(repo).mkdir()
    (RESULTS(repo) / f"{head(repo)}.json").write_text(
        json.dumps(record).replace('"C"', json.dumps(head(repo))), encoding="utf-8")
    assert hub_tests.result_for(RESULTS(repo), head(repo)) is None
    assert not hub_tests.passed(RESULTS(repo), head(repo))


def test_a_record_an_agent_writes_in_its_folder_proves_nothing(repo, monkeypatch):
    forged = {"commit": head(repo), "passed": True, "summary": "1 passed", "tail": ""}
    (repo / "runs").mkdir()
    (repo / "runs" / f"{head(repo)}.json").write_text(json.dumps(forged), encoding="utf-8")
    (repo / "runs" / "1-tests.json").write_text(json.dumps(forged), encoding="utf-8")
    assert not hub_tests.passed(RESULTS(repo), head(repo))
    ran = []
    monkeypatch.setattr(hub_tests, "_suite", lambda *a: ran.append(1) or {"passed": False, "summary": "s", "tail": ""})
    assert not hub_tests.run_tests(repo, head(repo), RESULTS(repo))["passed"] and ran


def test_only_a_full_sha_is_a_commit(repo):
    with pytest.raises(ValueError):
        hub_tests.run_tests(repo, "../../x", RESULTS(repo))
    assert hub_tests.result_for(RESULTS(repo), "HEAD") is None


def test_stop_ends_a_running_suite_and_starts_no_other(repo):
    (repo / "test_two.py").write_text(
        "import subprocess, sys, time\n\n"
        "def test_slow():\n"
        "    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "    time.sleep(120)\n", encoding="utf-8")
    commit = commit_all(repo, "slow")
    outcome = []

    def job():
        try:
            outcome.append(hub_tests.run_tests(repo, commit, RESULTS(repo)))
        except hub_tests.Stopped:
            outcome.append("stopped")

    worker = threading.Thread(target=job)
    worker.start()
    deadline = time.monotonic() + 30
    while hub_tests._running is None and time.monotonic() < deadline:
        time.sleep(0.1)
    assert hub_tests.busy()
    hub_tests.stop()
    worker.join(60)
    assert outcome == ["stopped"] and not hub_tests.busy()
    assert hub_tests.result_for(RESULTS(repo), commit) is None          # no result recorded
    with pytest.raises(hub_tests.Stopped):
        hub_tests.run_tests(repo, commit, RESULTS(repo))


def test_an_unknown_commit_has_not_passed(repo):
    assert not hub_tests.passed(RESULTS(repo), "0" * 40)


def test_checkouts_left_by_a_stopped_hub_are_removed_and_others_kept(repo, tmp_path):
    left = Path(tempfile.mkdtemp(prefix=hub_tests.PREFIX)) / "hub"
    git(repo, "worktree", "add", "--detach", str(left), "HEAD")
    other = tmp_path / "mine"
    git(repo, "worktree", "add", "--detach", str(other), "HEAD")
    hub_tests.clean_up(repo)
    assert not left.parent.exists() and other.is_dir()
    listed = git(repo, "worktree", "list")
    assert "mine" in listed and hub_tests.PREFIX not in listed


def hub_folder(settings):
    return settings.projects_root / "Hub Maintenance"


def hub_uid(settings):
    with closing(connect(settings.db_path)) as conn:
        return conn.execute("SELECT uid FROM projects WHERE type = 'hub'").fetchone()[0]


def press(client, run_id, uid):
    return client.post(f"/runs/{run_id}/hub-tests", data={"project": uid}, headers={"HX-Request": "true"}).text


def test_a_run_never_starts_the_hub_tests_by_itself(hub_client, settings, monkeypatch):
    monkeypatch.setattr(hub_tests, "run_tests", lambda *a: pytest.fail("tested without a click"))
    with closing(connect(settings.db_path)) as conn:
        run = run_in(conn, settings, FakeAgent())
    assert run["exit_code"] == 0


def test_the_button_tests_the_branch_as_it_is_and_notes_the_result(hub_client, settings, monkeypatch):
    seen = []

    def fake(folder, commit, results):
        seen.append((folder, commit, results))
        return {"commit": commit, "passed": True, "summary": "3 passed"}

    monkeypatch.setattr(hub_tests, "run_tests", fake)
    with closing(connect(settings.db_path)) as conn:
        run = run_in(conn, settings, FakeAgent())
    page = hub_client.get(f"/runs/{run['id']}").text
    assert "Test the changes" in page
    commit = head(hub_folder(settings))
    answer = press(hub_client, run["id"], hub_uid(settings))
    assert "Testing the changes</strong>" in answer and f"<code>{commit[:7]}" in answer
    assert seen == [(hub_folder(settings), commit, settings.db_path.parent / "hub-tests")]
    with closing(connect(settings.db_path)) as conn:
        assert f"Hub tests passed on {commit[:7]}: 3 passed" in get_run(conn, run["id"])["stderr"]


def test_the_button_refuses_a_folder_off_its_branch_a_wrong_project_and_a_busy_suite(hub_client, settings,
                                                                                     monkeypatch):
    monkeypatch.setattr(hub_tests, "run_tests", lambda *a: pytest.fail("tested"))
    with closing(connect(settings.db_path)) as conn:
        run = run_in(conn, settings, FakeAgent())
    assert "another project" in press(hub_client, run["id"], "not-its-uid")
    assert hub_tests.reserve()
    try:
        assert "already running" in press(hub_client, run["id"], hub_uid(settings))
    finally:
        hub_tests.release()
    git(hub_folder(settings), "switch", "-c", "elsewhere")
    assert "hub/maintenance" in press(hub_client, run["id"], hub_uid(settings))


def test_other_projects_have_no_hub_tests_button(client, settings, monkeypatch):
    monkeypatch.setattr(hub_tests, "run_tests", lambda *a: pytest.fail("tested"))
    with closing(connect(settings.db_path)) as conn:
        create_project(conn, settings.projects_root, load_types(ROOT / "types")["utility"], "Tool")
        project = conn.execute("SELECT id, uid FROM projects WHERE name = 'Tool'").fetchone()
        run_id = start_run(conn, create_task(conn, project["id"], "T", "", "code", "auto"), "fake")
        execute_run(settings.db_path, run_id, FakeAgent(), "brief", settings.projects_root / "Tool")
    assert "Test the changes" not in client.get(f"/runs/{run_id}").text
    assert "Only Hub Maintenance" in press(client, run_id, project["uid"])


def test_a_git_failure_is_a_note_not_a_crash(hub_client, settings, monkeypatch):
    def broken(folder, commit, results):
        raise subprocess.CalledProcessError(128, "git", stderr="bad")

    monkeypatch.setattr(hub_tests, "run_tests", broken)
    with closing(connect(settings.db_path)) as conn:
        run = run_in(conn, settings, FakeAgent())
    press(hub_client, run["id"], hub_uid(settings))
    with closing(connect(settings.db_path)) as conn:
        assert "Hub tests didn't run" in get_run(conn, run["id"])["stderr"]


def test_the_suite_doesnt_inherit_the_running_hubs_mode(monkeypatch):
    """A hub in its desktop window sets AGENT_HUB_DESKTOP=1; the suite it
    starts must not see it, or test_instance expects the wrong mode."""
    monkeypatch.setenv("AGENT_HUB_DESKTOP", "1")
    monkeypatch.setenv("PYTHONPATH", "elsewhere")
    env = hub_tests._env()
    assert "AGENT_HUB_DESKTOP" not in env and "PYTHONPATH" not in env


def test_running_says_what_and_since_when_until_released():
    assert hub_tests.running() is None
    assert hub_tests.reserve("a" * 40)
    try:
        now = hub_tests.running()
        assert now["commit"] == "a" * 40 and len(now["since"]) == 5
    finally:
        hub_tests.release()
    assert hub_tests.running() is None


def test_failures_are_read_from_pytests_short_summary():
    tail = ("FAILED tests/test_instance.py::test_mode - AssertionError: ...\n"
            "ERROR tests/test_x.py::test_y\n"
            "FAILED tests/test_instance.py::test_mode - again\n"
            "1 failed, 9 passed")
    assert hub_tests.failures({"tail": tail}) == ["tests/test_instance.py::test_mode", "tests/test_x.py::test_y"]
    assert hub_tests.failures(None) == [] and hub_tests.failures({"passed": True}) == []


def test_the_run_page_shows_the_running_suite_and_then_its_result(hub_client, settings, monkeypatch):
    with closing(connect(settings.db_path)) as conn:
        run = run_in(conn, settings, FakeAgent())
    commit = head(hub_folder(settings))
    status = f"/runs/{run['id']}/hub-tests"
    assert f'hx-get="{status}"' in hub_client.get(f"/runs/{run['id']}").text
    assert "aren't tested yet" in hub_client.get(status).text
    assert hub_tests.reserve(commit)
    try:
        page = hub_client.get(status).text
        assert "Testing the changes</strong>" in page and f"<code>{commit[:7]}" in page
        assert 'hx-trigger="load delay:15s"' in page
    finally:
        hub_tests.release()
    results = settings.db_path.parent / "hub-tests"
    results.mkdir(parents=True, exist_ok=True)
    (results / f"{commit}.json").write_text(json.dumps({
        "commit": commit, "passed": False, "summary": "1 failed, 5 passed",
        "tail": "FAILED tests/test_a.py::test_b - boom\n1 failed, 5 passed"}), encoding="utf-8")
    page = hub_client.get(status).text
    assert "The tests failed" in page and "tests/test_a.py::test_b" in page and "delay:15s" not in page


def test_the_status_of_another_projects_run_is_empty(client, settings):
    with closing(connect(settings.db_path)) as conn:
        create_project(conn, settings.projects_root, load_types(ROOT / "types")["utility"], "Tool")
        project = conn.execute("SELECT id FROM projects WHERE name = 'Tool'").fetchone()
        run_id = start_run(conn, create_task(conn, project["id"], "T", "", "code", "auto"), "fake")
        execute_run(settings.db_path, run_id, FakeAgent(), "brief", settings.projects_root / "Tool")
    assert client.get(f"/runs/{run_id}/hub-tests").text == ""
