"""Which Agent Hub is running on this port, and how to ask it to stop.

`GET /hub/instance` answers with `info()` and `POST /hub/quit` calls
`request_quit()` (both in main.py). The desktop window (app/desktop.py) asks
them before it starts, so a second start finds the first hub instead of
quietly opening an old copy. Deleting this module, its two routes and
app/desktop.py leaves the browser hub as it was.
"""

import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import datetime
from functools import lru_cache

from app.settings import ROOT

APP_NAME = "agent-hub"
DESKTOP_ENV = "AGENT_HUB_DESKTOP"     # "1" while the hub runs in its own window
# A web page from another site can't send a custom header without the hub's
# consent (CORS preflight), so it can't stop the hub. Its value is the pid
# the asker was shown, so it never stops a different hub.
QUIT_HEADER = "X-Agent-Hub-Quit"

STARTED = datetime.now().isoformat(timespec="seconds")
quitting = threading.Event()    # set once a quit is accepted: no new runs start
LOOPBACK = {"127.0.0.1", "localhost", "::1"}    # the only Host a quit is taken from


class CountPosts:
    """ASGI middleware: counts the POST requests in flight (every run, plan
    and pipeline starts in one), so a quit can wait until a request that got
    past the busy check before the quit has registered its run."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        with _posts:
            _in_flight[0] += 1
        try:
            await self.app(scope, receive, send)
        finally:
            with _posts:
                _in_flight[0] -= 1
                _posts.notify_all()


_posts = threading.Condition()
_in_flight = [0]


_claim = threading.Lock()
_claims: set[str] = set()       # who is deciding to stop: "remote" (/hub/quit), "window", "autoclose"


def claim(owner: str) -> bool:
    """Block new runs while `owner` decides to stop; False if it already
    holds a claim. `quitting` stays set until every claim is released."""
    with _claim:
        if owner in _claims:
            return False
        _claims.add(owner)
        quitting.set()
        return True


def release(owner: str) -> None:
    with _claim:
        _claims.discard(owner)
        if not _claims:
            quitting.clear()


def begin_quit() -> bool:
    """A newer start's stop; False if one is already under way (it decides)."""
    return claim("remote")


def cancel_quit() -> None:
    release("remote")


class DatabaseInUse(RuntimeError):
    pass


_held = []      # the lock files this process holds, open until it exits


def lock_database(db_path) -> None:
    """Take the database's lock for this process's lifetime, before startup
    marks unfinished runs failed: a second hub on the same database (another
    port, or the browser launcher while the window runs) stops here instead
    of failing the first hub's runs. The OS frees it when the process ends."""
    lock = open(f"{db_path}.lock", "a+b")       # noqa: SIM115 (held for the process)
    try:
        if sys.platform == "win32":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise DatabaseInUse(f"Another Agent Hub is using {db_path}. Close it first.") from None
    _held.append(lock)


def unlock_database() -> None:
    """Let go of the lock taken last: a restore (app/backup.py) is done with
    the database and starts the hub, which takes it itself."""
    _held.pop().close()


def wait_for_posts(timeout_s: float) -> bool:
    """True once no POST request is in flight; False after the timeout."""
    with _posts:
        return _posts.wait_for(lambda: _in_flight[0] == 0, timeout=timeout_s)


def is_desktop() -> bool:
    return os.environ.get(DESKTOP_ENV) == "1"


def info(busy: bool) -> dict:
    return {
        "app": APP_NAME,
        "pid": os.getpid(),
        "started": STARTED,
        "mode": "desktop" if is_desktop() else "browser",
        "code": code_version(),
        "busy": busy,
        "stopping": quitting.is_set(),      # M4c: a restart that gave up shows as False again
        "launch": os.environ.get("HUB_LAUNCH_ID", ""),     # run-browser.bat's token
    }


@lru_cache(maxsize=1)
def code_version() -> str:
    """The checkout's branch and commit, e.g. "main (37283e6)"; "" if git can't say.
    Read once, at startup (main.py's lifespan), so a later checkout doesn't
    change what an older hub reports."""
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    commit = _git("rev-parse", "--short", "HEAD")
    return f"{branch} ({commit})" if branch and commit else ""


def _git(*args: str) -> str:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # no console flash
    try:
        done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True,
                              text=True, timeout=5, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


_interrupted = threading.Event()


def _interrupt() -> None:
    """Stop uvicorn as Ctrl+C would (the browser hub). Only once: auto-close
    and /hub/quit may both decide to stop, and a second Ctrl+C makes uvicorn
    skip its clean shutdown."""
    with _claim:
        if _interrupted.is_set():
            return
        _interrupted.set()
    try:
        signal.raise_signal(signal.SIGINT)
    except BaseException:
        _interrupted.clear()        # not sent: a later stop may try again
        raise


_quit: Callable[[], None] = _interrupt


def set_quit(stop: Callable[[], None]) -> None:
    """The desktop window replaces the stop with closing its window."""
    global _quit
    _quit = stop


def request_quit() -> None:
    _quit()
