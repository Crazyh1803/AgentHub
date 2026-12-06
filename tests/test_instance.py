"""Who is running on the port, and stopping it for a newer start."""

from app import instance, main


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
    assert client.post("/hub/quit").status_code == 403
    assert stopped == []


def test_quit_is_refused_during_a_run(client, monkeypatch):
    monkeypatch.setattr(main, "_run_in_progress", lambda: True)
    response = client.post("/hub/quit", headers={instance.QUIT_HEADER: "1"})
    assert response.status_code == 409


def test_quit_answers_then_stops(client, monkeypatch):
    stopped = []
    monkeypatch.setattr(instance, "_quit", lambda: stopped.append(True))

    class Now:      # run the delayed stop at once
        def __init__(self, delay, stop):
            self.stop = stop

        def start(self):
            self.stop()

    monkeypatch.setattr(main.threading, "Timer", Now)
    response = client.post("/hub/quit", headers={instance.QUIT_HEADER: "1"})
    assert response.status_code == 202
    assert stopped == [True]
