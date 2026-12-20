"""Agent Hub in its own window (pywebview) instead of a browser tab.

The server runs inside this process, so closing the window stops the hub:
there is no "tab closed" message to get lost. Before it starts, it asks
whatever answers on the port who it is (app/instance.py). Another hub is
offered to be stopped, so a second start never opens an old copy by mistake.

Start it with run.bat, or `pythonw -m app.desktop` (`python -m app.desktop`
keeps the server's messages in the console). Deleting this module leaves
the browser hub (run-browser.bat) as it was.
"""

import http.client
import inspect
import json
import os
import socket
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from app import instance

HOST = "127.0.0.1"      # never another interface: the hub has no login
PORT_TEXT = os.environ.get("HUB_PORT", "8000")
TITLE = "Agent Hub"
APP_ID = "AgentHub.Desktop"
ROOT = Path(__file__).resolve().parent.parent
ICON_RELPATH = Path("web") / "icons" / "agent-hub.ico"

LOG_MAX = 2 * 1024 * 1024
OTHER = "other"     # something answers on the port, but not a hub that says who it is


# --- the port: is a hub already there? --------------------------------------

def port_in_use(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


MAX_ANSWER = 64 * 1024


def _call(host: str, port: int, method: str, path: str, headers: dict | None = None,
          timeout_s: float = 5) -> tuple[int, bytes]:
    """One request to exactly this address (no redirects), with a bounded
    answer and one deadline for all of it (connecting, headers, body)."""
    done: list = []
    sockets: list = []
    conn = http.client.HTTPConnection(host, port, timeout=timeout_s)

    def call() -> None:
        try:
            conn.request(method, path, headers=headers or {})
            sockets.append(conn.sock)       # the answer may take it over from conn
            answer = conn.getresponse()
            body = answer.read(MAX_ANSWER + 1)
            done.append((answer.status, body) if len(body) <= MAX_ANSWER else None)
        except Exception as exc:        # noqa: BLE001 (reported to the caller)
            done.append(exc)
        finally:
            conn.close()

    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    worker.join(timeout_s)
    if not done:
        _cut(sockets[0] if sockets else conn.sock)      # the worker's next read fails
        conn.close()
        worker.join(1)
        raise TimeoutError("no answer in time")
    if done[0] is None:
        raise ValueError("answer too long")
    if isinstance(done[0], Exception):
        raise done[0]
    return done[0]


def _cut(sock) -> None:
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def probe(host: str, port: int) -> dict | str | None:
    """None if the port is free, a hub's instance info, or OTHER."""
    if not port_in_use(host, port):
        return None
    try:
        status, body = _call(host, port, "GET", "/hub/instance", timeout_s=3)
        found = json.loads(body.decode("utf-8")) if status == 200 else None
    except Exception:                   # noqa: BLE001 (anything odd: not a hub that says who it is)
        return OTHER
    return found if isinstance(found, dict) and found.get("app") == instance.APP_NAME else OTHER


def ask_quit(host: str, port: int, pid) -> int:
    """Ask the hub on the port, the one with this pid, to stop: 202 yes,
    409 a run is in progress, 403 not that hub (any more); 0 no answer."""
    try:
        return _call(host, port, "POST", "/hub/quit", {instance.QUIT_HEADER: str(pid)})[0]
    except Exception:                   # noqa: BLE001
        return 0


def wait_until_free(host: str, port: int, timeout_s: float = 15) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if not port_in_use(host, port):
            return True
        time.sleep(0.25)
    return False


def reserve(host: str, port: int) -> socket.socket | None:
    """Bind the port before the hub starts (and recovers unfinished runs), so
    two starts at once can't both get past the check; None if it's taken."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform == "win32":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        sock.bind((host, port))
    except OSError:
        sock.close()
        return None
    return sock


def reserve_within(host: str, port: int, timeout_s: float = 10) -> socket.socket | None:
    """Windows can hold a port a little after its hub stopped: keep trying."""
    end = time.monotonic() + timeout_s
    while True:
        sock = reserve(host, port)
        if sock is not None or time.monotonic() >= end:
            return sock
        time.sleep(0.25)


def describe(found: dict) -> str:
    where = "in its own window" if found.get("mode") == "desktop" else "in a browser tab"
    started = str(found.get("started", "")).replace("T", " ")[:16]
    code = f", from {found['code']}" if found.get("code") else ""
    return f"started {started}{code}, {where}"


def make_room(host: str, port: int, ask: Callable[[str], bool], tell: Callable[[str], None],
              probe=probe, ask_quit=ask_quit, wait_until_free=wait_until_free) -> bool:
    """Make sure the port is free for this hub; True to go on starting."""
    found = probe(host, port)
    if found is None:
        return True
    url = f"http://{host}:{port}/"
    if found == OTHER:
        tell(f"Something is already using port {port}. It is probably an Agent Hub "
             "from before the desktop window, still running unseen.\n\n"
             f"Open {url} in a browser to use it, or end it in Task Manager "
             "(python.exe), then start Agent Hub again. Don't start a second hub "
             "on another port meanwhile: an older hub doesn't lock its database, "
             "and the new one would mark its runs failed.")
        return False
    busy_text = (f"An Agent Hub is already running ({describe(found)}) and a run is in "
                 f"progress. Wait for it to finish ({url}), then start Agent Hub again.")
    if found.get("busy"):
        tell(busy_text)
        return False
    if not ask(f"An Agent Hub is already running ({describe(found)}).\n\n"
               "Stop it and start this one?"):
        return False
    status = ask_quit(host, port, found.get("pid"))
    if status == 409:
        tell(busy_text)
        return False
    if status != 202 or not wait_until_free(host, port):
        tell(f"The Agent Hub already running did not stop. End it in Task Manager "
             f"(python.exe, process {found.get('pid', '?')}), then start again.")
        return False
    return True


# --- dialogs ----------------------------------------------------------------

MB_OK, MB_YESNO, MB_ICONWARNING, MB_ICONQUESTION, MB_DEFBUTTON2, IDYES = 0, 4, 0x30, 0x20, 0x100, 6


def _message_box(text: str, flags: int) -> int:
    if sys.platform == "win32":
        import ctypes
        return ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags)
    try:                                # elsewhere: Tk's dialogs, when there are any
        from tkinter import Tk, messagebox
        root = Tk()
        root.withdraw()
        if flags & MB_YESNO:
            answer = messagebox.askyesno(TITLE, text, default="no" if flags & MB_DEFBUTTON2 else "yes")
        else:
            answer = messagebox.showwarning(TITLE, text)
        root.destroy()
        return IDYES if answer is True else 0
    except Exception:                   # noqa: BLE001 (no display, no Tk)
        print(text, file=sys.stderr)
        return 0


def tell(text: str) -> None:
    _message_box(text, MB_OK | MB_ICONWARNING)


def ask(text: str, default_no: bool = False) -> bool:
    flags = MB_YESNO | MB_ICONQUESTION | (MB_DEFBUTTON2 if default_no else 0)
    return _message_box(text, flags) == IDYES


def confirm_close(idle: Callable[[], bool], ask=ask,
                  begin=lambda: instance.claim("window"),
                  cancel=lambda: instance.release("window")) -> bool:
    """The window's closing handler: False keeps it open. No new run may
    start while it decides; `idle` waits for starts already in flight."""
    owned = begin()             # its own claim: a newer start's stop can't release it
    try:
        if idle():
            return True
    except Exception:           # noqa: BLE001 (can't tell: ask, as if it were working)
        pass
    agent = ("and its agent: the run will show as failed, and what the agent changed "
             "so far stays in the project folder" if _job else
             "but Windows wouldn't let it stop its agents: a run's agent may keep "
             "working in the project folder until it finishes")
    if ask("Agent Hub is still working (a run or another action). Closing stops "
           f"it {agent}.\n\nClose anyway?", default_no=True):
        return True
    if owned:
        cancel()
    return False


# --- what the hub started ends with it (Dan, 2026-12-06) ---------------------

JOB_LIMIT_BREAKAWAY_OK = 0x0800
JOB_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_EXTENDED_LIMIT_INFORMATION = 9
_job = []       # the job's handle, open for the process's lifetime


def end_children_with_hub() -> bool:
    """Put this process in a Windows job that ends every process it starts
    (agents, tools, git, and theirs) when it ends: closing the window, a
    crash or Task Manager. Programs meant to outlive the hub (Play-menu
    launches, the browser) start with CREATE_BREAKAWAY_FROM_JOB. False if
    it couldn't (not Windows, or the job was refused)."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return False
    info = Extended()
    info.BasicLimitInformation.LimitFlags = JOB_LIMIT_KILL_ON_JOB_CLOSE | JOB_LIMIT_BREAKAWAY_OK
    if not (kernel32.SetInformationJobObject(job, JOB_EXTENDED_LIMIT_INFORMATION,
                                             ctypes.byref(info), ctypes.sizeof(info))
            and kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess())):
        kernel32.CloseHandle(job)
        return False
    _job.append(job)
    return True


def open_outside_job(url: str) -> bool:
    """webbrowser's opener for the window's links: a browser the hub starts
    must not end when the hub does."""
    import subprocess
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB
    args = [_system32("rundll32.exe"), "url.dll,FileProtocolHandler", url]  # no shell: & and % stay
    try:
        subprocess.Popen(args, creationflags=flags, close_fds=True)
    except OSError:         # an outer job that allows no breakaway: open it anyway
        subprocess.Popen(args, creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True)
    return True


def _system32(name: str) -> str:
    """A Windows program by its full path, never one in the working folder."""
    import ctypes
    folder = ctypes.create_unicode_buffer(260)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(folder, 260)
    if not 0 < length < 260:
        raise OSError("Windows did not say where its system folder is")
    return os.path.join(folder.value, name)


def _browser_outside_job() -> None:
    import webbrowser

    class Outside(webbrowser.BaseBrowser):
        def open(self, url, new=0, autoraise=True):
            return open_outside_job(url)

    webbrowser.register("agent-hub", None, Outside("agent-hub"), preferred=True)


# --- window and taskbar icon ------------------------------------------------

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXICON, SM_CYICON = 11, 12
SM_CXSMICON, SM_CYSMICON = 49, 50
WM_SETICON = 0x0080
ICON_SMALL, ICON_BIG = 0, 1
_icon_handles: list[int] = []   # kept alive for the window's lifetime


def icon_path(root: Path = ROOT) -> Path | None:
    """Return the graphic-only desktop icon path if the file exists, else None."""
    path = root / ICON_RELPATH
    try:
        return path if path.is_file() else None
    except OSError:
        return None


def set_app_user_model_id(app_id: str = APP_ID, shell32=None) -> bool:
    """Give Windows a stable AppUserModelID before creating any window so
    the taskbar groups and icons Agent Hub separately from pythonw.exe."""
    if sys.platform != "win32":
        return False
    try:
        if shell32 is None:
            import ctypes
            from ctypes import wintypes
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
            shell32.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        return shell32.SetCurrentProcessExplicitAppUserModelID(app_id) == 0
    except Exception:               # noqa: BLE001 (missing API / Win32 error never blocks start)
        return False


def _run_on_native(native, fn: Callable[[], object]):
    """Run fn on a WinForms control's UI thread when InvokeRequired is set."""
    if not (getattr(native, "InvokeRequired", False) and hasattr(native, "Invoke")):
        return fn()
    result: list = []

    def call() -> None:
        result.append(fn())

    delegate: object = call
    action = getattr(sys.modules.get("System"), "Action", None)
    if action is not None:
        try:
            delegate = action(call)
        except Exception:           # noqa: BLE001 (non-.NET / test fake)
            delegate = call
    native.Invoke(delegate)
    return result[0] if result else None


def _window_hwnd(window) -> int:
    """Return the native Win32 HWND for a pywebview window, or 0 if unavailable."""
    try:
        native = getattr(window, "native", None)
    except Exception:               # noqa: BLE001
        return 0
    if native is None:
        return 0
    if isinstance(native, int) and not isinstance(native, bool):
        return native

    def read_handle() -> int:
        if getattr(native, "IsDisposed", False):
            return 0
        handle = getattr(native, "Handle", None)
        if handle is None:
            return 0
        if hasattr(handle, "ToInt64"):
            return int(handle.ToInt64())
        if hasattr(handle, "ToInt32"):
            return int(handle.ToInt32())
        return int(handle)

    try:
        return int(_run_on_native(native, read_handle) or 0)
    except Exception:               # noqa: BLE001
        return 0


def _set_winforms_icon(window, path: Path, icon_factory=None) -> bool:
    """Set WinForms Form.Icon defensively so WinForms refreshes keep our icon."""
    try:
        native = getattr(window, "native", None)
        if native is None or not hasattr(native, "Icon"):
            return False
        if icon_factory is None:
            import clr
            clr.AddReference("System.Drawing")
            from System.Drawing import Icon as icon_factory
        icon_obj = icon_factory(str(path))
    except Exception:               # noqa: BLE001
        return False

    def assign() -> bool:
        if getattr(native, "IsDisposed", False):
            return False
        native.Icon = icon_obj
        return True

    try:
        if _run_on_native(native, assign):
            return True
    except Exception:               # noqa: BLE001
        pass
    try:
        if hasattr(icon_obj, "Dispose"):
            icon_obj.Dispose()
    except Exception:               # noqa: BLE001
        pass
    return False


def _user32():
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                  ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    return user32


def _set_win32_icon(hwnd: int, path: Path, user32=None) -> bool:
    """Load small and big icons from an .ico file and apply them via WM_SETICON."""
    if not hwnd:
        return False
    try:
        dll = _user32() if user32 is None else user32
        sizes = (
            (ICON_SMALL, max(dll.GetSystemMetrics(SM_CXSMICON), 0) or 16,
             max(dll.GetSystemMetrics(SM_CYSMICON), 0) or 16),
            (ICON_BIG, max(dll.GetSystemMetrics(SM_CXICON), 0) or 32,
             max(dll.GetSystemMetrics(SM_CYICON), 0) or 32),
        )
        applied = False
        for kind, width, height in sizes:
            handle = dll.LoadImageW(None, str(path), IMAGE_ICON, width, height, LR_LOADFROMFILE)
            if not handle:
                continue
            try:
                dll.SendMessageW(hwnd, WM_SETICON, kind, handle)
            except Exception:       # noqa: BLE001
                try:
                    dll.DestroyIcon(handle)
                except Exception:   # noqa: BLE001
                    pass
                continue
            _icon_handles.append(handle)
            applied = True
        return applied
    except Exception:               # noqa: BLE001
        return False


def apply_window_icon(window, path: Path | None = None, *, user32=None, icon_factory=None) -> bool:
    """Apply the graphic-only .ico to a pywebview window on Windows.
    Never raises: a missing icon, non-Windows OS, or Win32 error leaves the
    window running with its default icon."""
    if sys.platform != "win32":
        return False
    target = icon_path() if path is None else Path(path)
    try:
        if target is None or not target.is_file():
            return False
    except OSError:
        return False
    applied_form = _set_winforms_icon(window, target, icon_factory=icon_factory)
    hwnd = _window_hwnd(window)
    applied_win32 = _set_win32_icon(hwnd, target, user32=user32)
    return applied_form or applied_win32


def _accepts_kwarg(fn, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return (name in params
            or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()))


def _start_kwargs(data: Path, icon: Path | None, start_fn=None) -> dict:
    """Arguments for webview.start(): pass icon= on non-Windows when supported."""
    kwargs: dict = {"private_mode": False, "storage_path": str(data / "webview")}
    if icon is not None and sys.platform != "win32":
        if start_fn is None or _accepts_kwarg(start_fn, "icon"):
            kwargs["icon"] = str(icon)
    return kwargs


# --- the window -------------------------------------------------------------

def _log_to_file(folder) -> None:
    """pythonw has no console: keep the server's messages in data/hub.log."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "hub.log"
    try:        # appended, never wiped: a start that gives way must not erase the running hub's
        if path.stat().st_size > LOG_MAX:
            path.replace(folder / "hub.log.1")      # fails while another hub has it open: fine
    except OSError:
        pass
    log = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 (the process's lifetime)
    print(file=log)
    print(f"--- Agent Hub desktop, process {os.getpid()}, "
          f"{time.strftime('%Y-%m-%d %H:%M:%S')}", file=log)
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log


def main() -> int:
    os.environ[instance.DESKTOP_ENV] = "1"     # before app.main loads: no tab-close watcher
    set_app_user_model_id()                    # before any window or dialog is created
    if not PORT_TEXT.isdigit() or not 1 <= int(PORT_TEXT) <= 65535:
        tell(f"HUB_PORT is {PORT_TEXT!r}; it must be a number from 1 to 65535.")
        return 1
    port = int(PORT_TEXT)
    import yaml
    from app.settings import load_settings
    try:
        data = load_settings().db_path.parent
    except yaml.YAMLError as exc:       # names the file and the line
        tell(f"Agent Hub could not start: {exc}\n\nCorrect that file in the hub's config folder, "
             "then start the hub again. A .local.yaml file can also be renamed to start without "
             "your own values.")
        return 1
    try:
        import webview
    except ImportError:
        tell("The desktop window needs pywebview. Install it once with:\n\n"
             "    .venv\\Scripts\\python -m pip install -r requirements.txt\n\n"
             "or start the hub in a browser with run-browser.bat.")
        return 1
    if not make_room(HOST, port, ask, tell):
        return 1
    sock = reserve_within(HOST, port)
    if sock is None:
        tell(f"Port {port} was taken while Agent Hub was starting (another start?). Try again.")
        return 1
    _log_to_file(data)      # only now: a start that gave way must not wipe the running hub's log
    if end_children_with_hub():         # before anything is started
        _browser_outside_job()
    else:
        print("Agent Hub: could not tie agent processes to the hub; they may outlive it.",
              file=sys.stderr)

    import uvicorn
    from app import main as hub

    server = uvicorn.Server(uvicorn.Config(hub.app, host=HOST, port=port,
                                               timeout_graceful_shutdown=2))   # the window was its client
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]},
                              name="hub-server", daemon=True)
    thread.start()
    while not server.started and thread.is_alive():
        time.sleep(0.1)
    if not server.started:
        tell(hub.start_problem or f"Agent Hub could not start (is another hub using its database?). "
             f"Its messages are in {data / 'hub.log'}.")
        return 1

    icon = icon_path()
    window = webview.create_window(TITLE, f"http://{HOST}:{port}/", width=1360, height=900,
                                   min_size=(800, 560), text_select=True)  # pywebview blocks selecting by default
    if icon is not None and sys.platform == "win32":
        window.events.shown += lambda: apply_window_icon(window, icon)
    window.events.closing += lambda: confirm_close(lambda: hub.idle_after_starts(timeout_s=3))
    instance.set_quit(window.destroy)      # a newer start asked this hub to stop
    webview.start(**_start_kwargs(data, icon, webview.start))  # keeps localStorage

    server.should_exit = True
    thread.join(timeout=5)
    return 0


def run() -> int:
    """main(), with anything unexpected shown: pythonw has no console."""
    try:
        return main()
    except Exception as exc:        # noqa: BLE001
        tell(f"Agent Hub could not start ({type(exc).__name__}): {exc}")
        return 1


if __name__ == "__main__":
    code = run()
    sys.stdout and sys.stdout.flush()
    sys.stderr and sys.stderr.flush()
    os._exit(code)      # the window is closed: nothing may keep the hub alive unseen
