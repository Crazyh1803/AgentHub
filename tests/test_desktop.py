"""The desktop window's start-up decisions (no window is opened here)."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from app import desktop

CRLF = bytes([13, 10])

HUB = {"app": "agent-hub", "pid": 42, "started": "2026-12-06T10:42:00",
       "mode": "browser", "code": "main (abc1234)", "busy": False}


class Dialogs:
    def __init__(self, answer=True):
        self.answer = answer
        self.asked, self.told = [], []

    def ask(self, text):
        self.asked.append(text)
        return self.answer

    def tell(self, text):
        self.told.append(text)


def make_room(found, dialogs, quit_status=202, freed=True, quits=None):
    quits = [] if quits is None else quits

    def ask_quit(host, port, pid):
        quits.append((port, pid))
        return quit_status

    return desktop.make_room("127.0.0.1", 8000, dialogs.ask, dialogs.tell,
                             probe=lambda h, p: found, ask_quit=ask_quit,
                             wait_until_free=lambda h, p: freed)


def test_a_free_port_starts_without_asking():
    dialogs = Dialogs()
    assert make_room(None, dialogs)
    assert dialogs.asked == [] and dialogs.told == []


def test_another_hub_is_stopped_when_dan_says_yes():
    dialogs, quits = Dialogs(answer=True), []
    assert make_room(HUB, dialogs, quits=quits)
    assert "main (abc1234)" in dialogs.asked[0] and "in a browser tab" in dialogs.asked[0]
    assert quits == [(8000, 42)]       # only the hub that was shown


def test_saying_no_leaves_the_other_hub_alone():
    dialogs, quits = Dialogs(answer=False), []
    assert not make_room(HUB, dialogs, quits=quits)
    assert quits == []


def test_a_busy_hub_is_never_stopped():
    dialogs, quits = Dialogs(), []
    assert not make_room(HUB | {"busy": True}, dialogs, quits=quits)
    assert quits == [] and "run is in progress" in dialogs.told[0]


def test_a_run_that_started_meanwhile_is_explained():
    dialogs = Dialogs()
    assert not make_room(HUB, dialogs, quit_status=409)
    assert "run is in progress" in dialogs.told[0]


def test_a_hub_that_does_not_stop_is_explained():
    dialogs = Dialogs()
    assert not make_room(HUB, dialogs, freed=False)
    assert "process 42" in dialogs.told[0]


def test_something_else_on_the_port_is_explained_not_opened():
    dialogs = Dialogs()
    assert not make_room(desktop.OTHER, dialogs)
    assert dialogs.asked == [] and "port 8000" in dialogs.told[0]


class Claim:
    def __init__(self, free=True):
        self.free, self.cancelled = free, False

    def begin(self):
        return self.free

    def cancel(self):
        self.cancelled = True


def test_closing_an_idle_hub_does_not_ask():
    claim, asked = Claim(), []
    assert desktop.confirm_close(lambda: True, ask=lambda *a, **k: asked.append(1),
                                 begin=claim.begin, cancel=claim.cancel)
    assert asked == []


def test_closing_while_working_asks_with_no_as_the_default():
    claim, asked = Claim(), []

    def ask(text, default_no=False):
        asked.append(default_no)
        return False

    assert not desktop.confirm_close(lambda: False, ask=ask, begin=claim.begin, cancel=claim.cancel)
    assert asked == [True] and claim.cancelled     # kept open: runs may start again


def test_closing_during_a_newer_starts_pending_stop_still_asks_if_working():
    claim, asked = Claim(free=False), []

    def ask(text, default_no=False):
        asked.append(True)
        return False

    assert not desktop.confirm_close(lambda: False, ask=ask, begin=claim.begin, cancel=claim.cancel)
    assert asked == [True] and not claim.cancelled      # that stop still owns the flag


def test_a_slow_answer_is_cut_off_at_the_deadline():
    import time as clock

    cut = threading.Event()

    class Slow(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                self.trickle()
            except OSError:
                cut.set()               # the launcher hung up

        def trickle(self):
            self.wfile.write(b"HTTP/1.1 200 OK" + CRLF)
            for _ in range(20):             # headers, a trickle at a time
                clock.sleep(0.3)
                self.wfile.write(b"X-Slow: 1" + CRLF)
                self.wfile.flush()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        started = clock.monotonic()
        assert desktop.probe("127.0.0.1", server.server_port) == desktop.OTHER
        assert clock.monotonic() - started < 4.5
        assert cut.wait(3)              # and the connection was closed, not left open
    finally:
        server.shutdown()


def _serve(body: bytes, status: int = 200, headers: dict | None = None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_probe_tells_a_hub_from_anything_else():
    hub = _serve(json.dumps(HUB).encode())
    old = _serve(b"not found", status=404)     # a hub from before /hub/instance
    moved = _serve(b"", status=302, headers={"Location": f"http://127.0.0.1:{hub.server_port}/hub/instance"})
    huge = _serve(b"x" * (desktop.MAX_ANSWER + 10))
    try:
        assert desktop.probe("127.0.0.1", hub.server_port) == HUB
        assert desktop.probe("127.0.0.1", old.server_port) == desktop.OTHER
        assert desktop.probe("127.0.0.1", moved.server_port) == desktop.OTHER    # never followed
        assert desktop.probe("127.0.0.1", huge.server_port) == desktop.OTHER
    finally:
        for server in (hub, old, moved, huge):
            server.shutdown()


def test_probe_finds_a_free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]       # bound, not listening: nothing answers
        assert desktop.probe("127.0.0.1", port) is None


def test_reserve_takes_the_port_so_a_second_start_cannot():
    first = desktop.reserve("127.0.0.1", 0)
    try:
        port = first.getsockname()[1]
        assert desktop.reserve("127.0.0.1", port) is None
    finally:
        first.close()


def test_reserve_within_waits_for_the_port_to_come_free():
    first = desktop.reserve("127.0.0.1", 0)
    port = first.getsockname()[1]
    threading.Timer(0.3, first.close).start()
    second = desktop.reserve_within("127.0.0.1", port, timeout_s=5)
    assert second is not None
    second.close()


def test_a_failing_idle_check_asks_instead_of_closing():
    claim, asked = Claim(), []

    def broken():
        raise RuntimeError("database is locked")

    def ask(text, default_no=False):
        asked.append(True)
        return False

    assert not desktop.confirm_close(broken, ask=ask, begin=claim.begin, cancel=claim.cancel)
    assert asked == [True] and claim.cancelled


def test_the_log_is_appended_not_wiped(tmp_path, monkeypatch):
    (tmp_path / "hub.log").write_text("the running hub's messages", encoding="utf-8")
    monkeypatch.setattr(desktop.sys, "stdout", None)
    monkeypatch.setattr(desktop.sys, "stderr", None)
    desktop._log_to_file(tmp_path)
    log = desktop.sys.stdout
    log.close()
    assert "the running hub's messages" in (tmp_path / "hub.log").read_text(encoding="utf-8")


def test_a_slow_body_after_the_headers_is_cut_off_too():
    import time as clock
    cut = threading.Event()

    class SlowBody(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                self.send_response(200)
                self.send_header("Connection", "close")     # body runs until the server closes
                self.end_headers()
                for _ in range(20):
                    clock.sleep(0.3)
                    self.wfile.write(b"x")
                    self.wfile.flush()
            except OSError:
                cut.set()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), SlowBody)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        started = clock.monotonic()
        assert desktop.probe("127.0.0.1", server.server_port) == desktop.OTHER
        assert clock.monotonic() - started < 4.5
        assert cut.wait(3)
    finally:
        server.shutdown()


def test_an_unexpected_start_error_is_shown(monkeypatch):
    told = []

    def broken():
        raise ValueError("config/settings.yaml: bad indentation")

    monkeypatch.setattr(desktop, "main", broken)
    monkeypatch.setattr(desktop, "tell", told.append)
    assert desktop.run() == 1
    assert "settings.yaml" in told[0]


def test_the_close_question_says_whether_agents_will_stop(monkeypatch):
    texts = []

    def ask(text, default_no=False):
        texts.append(text)
        return False

    claim = Claim()
    monkeypatch.setattr(desktop, "_job", [])
    desktop.confirm_close(lambda: False, ask=ask, begin=claim.begin, cancel=claim.cancel)
    monkeypatch.setattr(desktop, "_job", ["handle"])
    desktop.confirm_close(lambda: False, ask=ask, begin=claim.begin, cancel=claim.cancel)
    assert "may keep working" in texts[0]
    assert "stays in the project folder" in texts[1]
