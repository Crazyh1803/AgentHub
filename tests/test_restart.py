"""M4c: Restart hub stops the hub and a helper starts it again, only when asked."""

import socket
import subprocess
import sys
import time
from contextlib import closing

import pytest
from test_hub_project import hub_client, hub_repo  # noqa: F401 (fixtures)

from app import instance, main, restart
from app.db import connect


def sleeper(seconds: float) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"])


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


def test_a_helper_started_from_the_hub_outlives_it_and_restarts(tmp_path):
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
    assert "data-restarting" in answer.text and str(main.os.getpid()) in answer.text
    assert timers.started == [main._restart_if_idle] and instance.quitting.is_set()
    assert "already stopping" in press(hub_client).text


def test_the_button_needs_htmx_and_a_quiet_hub(hub_client, monkeypatch):
    assert hub_client.post("/hub/restart").status_code == 403
    monkeypatch.setattr(main, "_hub_working", lambda: True)
    assert "Something is running" in press(hub_client).text
    assert not instance.quitting.is_set()           # the claim was given back


def test_restart_starts_the_helper_then_stops(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(main, "idle_after_starts", lambda timeout_s: True)
    monkeypatch.setattr(main, "_hub_working", lambda: False)
    monkeypatch.setattr(main.restart, "start_helper", lambda *a: calls.append(("helper", a[0], a[2])))
    monkeypatch.setattr(main.instance, "request_quit", lambda: calls.append(("quit",)))
    monkeypatch.setenv("HUB_PORT", "8123")
    assert instance.claim("restart")
    main._restart_if_idle()
    assert calls == [("helper", main.os.getpid(), 8123), ("quit",)]
    assert instance.quitting.is_set()               # stays stopping


def test_a_helper_that_cannot_start_means_no_stop(monkeypatch):
    calls = []

    def broken(*args):
        raise OSError("no python")

    monkeypatch.setattr(main, "idle_after_starts", lambda timeout_s: True)
    monkeypatch.setattr(main, "_hub_working", lambda: False)
    monkeypatch.setattr(main.restart, "start_helper", broken)
    monkeypatch.setattr(main.instance, "request_quit", lambda: calls.append("quit"))
    assert instance.claim("restart")
    main._restart_if_idle()
    assert calls == [] and not instance.quitting.is_set()


def test_the_panel_offers_restart_only_when_the_branch_moved_on(hub_client, settings, monkeypatch):
    with closing(connect(settings.db_path)) as conn:
        uid = conn.execute("SELECT uid FROM projects WHERE type = 'hub'").fetchone()[0]
    now = main.hub_merge.short_head(main.hub_project.HUB_ROOT)
    monkeypatch.setattr(main.instance, "code_version", lambda: f"main ({now})")
    assert "Restart hub</button>" not in hub_client.get(f"/projects/{uid}/hub-merge").text
    monkeypatch.setattr(main.instance, "code_version", lambda: "main (0000000)")
    page = hub_client.get(f"/projects/{uid}/hub-merge").text
    assert "Restart hub</button>" in page and "main (0000000)" in page and now in page
