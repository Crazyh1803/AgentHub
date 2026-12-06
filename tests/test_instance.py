"""Who is running on the port, and stopping it for a newer start."""

import os
from contextlib import closing

import pytest

from app import instance, main
from app.db import connect

QUIT = "http://127.0.0.1/hub/quit"          # a loopback Host, as the launcher sends
MINE = {instance.QUIT_HEADER: str(os.getpid())}


def test_the_hub_says_who_it_is(client, monkeypatch):
    monkeypatch.setattr(instance, "code_version", lambda: "main (abc1234)")
    found = client.get("/hub/instance").json()
    assert found["app"] == instance.APP_NAME
    assert found["code"] == "main (abc1234)"
    assert found["mode"] == "browser" and found["busy"] is False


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
    monkeypatch.setattr(main, "_run_in_progress", lambda: True)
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
    with closing(connect(main.settings.db_path)) as conn:
        assert main._busy(conn, 1)


def test_a_run_let_in_just_before_the_quit_keeps_the_hub_up(client, monkeypatch, delayed):
    stopped = []
    monkeypatch.setattr(instance, "_quit", lambda: stopped.append(True))
    client.post(QUIT, headers=MINE)
    monkeypatch.setattr(main, "_run_in_progress", lambda: True)
    delayed[0]()
    assert stopped == [] and not instance.quitting.is_set()


def test_the_quit_waits_for_a_run_start_in_flight(client, monkeypatch, delayed):
    stopped = []
    monkeypatch.setattr(instance, "_quit", lambda: stopped.append(True))
    client.post(QUIT, headers=MINE)
    instance._in_flight[0] += 1          # a POST that passed the busy check is still going
    monkeypatch.setattr(instance, "wait_for_posts", lambda timeout_s: instance._in_flight[0] == 0)
    try:
        delayed[0]()
    finally:
        instance._in_flight[0] -= 1
    assert stopped == [] and not instance.quitting.is_set()


def test_a_plan_does_not_start_once_a_quit_is_accepted(client, delayed):
    client.post(QUIT, headers=MINE)
    project = {"id": 1, "path": "."}
    assert main._start_plan(None, project, 1, {"steps": []}) == "Agent Hub is stopping."
