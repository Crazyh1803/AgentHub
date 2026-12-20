"""The desktop window's start-up decisions (no window is opened here)."""

import json
import socket
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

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


def test_a_broken_local_settings_file_is_named_at_start(monkeypatch, tmp_path):
    from app import settings as app_settings
    (tmp_path / "settings.yaml").write_text("projects_root: p\ndb_path: d\ndefault_theme: comfy\n", encoding="utf-8")
    (tmp_path / "settings.local.yaml").write_text("hub_url: [unclosed\n", encoding="utf-8")
    monkeypatch.setattr(app_settings.load_settings, "__defaults__", (tmp_path / "settings.yaml", tmp_path))
    monkeypatch.setenv(desktop.instance.DESKTOP_ENV, "")      # main() sets it; put it back afterwards
    monkeypatch.setattr(desktop, "set_app_user_model_id", lambda: None)
    monkeypatch.setattr(desktop, "make_room", lambda *args: pytest.fail("went on with broken settings"))
    told = []
    monkeypatch.setattr(desktop, "tell", told.append)
    assert desktop.run() == 1
    assert "settings.local.yaml can't be read" in told[0] and "start the hub again" in told[0]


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


def test_icon_path_resolves_repo_ico_and_returns_none_when_missing(tmp_path):
    found = desktop.icon_path()
    assert found is not None
    assert found.is_file()
    assert found.parts[-3:] == ("web", "icons", "agent-hub.ico")

    assert desktop.icon_path(tmp_path) is None
    (tmp_path / "web" / "icons" / "agent-hub.ico").mkdir(parents=True)
    assert desktop.icon_path(tmp_path) is None


def test_set_app_user_model_id_sets_id_on_windows_and_is_defensive(monkeypatch):
    calls = []

    class FakeShell32:
        def __init__(self, result=0, error=None):
            self.result = result
            self.error = error

        def SetCurrentProcessExplicitAppUserModelID(self, app_id):
            calls.append(app_id)
            if self.error is not None:
                raise self.error
            return self.result

    monkeypatch.setattr(desktop.sys, "platform", "win32")
    assert desktop.set_app_user_model_id(shell32=FakeShell32(0)) is True
    assert calls == [desktop.APP_ID]

    assert desktop.set_app_user_model_id("Custom.Id", shell32=FakeShell32(1)) is False
    assert desktop.set_app_user_model_id(shell32=FakeShell32(error=OSError("boom"))) is False

    monkeypatch.setattr(desktop.sys, "platform", "linux")
    calls.clear()
    assert desktop.set_app_user_model_id(shell32=FakeShell32(0)) is False
    assert calls == []


class _FakeIntPtr:
    def __init__(self, value: int):
        self._value = value

    def ToInt64(self) -> int:
        return self._value


class _FakeUser32:
    def __init__(self, *, handles=(101, 202), load_error=None, send_error=None):
        self._handles = iter(handles)
        self.load_error = load_error
        self.send_error = send_error
        self.loads = []
        self.messages = []
        self.destroyed = []

    def GetSystemMetrics(self, index):
        return {
            desktop.SM_CXSMICON: 24,
            desktop.SM_CYSMICON: 24,
            desktop.SM_CXICON: 48,
            desktop.SM_CYICON: 48,
        }[index]

    def LoadImageW(self, hinst, name, image_type, cx, cy, flags):
        self.loads.append((hinst, name, image_type, cx, cy, flags))
        if self.load_error is not None:
            raise self.load_error
        return next(self._handles)

    def SendMessageW(self, hwnd, msg, wparam, lparam):
        self.messages.append((hwnd, msg, wparam, lparam))
        if self.send_error is not None:
            raise self.send_error
        return 0

    def DestroyIcon(self, handle):
        self.destroyed.append(handle)
        return 1


def test_apply_window_icon_sets_winforms_and_win32_icons(monkeypatch, tmp_path):
    ico = tmp_path / "agent-hub.ico"
    ico.write_bytes(b"\x00\x00\x01\x00")
    invoked = []

    class FakeForm:
        Icon = None
        InvokeRequired = True
        IsDisposed = False
        Handle = _FakeIntPtr(0x1234)

        def Invoke(self, fn):
            invoked.append(True)
            fn()

    window = types.SimpleNamespace(native=FakeForm())
    user32 = _FakeUser32(handles=(7001, 7002))
    handles = []
    monkeypatch.setattr(desktop, "_icon_handles", handles)
    monkeypatch.setattr(desktop.sys, "platform", "win32")

    assert desktop.apply_window_icon(
        window, ico, user32=user32, icon_factory=lambda p: ("form-icon", p)
    ) is True
    assert window.native.Icon == ("form-icon", str(ico))
    assert len(invoked) == 2            # marshaled Form.Icon and Handle reads
    assert user32.loads == [
        (None, str(ico), desktop.IMAGE_ICON, 24, 24, desktop.LR_LOADFROMFILE),
        (None, str(ico), desktop.IMAGE_ICON, 48, 48, desktop.LR_LOADFROMFILE),
    ]
    assert user32.messages == [
        (0x1234, desktop.WM_SETICON, desktop.ICON_SMALL, 7001),
        (0x1234, desktop.WM_SETICON, desktop.ICON_BIG, 7002),
    ]
    assert handles == [7001, 7002]


def test_apply_window_icon_is_defensive_on_errors_missing_file_and_non_windows(monkeypatch, tmp_path):
    ico = tmp_path / "agent-hub.ico"
    ico.write_bytes(b"\x00\x00\x01\x00")
    missing = tmp_path / "missing.ico"
    handles = []
    monkeypatch.setattr(desktop, "_icon_handles", handles)

    # Non-Windows is a no-op.
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    user32 = _FakeUser32()
    assert desktop.apply_window_icon(types.SimpleNamespace(native=99), ico, user32=user32) is False
    assert user32.loads == []

    # Missing file on Windows does not touch Win32.
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    assert desktop.apply_window_icon(types.SimpleNamespace(native=99), missing, user32=user32) is False
    assert user32.loads == []

    # Missing native window handle returns False without raising.
    assert desktop.apply_window_icon(types.SimpleNamespace(native=None), ico, user32=user32) is False

    # LoadImageW raising or returning 0 does not raise.
    assert desktop.apply_window_icon(
        types.SimpleNamespace(native=99), ico, user32=_FakeUser32(load_error=OSError("fail"))
    ) is False
    assert desktop.apply_window_icon(
        types.SimpleNamespace(native=99), ico, user32=_FakeUser32(handles=(0, 0))
    ) is False

    # SendMessageW failure destroys the loaded icon handles and does not retain them.
    failing_send = _FakeUser32(handles=(301, 302), send_error=OSError("bad hwnd"))
    assert desktop.apply_window_icon(types.SimpleNamespace(native=99), ico, user32=failing_send) is False
    assert failing_send.destroyed == [301, 302]
    assert handles == []

    # Disposed WinForms control disposes the created Icon object instead of assigning it.
    disposed = []

    class FakeIcon:
        def Dispose(self):
            disposed.append(True)

    disposed_form = types.SimpleNamespace(Icon=None, IsDisposed=True, Handle=_FakeIntPtr(99))
    assert desktop.apply_window_icon(
        types.SimpleNamespace(native=disposed_form), ico,
        user32=_FakeUser32(handles=(0, 0)), icon_factory=lambda _p: FakeIcon(),
    ) is False
    assert disposed == [True]
    assert disposed_form.Icon is None


def test_start_kwargs_passes_icon_only_on_non_windows_when_supported(monkeypatch, tmp_path):
    ico = tmp_path / "agent-hub.ico"

    def with_icon(private_mode=True, storage_path=None, icon=None):
        pass

    def without_icon(private_mode=True, storage_path=None):
        pass

    def with_varargs(**kwargs):
        pass

    monkeypatch.setattr(desktop.sys, "platform", "linux")
    assert desktop._start_kwargs(tmp_path, ico, with_icon)["icon"] == str(ico)
    assert desktop._start_kwargs(tmp_path, ico, with_varargs)["icon"] == str(ico)
    assert "icon" not in desktop._start_kwargs(tmp_path, ico, without_icon)
    assert "icon" not in desktop._start_kwargs(tmp_path, None, with_icon)

    monkeypatch.setattr(desktop.sys, "platform", "win32")
    assert "icon" not in desktop._start_kwargs(tmp_path, ico, with_icon)


def test_main_sets_app_id_before_window_and_hooks_icon(monkeypatch, tmp_path):
    ico = tmp_path / "agent-hub.ico"
    ico.write_bytes(b"\x00\x00\x01\x00")
    order = []

    class FakeEvent:
        def __init__(self):
            self.handlers = []

        def __iadd__(self, fn):
            self.handlers.append(fn)
            return self

    class FakeWindow:
        def __init__(self):
            self.events = types.SimpleNamespace(shown=FakeEvent(), closing=FakeEvent())

        def destroy(self):
            pass

    created = []
    started = []

    def fake_create_window(*args, **kwargs):
        order.append("create_window")
        assert kwargs.get("text_select") is True     # output text can be selected and copied
        win = FakeWindow()
        created.append(win)
        return win

    def fake_start(private_mode=True, storage_path=None, icon=None):
        order.append("start")
        started.append({"private_mode": private_mode, "storage_path": storage_path, "icon": icon})
        for handler in created[0].events.shown.handlers:
            handler()

    fake_webview = types.SimpleNamespace(create_window=fake_create_window, start=fake_start)

    class FakeServer:
        def __init__(self, config):
            self.started = False
            self.should_exit = False

        def run(self, sockets=None):
            self.started = True

    fake_uvicorn = types.SimpleNamespace(Config=lambda *a, **k: None, Server=FakeServer)
    fake_settings = types.SimpleNamespace(db_path=tmp_path / "hub.db")

    monkeypatch.setenv(desktop.instance.DESKTOP_ENV, "")
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    monkeypatch.setattr(desktop, "PORT_TEXT", "8123")
    monkeypatch.setattr(desktop, "icon_path", lambda: ico)
    monkeypatch.setattr(desktop, "set_app_user_model_id", lambda: order.append("app_id") or True)
    monkeypatch.setattr(desktop, "apply_window_icon",
                        lambda win, path: order.append(("apply_icon", path)) or True)
    monkeypatch.setattr(desktop, "make_room", lambda *a, **k: True)
    monkeypatch.setattr(desktop, "reserve_within", lambda *a, **k: object())
    monkeypatch.setattr(desktop, "_log_to_file", lambda _d: None)
    monkeypatch.setattr(desktop, "end_children_with_hub", lambda: True)
    monkeypatch.setattr(desktop, "_browser_outside_job", lambda: None)
    monkeypatch.setattr(desktop.instance, "set_quit", lambda _fn: None)
    monkeypatch.setitem(desktop.sys.modules, "webview", fake_webview)
    monkeypatch.setitem(desktop.sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setattr("app.settings.load_settings", lambda: fake_settings)
    monkeypatch.setitem(desktop.sys.modules, "app.main", types.SimpleNamespace(app=object()))

    assert desktop.main() == 0
    assert order == ["app_id", "create_window", "start", ("apply_icon", ico)]
    assert started[0]["icon"] is None
