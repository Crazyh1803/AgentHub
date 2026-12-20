import json
import subprocess
from contextlib import closing

import pytest
from conftest import FakeAgent

from app import runs
from app.db import connect, init_db, save_texts
from app.projects import create_project, load_types
from app.runs import (
    EXIT_HUB_ERROR,
    create_task,
    execute_run,
    fail_unfinished_runs,
    get_run,
    list_runs,
    project_is_busy,
    recent_runs,
    start_run,
    whole_runs,
)
from app.settings import ROOT

TYPES = load_types(ROOT / "types")


@pytest.fixture
def conn(settings, git_identity):
    settings.projects_root.mkdir()
    with closing(connect(settings.db_path)) as conn:
        init_db(conn)
        yield conn


@pytest.fixture
def folder(conn, settings):
    return create_project(conn, settings.projects_root, TYPES["utility"], "Tool")


def new_run(conn, title="Say hello"):
    task_id = create_task(conn, 1, title, "", "code", "auto")
    return start_run(conn, task_id, "fake")


def git(folder, *args):
    result = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True)
    return result.stdout.strip()


def test_a_run_is_recorded_with_its_diff_and_two_commits(conn, settings, folder):
    run_id = new_run(conn)
    assert project_is_busy(conn, 1)

    execute_run(settings.db_path, run_id, FakeAgent(), "the brief", folder, "chosen on the task")

    run = get_run(conn, run_id)
    assert run["exit_code"] == 0
    assert run["stdout"] == "got 9 characters"
    assert run["duration_s"] == 1.5
    assert run["finished_at"] is not None
    assert json.loads(run["files_changed"]) == ["src/hello.txt"]
    assert "+hello" in run["diff"]
    assert run["brief_path"] == "runs/1-brief.md"
    assert not project_is_busy(conn, 1)
    assert conn.execute("SELECT status FROM tasks").fetchone()[0] == "done"

    assert (folder / "runs" / "1-brief.md").read_text(encoding="utf-8") == "the brief"
    assert git(folder, "log", "--format=%s").splitlines() == [
        "hub: run 1 - Say hello",
        "hub: snapshot before run 1",
        "hub: create project Tool",
    ]
    assert git(folder, "status", "--porcelain") == ""


def test_the_run_file_holds_the_outcome(conn, settings, folder):
    execute_run(settings.db_path, new_run(conn), FakeAgent(), "the brief", folder, "chosen on the task")

    report = (folder / "runs" / "1.md").read_text(encoding="utf-8")
    assert report.startswith("# Run 1: Say hello")
    assert "- Agent: fake (chosen on the task)" in report
    assert "- Exit code: 0" in report
    assert "- Files changed: src/hello.txt" in report
    assert "got 9 characters" in report
    assert "+hello" in report


def test_work_done_before_the_run_goes_in_the_snapshot_not_the_diff(conn, settings, folder):
    (folder / "notes" / "mine.md").write_text("my own edit\n", encoding="utf-8")
    run_id = new_run(conn)
    execute_run(settings.db_path, run_id, FakeAgent(), "the brief", folder)

    run = get_run(conn, run_id)
    assert json.loads(run["files_changed"]) == ["src/hello.txt"]
    assert "my own edit" not in run["diff"]
    assert "notes/mine.md" in git(folder, "show", "--name-only", "--format=", "HEAD~1")


def test_a_failing_agent_marks_the_task_failed_but_still_commits(conn, settings, folder):
    run_id = new_run(conn)
    execute_run(settings.db_path, run_id, FakeAgent(exit_code=3), "the brief", folder)

    assert get_run(conn, run_id)["exit_code"] == 3
    assert conn.execute("SELECT status FROM tasks").fetchone()[0] == "failed"
    assert git(folder, "status", "--porcelain") == ""


def test_a_hub_failure_is_recorded_instead_of_raised(conn, settings, folder, tmp_path):
    run_id = new_run(conn)
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    execute_run(settings.db_path, run_id, FakeAgent(), "the brief", not_a_repo)

    run = get_run(conn, run_id)
    assert run["exit_code"] == EXIT_HUB_ERROR
    assert "Hub error: git" in run["stderr"]
    assert run["finished_at"] is not None


def test_runs_cut_off_by_a_restart_are_marked_failed(conn, folder):
    run_id = new_run(conn)
    assert fail_unfinished_runs(conn) == 1

    run = get_run(conn, run_id)
    assert run["exit_code"] == EXIT_HUB_ERROR
    assert "hub stopped" in run["stderr"]
    assert conn.execute("SELECT status FROM tasks").fetchone()[0] == "failed"
    assert fail_unfinished_runs(conn) == 0


def test_runs_are_listed_newest_first_with_their_task(conn, settings, folder):
    execute_run(settings.db_path, new_run(conn, "First"), FakeAgent(), "b", folder)
    execute_run(settings.db_path, new_run(conn, "Second"), FakeAgent(), "b", folder)
    assert [run["title"] for run in list_runs(conn, 1)] == ["Second", "First"]
    assert [run["title"] for run in list_runs(conn, 1, 1)] == ["Second"]


def test_the_run_lists_leave_the_big_text_out(conn, settings, folder):
    """RV11: a list reads what it shows, so a long history stays quick."""
    execute_run(settings.db_path, new_run(conn, "First"), FakeAgent(), "b", folder)
    big = {"stdout", "stderr", "diff", "description"}
    for (row,) in (list_runs(conn, 1), recent_runs(conn)):
        assert not big & set(row.keys())
    (whole,) = whole_runs(conn, 1)
    assert big < set(whole.keys())


def test_thread_for_walks_back_through_follow_ups(conn, folder):
    import json as _json

    from app.runs import create_task, start_run, thread_for

    first = start_run(conn, create_task(conn, 1, "One", "", "code", "auto"), "codex")
    conn.execute("UPDATE runs SET files_changed = ?, exit_code = 0 WHERE id = ?",
                 (_json.dumps(["a.py"]), first))
    save_texts(conn, first, stdout="did one")
    second = start_run(conn, create_task(conn, 1, "Two", "", "code", "auto", first), "codex")
    third = start_run(conn, create_task(conn, 1, "Three", "", "code", "auto", second), "codex", "gpt-a")
    fourth = start_run(conn, create_task(conn, 1, "Four", "", "code", "auto", third), "codex")
    conn.commit()

    assert [s["title"] for s in thread_for(conn, second)] == ["One", "Two"]
    assert thread_for(conn, first)[0]["files_changed"] == ["a.py"]
    assert thread_for(conn, first)[0]["report"] == "did one"
    assert [s["run_id"] for s in thread_for(conn, fourth)] == [second, third, fourth]   # at most 3
    assert thread_for(conn, third)[-1]["model"] == "gpt-a"


class GcodeAgent(FakeAgent):
    """Makes a large text file of a kind the hub keeps out of diffs."""

    def run(self, brief, workdir):
        result = super().run(brief, workdir)
        (workdir / "part.gcode").write_text("G1 X1 Y1\n" * 5000, encoding="utf-8")
        return result


def test_generated_machine_files_are_committed_but_not_shown_in_the_diff(conn, settings, folder):
    run_id = new_run(conn)

    execute_run(settings.db_path, run_id, GcodeAgent(), "the brief", folder)

    run = get_run(conn, run_id)
    assert "part.gcode" in json.loads(run["files_changed"])
    assert "Binary files /dev/null and b/part.gcode differ" in run["diff"]
    assert "G1 X1 Y1" not in run["diff"]
    assert "+hello" in run["diff"]                          # ordinary text still shows
    assert git(folder, "show", "HEAD:part.gcode").startswith("G1 X1 Y1")


def test_each_run_rewrites_state_md_recent_runs_without_counting_it(conn, settings, folder):
    (folder / "STATE.md").unlink()                      # an older project: it gets one now
    first = new_run(conn, "Say hello")
    execute_run(settings.db_path, first, FakeAgent(), "the brief", folder)
    second = new_run(conn, "Say it again")
    execute_run(settings.db_path, second, FakeAgent(exit_code=2), "the brief", folder)

    text = (folder / "STATE.md").read_text(encoding="utf-8")
    assert text.endswith("## Recent runs\n- #2 Say it again: fake, failed\n"
                         "- #1 Say hello: fake, done; src/hello.txt\n")
    assert json.loads(get_run(conn, first)["files_changed"]) == ["src/hello.txt"]
    assert git(folder, "status", "--porcelain") == ""   # in the run's commit


def test_a_huge_diff_is_cut_and_says_where_the_rest_is(conn, settings, folder, monkeypatch):
    """RV13: the page and the database keep the start; git has all of it."""
    monkeypatch.setattr(runs, "DIFF_LIMIT", 120)
    run_id = new_run(conn, "Big")
    execute_run(settings.db_path, run_id, FakeAgent(), "b", folder)
    run = get_run(conn, run_id)
    assert "Agent Hub cut this diff here" in run["diff"] and f'"hub: run {run_id} - ..."' in run["diff"]
    assert run["diff"].index("\n\n[Agent Hub") < 121 and json.loads(run["files_changed"])
    assert runs._cut_diff("x" * 120, 1) == "x" * 120
    assert runs._cut_diff("x" * 121, 1).startswith("x" * 120 + "\n[Agent Hub")


def test_a_huge_diff_stays_whole_when_git_could_not_keep_it(conn, settings, folder, monkeypatch):
    monkeypatch.setattr(runs, "DIFF_LIMIT", 120)
    real = runs._commit

    def refuse(git, where, message):
        if message.startswith("hub: run "):
            raise runs.RunError("no commit")
        return real(git, where, message)
    monkeypatch.setattr(runs, "_commit", refuse)
    run_id = new_run(conn, "Big")
    execute_run(settings.db_path, run_id, FakeAgent(), "b", folder)
    run = get_run(conn, run_id)
    assert run["exit_code"] == EXIT_HUB_ERROR and len(run["diff"]) > 120 and "cut this diff" not in run["diff"]
