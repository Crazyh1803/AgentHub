"""M4c: Restart hub stops the hub and a helper starts it again, only when asked."""

import socket
import subprocess
import sys
import threading
import time
from contextlib import closing

import pytest
from test_hub_project import hub_client, hub_repo  # noqa: F401 (fixtures)

from app import instance, main, restart
from app.routes import hub_settings as hub_settings_routes
from app import core
from app.db import connect


@pytest.fixture
def can_leave_the_job():
    """GitHub's test machines run everything in a process job that nothing
    may leave, so the hub's helper rightly refuses to start there."""
    if sys.platform != "win32":
        return
    try:
        subprocess.run([sys.executable, "-c", ""], creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB, timeout=60)
    except PermissionError:
        pytest.skip("this machine's process job can't be left")


def sleeper(seconds: float) -> subprocess.Popen:
    """A stand-in for the old hub, reaped as soon as it ends (no zombie for
    the helper to wait on, off Windows)."""
    process = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"])
    threading.Thread(target=process.wait, daemon=True).start()
    return process


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def marker_command(path) -> list[str]:
    return [sys.executable, "-c", f"open({str(path)!r}, 'w').write('started')"]


def wait_for(path, timeout_s=30):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.exists() and path.read_text() == "started":
            return True
        time.sleep(0.2)
    return False


@pytest.fixture(autouse=True)
def no_claim_left():
    yield
    instance.release("restart")


def test_the_helper_waits_for_the_old_hub_then_starts_the_new_one(tmp_path):
    old = sleeper(1.5)
    marker = tmp_path / "started.txt"
    log = tmp_path / "restart.log"
    started = time.monotonic()
    code = restart.main([str(old.pid), "127.0.0.1", str(free_port()), str(log), "--", *marker_command(marker)])
    assert code == 0 and time.monotonic() - started >= 1
    assert old.poll() is not None                   # it had ended before the start
    assert wait_for(marker)
    assert "started the hub again" in log.read_text(encoding="utf-8")


def test_an_old_hub_that_never_stops_means_nothing_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(restart, "WAIT_EXIT_S", 1)
    old = sleeper(30)
    marker = tmp_path / "started.txt"
    try:
        code = restart.main([str(old.pid), "127.0.0.1", str(free_port()), str(tmp_path / "log"), "--",
                             *marker_command(marker)])
    finally:
        old.kill()
    assert code == 1 and not marker.exists()
    assert "didn't stop" in (tmp_path / "log").read_text(encoding="utf-8")


def test_a_port_still_in_use_means_nothing_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(restart, "WAIT_PORT_S", 1)
    marker = tmp_path / "started.txt"
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        code = restart.main(["999999", "127.0.0.1", str(port), str(tmp_path / "log"), "--",
                             *marker_command(marker)])
    assert code == 1 and not marker.exists()
    assert "stayed in use" in (tmp_path / "log").read_text(encoding="utf-8")


def test_a_helper_started_from_the_hub_outlives_it_and_restarts(can_leave_the_job, tmp_path):
    old = sleeper(2)
    marker = tmp_path / "started.txt"
    restart.start_helper(old.pid, "127.0.0.1", free_port(), marker_command(marker), tmp_path / "log")
    assert not marker.exists()                      # not before the old one ends
    assert wait_for(marker)


def test_bad_helper_arguments_start_nothing(tmp_path):
    assert restart.main(["x", "127.0.0.1", "1", str(tmp_path / "log"), "--", "a"]) == 2
    assert restart.main(["1", "127.0.0.1", "1", str(tmp_path / "log"), "--"]) == 2


def test_the_command_is_how_the_hub_was_started_and_the_tab_token_is_dropped(monkeypatch):
    assert restart.command()[0] == sys.executable and restart.command()[1:] == sys.orig_argv[1:]
    monkeypatch.setenv("HUB_LAUNCH_ID", "123")
    monkeypatch.setenv("HUB_PORT", "8123")
    env = restart._env()
    assert "HUB_LAUNCH_ID" not in env and env["HUB_PORT"] == "8123"


def press(client):
    return client.post("/hub/restart", headers={"HX-Request": "true"})


class Timers:
    def __init__(self):
        self.started = []

    def __call__(self, delay, fn):
        timers = self

        class Timer:
            def start(self):
                timers.started.append(fn)
        return Timer()


def test_the_button_answers_then_restarts_and_blocks_new_runs(hub_client, monkeypatch):
    timers = Timers()
    monkeypatch.setattr(main.threading, "Timer", timers)
    answer = press(hub_client)
    assert "data-restarting" in answer.text and str(hub_settings_routes.os.getpid()) in answer.text
    assert timers.started == [hub_settings_routes._restart_if_idle] and instance.quitting.is_set()
    assert "already stopping" in press(hub_client).text


def test_the_button_needs_htmx_and_a_quiet_hub(hub_client, monkeypatch):
    assert hub_client.post("/hub/restart").status_code == 403
    monkeypatch.setattr(core, "hub_working", lambda: True)
    assert "Something is running" in press(hub_client).text
    assert not instance.quitting.is_set()           # the claim was given back


def test_restart_starts_the_helper_then_stops(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(core, "idle_after_starts", lambda timeout_s: True)
    monkeypatch.setattr(core, "hub_working", lambda: False)
    monkeypatch.setattr(hub_settings_routes.restart, "start_helper", lambda *a: calls.append(("helper", a[0], a[2])))
    monkeypatch.setattr(main.instance, "request_quit", lambda: calls.append(("quit",)))
    monkeypatch.setenv("HUB_PORT", "8123")
    assert instance.claim("restart")
    hub_settings_routes._restart_if_idle()
    assert calls == [("helper", hub_settings_routes.os.getpid(), 8123), ("quit",)]
    assert instance.quitting.is_set()               # stays stopping


def test_a_helper_that_cannot_start_means_no_stop(monkeypatch):
    calls = []

    def broken(*args):
        raise OSError("no python")

    monkeypatch.setattr(core, "idle_after_starts", lambda timeout_s: True)
    monkeypatch.setattr(core, "hub_working", lambda: False)
    monkeypatch.setattr(hub_settings_routes.restart, "start_helper", broken)
    monkeypatch.setattr(main.instance, "request_quit", lambda: calls.append("quit"))
    assert instance.claim("restart")
    hub_settings_routes._restart_if_idle()
    assert calls == [] and not instance.quitting.is_set()


def test_the_panel_offers_restart_only_when_the_branch_moved_on(hub_client, settings, monkeypatch):
    with closing(connect(settings.db_path)) as conn:
        uid = conn.execute("SELECT uid FROM projects WHERE type = 'hub'").fetchone()[0]
    now = hub_settings_routes.hub_merge.short_head(main.hub_project.HUB_ROOT)
    monkeypatch.setattr(main.instance, "code_version", lambda: f"main ({now})")
    assert "Restart the hub</button>" not in hub_client.get(f"/projects/{uid}/hub-merge").text
    monkeypatch.setattr(main.instance, "code_version", lambda: "main (0000000)")
    page = hub_client.get(f"/projects/{uid}/hub-merge").text
    assert "Restart the hub</button>" in page and "still running its old code" in page


def test_a_helper_that_never_gets_ready_stops_nothing(can_leave_the_job, tmp_path, monkeypatch):
    monkeypatch.setattr(restart, "ROOT", tmp_path)          # no app/ there: `-m app.restart` fails
    old = sleeper(30)
    try:
        with pytest.raises(OSError, match="didn't start"):
            restart.start_helper(old.pid, "127.0.0.1", free_port(), marker_command(tmp_path / "m"),
                                 tmp_path / "log")
    finally:
        old.kill()
    assert "No module named" in (tmp_path / "log").read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32", reason="the desktop hub's process job is Windows only")
def test_a_helper_outlives_a_hub_in_a_kill_on_close_job(tmp_path):
    marker = tmp_path / "started.txt"
    hub = (
        "import os, sys\n"
        "from app import desktop, restart\n"
        "assert desktop.end_children_with_hub()\n"
        f"restart.start_helper(os.getpid(), '127.0.0.1', {free_port()}, {marker_command(marker)!r}, "
        f"__import__('pathlib').Path({str(tmp_path / 'log')!r}))\n"
    )
    done = subprocess.run([sys.executable, "-c", hub], cwd=restart.ROOT, capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stderr
    assert wait_for(marker)                         # the job closed with the hub; the helper lived on


def test_the_instance_says_when_the_hub_is_stopping(hub_client):
    assert hub_client.get("/hub/instance").json()["stopping"] is False
    assert instance.claim("restart")
    assert hub_client.get("/hub/instance").json()["stopping"] is True


def test_a_refused_restart_answers_beside_the_button(hub_client, settings, monkeypatch):
    with closing(connect(settings.db_path)) as conn:
        uid = conn.execute("SELECT uid FROM projects WHERE type = 'hub'").fetchone()[0]
    monkeypatch.setattr(main.instance, "code_version", lambda: "main (0000000)")
    page = hub_client.get(f"/projects/{uid}/hub-merge").text
    assert 'hx-target="#restart-status"' in page and 'id="restart-status"' in page


def test_a_silent_helper_is_ended_and_the_hub_stops_nothing(can_leave_the_job, tmp_path, monkeypatch):
    fake = tmp_path / "fakeroot"
    (fake / "app").mkdir(parents=True)
    (fake / "app" / "__init__.py").write_text("", encoding="utf-8")
    (fake / "app" / "restart.py").write_text("import time\ntime.sleep(120)\n", encoding="utf-8")
    monkeypatch.setattr(restart, "ROOT", fake)       # `-m app.restart` is this silent one
    monkeypatch.setattr(restart, "READY_S", 2)
    started = time.monotonic()
    with pytest.raises(OSError, match="didn't start"):
        restart.start_helper(hub_settings_routes.os.getpid(), "127.0.0.1", free_port(), ["x"], tmp_path / "log")
    assert time.monotonic() - started < 20


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process access")
def test_windows_system_process_may_not_be_watched():
    try:
        held = restart.watch(4)
    except OSError as exc:
        assert "refused" in str(exc)
        return
    restart.wait_for_exit(held, 0)      # lets go of it
    pytest.skip("this account may watch every process")     # GitHub's test machines


def test_a_hub_it_may_not_watch_means_no_ready_and_no_start(tmp_path, capsys, monkeypatch):
    def refuse(pid):
        raise OSError("Windows refused")
    monkeypatch.setattr(restart, "watch", refuse)
    marker = tmp_path / "started.txt"
    code = restart.main(["4", "127.0.0.1", str(free_port()), str(tmp_path / "log"), "--",
                         *marker_command(marker)])
    assert code == 1 and not marker.exists()
    assert restart.READY not in capsys.readouterr().out
    assert "can't watch" in (tmp_path / "log").read_text(encoding="utf-8")


def test_a_process_id_that_does_not_exist_is_gone():
    assert restart.watch(999_999_99) is None
    assert restart.wait_for_exit(None, 0)


def test_the_new_hub_writes_to_the_log_even_from_pythonw(tmp_path):
    exe = main.Path(sys.executable)
    windowless = exe.parent / "pythonw.exe"
    python = str(windowless if windowless.is_file() else exe)
    log = tmp_path / "log"
    restart.launch([python, "-c", "import sys; print('hub says hi'); sys.stdout.flush()"], log).wait(30)
    assert "hub says hi" in log.read_text(encoding="utf-8")


def test_a_restart_after_an_update_needs_the_checkout_still_on_that_update(hub_client, monkeypatch):
    calls = []
    monkeypatch.setattr(main.instance, "claim", lambda what: calls.append(what) or False)
    answer = hub_client.post("/hub/restart", data={"expect": "0" * 40}, headers={"HX-Request": "true"}).text
    assert "didn't restart" in answer and calls == []
