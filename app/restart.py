"""Restart hub (M4c, .ai/plans/self-maintenance.md).

After Merge into the hub the running hub still has its old code. Restart
hub (only when Dan presses it, never on its own) starts a small helper,
`python -m app.restart`, outside the hub's process job, then stops the hub
as /hub/quit does. The helper waits until the old process has gone and its
port is free, then starts the hub again with the command line it was
started with (`pythonw -m app.desktop` from run.bat, `python -m uvicorn
...` from run-browser.bat), in the hub's folder, its messages going to
data/hub-restart.log. If the old hub never stops, or can't be watched,
the helper starts nothing, so there are never two hubs.

Deleting this file, its route and button leaves the hub as it was.
"""

import os
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from app.procs import NO_WINDOW
from app.settings import ROOT

WAIT_EXIT_S = 120
WAIT_PORT_S = 30
READY = "agent-hub-restart-ready"
READY_S = 15                        # for the helper to load and say READY
DROPPED_ENV = ("HUB_LAUNCH_ID",)    # run-browser.bat's one-time tab opener
_GROUP = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
_DETACHED = subprocess.DETACHED_PROCESS if sys.platform == "win32" else 0    # no console at all


def command() -> list[str]:
    """How this hub was started: the interpreter, then its arguments."""
    return [sys.executable, *sys.orig_argv[1:]]


def start_helper(pid: int, host: str, port: int, again: list[str], log: Path) -> None:
    """Start the helper that waits for `pid` to end and `port` to be free,
    then runs `again`, and return once it says it is ready (it loaded and
    understood its arguments). It must outlive the hub, so on Windows it
    leaves the hub's job (app/desktop.py); where that isn't allowed there
    is no restart. Its own errors go to `log`. Raises OSError: then the
    hub must not stop."""
    args = [_python(), "-m", "app.restart", str(pid), host, str(port), str(log), "--", *again]
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as errors:
        options = dict(cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
                       close_fds=True, env=_env())
        if sys.platform != "win32":
            helper = subprocess.Popen(args, start_new_session=True, creationflags=NO_WINDOW, **options)
        else:
            try:
                helper = subprocess.Popen(
                    args, creationflags=NO_WINDOW | _GROUP | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
            except OSError as exc:      # it would end with the hub: no restart
                raise OSError(f"the restart helper can't leave the hub's process job ({exc})") from exc
    said, reader = _first_line(helper, READY_S)
    if said != READY:
        if helper.poll() is None:
            helper.kill()       # first: a reader still waiting gets its end of file
        try:
            helper.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    reader.join(5)
    if not reader.is_alive():   # never close a pipe a reader still holds
        helper.stdout.close()
    if said != READY:
        raise OSError(f"the restart helper didn't start (it said {said!r}); see {log}")


def main(argv: list[str], helper: bool = False) -> int:
    """The helper: `<pid> <host> <port> <log> -- <command...>`. Says READY
    on its output once it understood them, then speaks only to the log."""
    try:
        cut = argv.index("--")
        pid, host, port, log = int(argv[0]), argv[1], int(argv[2]), Path(argv[3])
        again = argv[cut + 1:]
    except (ValueError, IndexError):
        print("bad arguments", flush=True)
        return 2
    if not again:
        print("no command", flush=True)
        return 2
    try:
        old = watch(pid)            # before READY: a hub it can't watch means no restart
    except OSError as exc:
        print(f"can't watch the hub: {exc}", flush=True)
        _say(log, f"can't watch the hub (process {pid}): {exc}")
        return 1
    print(READY, flush=True)
    if helper:
        _quiet()
    if not wait_for_exit(old, WAIT_EXIT_S):
        _say(log, f"the hub (process {pid}) didn't stop within {WAIT_EXIT_S} s: nothing started")
        return 1
    if not wait_for_port(host, port, WAIT_PORT_S):
        _say(log, f"port {port} stayed in use for {WAIT_PORT_S} s: nothing started")
        return 1
    try:
        launch(again, log)
    except OSError as exc:
        _say(log, f"couldn't start the hub again: {exc}")
        return 1
    _say(log, f"started the hub again: {' '.join(again)}")
    return 0


def _first_line(helper: subprocess.Popen, timeout_s: float) -> tuple[str, threading.Thread]:
    """The helper's first line ("" if it said nothing in time), and the
    thread reading it, which may still be waiting."""
    lines: list = []
    reader = threading.Thread(target=lambda: lines.append(helper.stdout.readline()), daemon=True)
    reader.start()
    reader.join(timeout_s)
    raw = lines[0] if lines else b""
    return (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw).strip(), reader


def _quiet() -> None:
    """After READY: the hub that reads the output is about to go."""
    try:
        sys.stdout.close()
    except OSError:
        pass
    sys.stdout = open(os.devnull, "w", encoding="utf-8")      # noqa: SIM115 (the process's lifetime)


def launch(again: list[str], log: Path) -> subprocess.Popen:
    """Start the hub on its own, its messages to `log` (the desktop
    window's pythonw then writes there, not data/hub.log): explicit
    handles, never the helper's own, whose reader has gone."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as output:
        return subprocess.Popen(again, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output,
                                stderr=subprocess.STDOUT, close_fds=True,
                                creationflags=NO_WINDOW | _GROUP | _DETACHED, env=_env())


class Watched:
    """The old hub, held so its end can be waited for (Windows: a handle to
    the process, so its id can't be reused meanwhile)."""

    def __init__(self, pid: int, handle=None):
        self.pid, self.handle = pid, handle


ERROR_INVALID_PARAMETER = 87        # OpenProcess: no process has that id


def watch(pid: int) -> Watched | None:
    """Hold process `pid`; None only when it is surely gone. Raises
    OSError when it can't be watched (say, access denied)."""
    if sys.platform == "win32":
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x00100000, False, pid)      # SYNCHRONIZE
        if handle:
            return Watched(pid, handle)
        error = ctypes.get_last_error()
        if error == ERROR_INVALID_PARAMETER:
            return None
        raise OSError(f"Windows refused to let it watch process {pid} (error {error})")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    return Watched(pid)                 # PermissionError: it exists, owned by someone else


def wait_for_exit(old: Watched | None, timeout_s: float) -> bool:
    """True once the watched process has ended, within the time."""
    if old is None:
        return True
    if sys.platform == "win32":
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            return kernel32.WaitForSingleObject(ctypes.c_void_p(old.handle), int(timeout_s * 1000)) == 0
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(old.handle))
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            os.kill(old.pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        time.sleep(0.2)
    return False


def wait_for_port(host: str, port: int, timeout_s: float) -> bool:
    """True once nothing answers on host:port, within the time."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            with socket.create_connection((host, port), timeout=1):
                pass
        except OSError:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def _python() -> str:
    """A console Python for the helper (it has no window either way)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").is_file():
        return str(exe.parent / "python.exe")
    return str(exe)


def _env() -> dict:
    env = dict(os.environ)
    for name in DROPPED_ENV:
        env.pop(name, None)
    return env


def _say(log: Path, text: str) -> None:
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as out:
            out.write(f"{datetime.now().isoformat(timespec='seconds')} restart: {text}\n")
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], helper=True))
