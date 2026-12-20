"""RV7: Stop on a run. Real programs, so the tests see them really end."""

import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from app import crumbs, db, fixretry, heavy_lock, hub_report, limits, main, pipeline, plans, state, stopping, tokens
from app.adapters import base
from app.adapters.base import Adapter
from app.heavy_lock import pid_alive
from app.phone import notify
from app.stopping import EXIT_STOPPED
from app.tools.base import Tool
from app.tools.comfyui import ComfyUI

# Writes a file, starts a child of its own, says both pids, then works for a minute.
WORK = (
    "import os, pathlib, subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "pathlib.Path('half.txt').write_text('half done')\n"
    "pathlib.Path('pids.tmp').write_text(f'{os.getpid()} {child.pid}')\n"
    "os.replace('pids.tmp', 'pids.txt')\n"
    "print('working', flush=True)\n"
    "time.sleep(60)\n"
)


class Worker(Adapter):
    name = "codex"
    executable = sys.executable
    run_args = ["-c", WORK]

    def available(self):
        return True


def wait_until(done, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if done():
            return
        time.sleep(0.05)
    raise AssertionError("it never happened")


@pytest.fixture
def run_ids():
    """Run numbers for the tests without a database: never a real run's."""
    return iter(range(900_001, 900_100))


def in_thread(job, *args):
    out = []
    thread = threading.Thread(target=lambda: out.append(job(*args)), daemon=True)
    thread.start()
    return thread, out


def test_a_stop_ends_the_program_and_everything_it_started(tmp_path, run_ids):
    run_id = next(run_ids)

    def job():
        with stopping.doing(run_id):
            return Worker().run("", tmp_path)

    thread, out = in_thread(job)
    wait_until((tmp_path / "pids.txt").exists)
    pids = [int(pid) for pid in (tmp_path / "pids.txt").read_text().split()]
    assert all(pid_alive(pid) for pid in pids)
    stopping.ask(run_id)
    thread.join(10)
    assert out[0].exit_code == EXIT_STOPPED and out[0].stdout.strip() == "working"
    assert out[0].stderr.startswith("Stopped: the hub stopped")
    wait_until(lambda: not any(pid_alive(pid) for pid in pids), 5)


def test_a_stop_is_for_one_run_only(tmp_path, run_ids):
    stopping.ask(next(run_ids))
    with stopping.doing(next(run_ids)):
        assert not stopping.asked()
        assert base.run_command("x", sys.executable, ["-c", "print(1)"], tmp_path, 30).exit_code == 0
    assert not stopping.asked()


def test_a_tool_with_several_programs_starts_no_more_of_them(tmp_path, run_ids):
    run_id = next(run_ids)
    stopping.ask(run_id)

    class Two(Tool):
        name, executable = "two", sys.executable

        def commands(self, params, workdir):
            return [["-c", "open('one.txt', 'w')"], ["-c", "open('two.txt', 'w')"]]

    with stopping.doing(run_id):
        assert Two().run("", tmp_path).exit_code == EXIT_STOPPED
    assert list(tmp_path.iterdir()) == []


def test_a_run_waiting_for_the_gpu_lock_can_be_stopped(tmp_path, run_ids, monkeypatch):
    monkeypatch.setattr(heavy_lock, "POLL_S", 0.01)
    config = heavy_lock.LockConfig(lock_dir=tmp_path / "lock")
    (config.lock_dir / "heavy.lockdir").mkdir(parents=True)
    run_id = next(run_ids)
    stopping.ask(run_id)
    runner = SimpleNamespace(name="comfyui", heavy_job="comfy", run=lambda *a: pytest.fail("it ran"))
    with stopping.doing(run_id):
        result = heavy_lock.run_with_lock(runner, "", tmp_path, config)
    assert result.exit_code == EXIT_STOPPED and "waiting for the local GPU lock" in result.stderr
    assert (config.lock_dir / "heavy.lockdir").exists()         # the other job's


@pytest.mark.parametrize("running, interrupted", [("mine", True), ("another", False)])
def test_a_comfyui_job_is_cancelled_and_no_other_one(monkeypatch, running, interrupted):
    comfy, sent = ComfyUI(), []
    monkeypatch.setattr(comfy, "_open", lambda request: sent.append((request.full_url, request.data)) or b"")
    monkeypatch.setattr(comfy, "_get_json", lambda path: {"queue_running": [[1, running, {}]]})
    assert "cancelled" in comfy._cancel("mine")
    assert sent[0][0].endswith("/queue") and b'"mine"' in sent[0][1]
    assert [url for url, _ in sent if url.endswith("/interrupt")] == (
        [f"{comfy.url}/interrupt"] if interrupted else [])


def test_a_stopped_run_is_nobodys_failure():
    run = {"id": 7, "title": "Jump", "agent": "codex", "exit_code": EXIT_STOPPED, "finished_at": "x",
           "stdout": "usage limit reached", "stderr": "", "files_changed": "[]", "project_name": "Game"}
    assert not limits.hit_limit(EXIT_STOPPED, run["stdout"])
    assert "stopped this run" in fixretry.why_not(run, True, [], 3)
    assert not hub_report.is_hub_side({**run, "stderr": "Hub error: Traceback (most recent call last):"})
    assert "codex, stopped" in state.run_line(run) and "codex, stopped" in crumbs.run_text(run)
    assert "Run 7 was stopped: Jump" in notify.run_message(run, None, "")[1]
    assert "stopped before" in tokens.describe("codex", EXIT_STOPPED, None, None)


# -- through the hub ------------------------------------------------------------

@pytest.fixture
def game(client, settings, monkeypatch):
    """A project whose agent works for a minute unless it is stopped."""
    monkeypatch.setattr(main, "adapters", {"codex": Worker()})
    monkeypatch.setattr(main, "health", {"codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    with db.connect(settings.db_path) as conn:
        uid = conn.execute("SELECT uid FROM projects").fetchone()["uid"]
    return SimpleNamespace(folder=settings.projects_root / "MyGame", uid=uid, client=client)


def row(settings, run_id):
    conn = db.connect(settings.db_path)
    try:
        return conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    finally:
        conn.close()


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=True).stdout


def send(game, title="Work"):
    data = {"title": title, "type": "code", "agent": "codex"}
    return in_thread(lambda: game.client.post("/projects/1/tasks", data=data))[0]


def test_stop_on_the_run_page_keeps_the_changes_as_one_commit(game, settings):
    thread = send(game)
    wait_until((game.folder / "pids.txt").exists)
    (game.folder / ".git" / "index.lock").write_text("")    # as a git command cut off leaves it
    page = game.client.get("/runs/1").text
    assert 'hx-post="/runs/1/stop"' in page and "Stop this run?" in page

    game.client.post("/runs/1/stop", data={"project": "another"})       # a stale page
    assert not stopping.asked(1)
    answer = game.client.post("/runs/1/stop", data={"project": game.uid}).text
    assert "Stopping…" in answer or "Stopped." in answer
    thread.join(20)

    run = row(settings, 1)
    assert run["exit_code"] == EXIT_STOPPED and "half.txt" in run["files_changed"]
    assert git(game.folder, "status", "--porcelain") == ""
    assert "half.txt" in git(game.folder, "show", "--name-only", "--format=%s", "HEAD")
    page = game.client.get("/runs/1").text
    assert "Stopped." in page and 'hx-post="/runs/1/stop"' not in page
    git(game.folder, "revert", "--no-edit", "HEAD")
    assert not (game.folder / "half.txt").exists()


def test_a_run_asked_to_stop_before_it_starts_never_does(game, settings):
    stopping.ask(1)
    send(game).join(20)
    assert row(settings, 1)["exit_code"] == EXIT_STOPPED and not (game.folder / "half.txt").exists()


def test_stopping_a_finished_run_changes_nothing(game, settings):
    stopping.ask(1)
    send(game).join(20)
    stopping._asked.clear()
    assert game.client.post("/runs/1/stop", data={"project": game.uid}).status_code == 200
    assert not stopping.asked(1)


def test_a_stopped_pipeline_step_is_the_last(monkeypatch, tmp_path):
    done = []
    monkeypatch.setattr(pipeline, "execute_run", lambda db_path, run_id, *a: done.append(run_id) or stopping.ask(run_id))
    monkeypatch.setattr(pipeline, "get_run", lambda conn, run_id: {"exit_code": 0})     # it finished just in time
    monkeypatch.setattr(pipeline, "_new_run", lambda *a: pytest.fail("another step started"))
    pipeline.finish(tmp_path / "x.db", 1, tmp_path, "P", [("a", ""), ("b", "")], 900_001, lambda t: t, lambda: None)
    assert done == [900_001]
