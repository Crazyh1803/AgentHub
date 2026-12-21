"""Who is running on the port, and stopping it for a newer start."""

import os
import threading
import time
from contextlib import closing

import pytest

from app import autoclose, instance, main
from app.routes import planning as planning_routes
from app import core
from app.db import connect

QUIT = "http://127.0.0.1/hub/quit"          # a loopback Host, as the launcher sends
MINE = {instance.QUIT_HEADER: str(os.getpid())}


def test_the_hub_says_who_it_is(client, monkeypatch):
    monkeypatch.setattr(instance, "code_version", lambda: "main (abc1234)")
    found = client.get("/hub/instance").json()
    assert found["app"] == instance.APP_NAME
    assert found["code"] == "main (abc1234)"
    assert found["mode"] == "browser" and found["busy"] is False


def test_a_git_action_or_removal_counts_as_busy(client, monkeypatch):
    """A git push or a project removal holds a claim, not a run: the hub
    still says it's busy, so a quit or an auto-close waits for it."""
    monkeypatch.setattr(core, "claimed", {7})
    assert client.get("/hub/instance").json()["busy"] is True
    assert client.post(QUIT, headers=MINE).status_code == 409
    assert not instance.quitting.is_set()


def test_the_desktop_mode_is_reported_and_the_settings_page_says_the_window_stops_it(client, monkeypatch):
    monkeypatch.setenv(instance.DESKTOP_ENV, "1")
    assert client.get("/hub/instance").json()["mode"] == "desktop"
    page = client.get("/settings").text
    assert "The hub stops when you close its window." in page
    assert "/settings/close-with-browser" not in page


def test_quit_needs_the_hub_header(client, monkeypatch):
    stopped = []
    monkeypatch.setattr(instance, "_quit", lambda: stopped.append(True))
    assert client.post(QUIT).status_code == 403
    assert client.post(QUIT, headers={instance.QUIT_HEADER: "1"}).status_code == 403   # another pid
    assert client.post("/hub/quit", headers=MINE).status_code == 403      # Host: testserver
    assert stopped == []


def test_quit_is_refused_during_a_run(client, monkeypatch):
    monkeypatch.setattr(core, "runs_going", lambda: True)
    response = client.post(QUIT, headers=MINE)
    assert response.status_code == 409 and not instance.quitting.is_set()


@pytest.fixture
def delayed(monkeypatch):
    """Holds the delayed stop so a test can fire it after the answer."""
    held = []

    class Timer:
        def __init__(self, delay, stop):
            self.stop = stop

        def start(self):
            held.append(self.stop)

    monkeypatch.setattr(main.threading, "Timer", Timer)
    yield held
    instance._claims.clear()
    instance.quitting.clear()


def test_quit_answers_first_then_stops(client, monkeypatch, delayed):
    stopped = []
    monkeypatch.setattr(instance, "_quit", lambda: stopped.append(True))
    response = client.post(QUIT, headers=MINE)
    assert response.status_code == 202 and stopped == []     # answered, not yet stopped
    delayed[0]()
    assert stopped == [True]


def test_no_run_starts_once_a_quit_is_accepted(client, delayed):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post(QUIT, headers=MINE)
    with closing(connect(core.settings.db_path)) as conn:
        assert core.busy(conn, 1)


def test_a_run_let_in_just_before_the_quit_keeps_the_hub_up(client, monkeypatch, delayed):
    stopped = []
    monkeypatch.setattr(instance, "_quit", lambda: stopped.append(True))
    client.post(QUIT, headers=MINE)
    monkeypatch.setattr(core, "runs_going", lambda: True)
    delayed[0]()
    assert stopped == [] and not instance.quitting.is_set()


def test_a_second_quit_leaves_the_first_in_charge(client, monkeypatch, delayed):
    monkeypatch.setattr(core, "runs_going", lambda: False)
    assert client.post(QUIT, headers=MINE).status_code == 202
    assert client.post(QUIT, headers=MINE).status_code == 202
    assert len(delayed) == 1 and instance.quitting.is_set()


def test_the_count_waits_for_a_real_post_in_flight():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    entered, release = threading.Event(), threading.Event()
    app = FastAPI()
    app.add_middleware(instance.CountPosts)

    @app.post("/start")
    def start():
        entered.set()
        release.wait(5)
        return {}

    test = TestClient(app)
    sender = threading.Thread(target=lambda: test.post("/start"))
    sender.start()
    try:
        assert entered.wait(5)
        assert not instance.wait_for_posts(timeout_s=0.3)      # still in flight
    finally:
        release.set()
        sender.join()
    assert instance.wait_for_posts(timeout_s=2)


def test_the_quit_rechecks_after_the_posts_in_flight(client, monkeypatch, delayed):
    stopped, order = [], []
    monkeypatch.setattr(instance, "_quit", lambda: stopped.append(True))
    client.post(QUIT, headers=MINE)
    monkeypatch.setattr(instance, "wait_for_posts", lambda timeout_s: order.append("waited") or True)
    monkeypatch.setattr(core, "runs_going", lambda: order.append("looked") or True)
    delayed[0]()
    assert order == ["waited", "looked"]       # the run its POST registered is seen
    assert stopped == [] and not instance.quitting.is_set()


def test_a_plan_does_not_start_once_a_quit_is_accepted(client, delayed):
    client.post(QUIT, headers=MINE)
    project = {"id": 1, "path": "."}
    assert planning_routes._start_plan(None, project, 1, {"steps": []}) == "Agent Hub is stopping."


def test_a_failed_stop_lets_runs_start_again(client, monkeypatch, delayed):
    client.post(QUIT, headers=MINE)

    def broken():
        raise RuntimeError("database locked")

    monkeypatch.setattr(core, "runs_going", broken)
    delayed[0]()
    assert not instance.quitting.is_set()


def test_a_second_hub_cannot_take_the_same_database(tmp_path):
    db = tmp_path / "hub.db"
    instance.lock_database(db)
    held = instance._held.pop()
    try:
        with pytest.raises(instance.DatabaseInUse):
            instance.lock_database(db)
    finally:
        held.close()
    instance.lock_database(db)          # free again once the first hub is gone
    instance._held.pop().close()


def test_runs_stay_blocked_until_every_claim_is_released():
    try:
        assert instance.begin_quit() and instance.claim("window")
        instance.cancel_quit()                  # the newer start's stop gave up...
        assert instance.quitting.is_set()       # ...but the window is still deciding
        instance.release("window")
        assert not instance.quitting.is_set()
    finally:
        instance._claims.clear()
        instance.quitting.clear()


def test_auto_close_waits_for_a_post_in_flight_and_keeps_the_hub_up(client, monkeypatch):
    """The real wiring: a POST already past its busy check when the last page
    closes registers its work while auto-close holds the gate; no stop."""
    presence = autoclose.Presence(grace_s=0)
    presence.opened()
    presence.closed()
    monkeypatch.setattr(core, "presence", presence)
    monkeypatch.setattr(core, "claimed", set())
    stopped = threading.Event()
    monkeypatch.setattr(instance, "_quit", stopped.set)
    with instance._posts:
        instance._in_flight[0] += 1             # the POST, in flight
    thread = main.watch_browser(interval_s=0.01)
    try:
        try:
            assert _wait_until(instance.quitting.is_set)    # auto-close holds the gate...
            core.claimed.add(7)                # ...and the POST claims its project
        finally:
            with instance._posts:
                instance._in_flight[0] -= 1
                instance._posts.notify_all()
        assert _wait_until(lambda: not instance.quitting.is_set())   # the gate reopens
        assert not stopped.wait(0.2)            # the hub keeps running
        core.claimed.discard(7)                # the Git action ends: now it stops
        assert stopped.wait(2)
        thread.join(2)
    finally:
        presence.opened()       # a failed test leaves no watcher that could stop pytest
        instance.release("autoclose")


def test_a_ctrl_c_that_was_not_sent_can_be_sent_again(monkeypatch):
    monkeypatch.setattr(instance, "_interrupted", threading.Event())

    def fail(sig):
        raise OSError("no signal")

    monkeypatch.setattr(instance.signal, "raise_signal", fail)
    with pytest.raises(OSError):
        instance._interrupt()
    sent = []
    monkeypatch.setattr(instance.signal, "raise_signal", sent.append)
    instance._interrupt()
    assert len(sent) == 1


def _wait_until(check, timeout_s: float = 2.0) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.005)
    return False


def test_the_browser_hub_sends_ctrl_c_only_once(monkeypatch):
    sent = []
    monkeypatch.setattr(instance, "_interrupted", threading.Event())
    monkeypatch.setattr(instance.signal, "raise_signal", sent.append)
    instance._interrupt()
    instance._interrupt()
    assert len(sent) == 1
