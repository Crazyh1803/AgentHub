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
# consent (CORS preflight), so it can't stop the hub.
QUIT_HEADER = "X-Agent-Hub-Quit"

STARTED = datetime.now().isoformat(timespec="seconds")
quitting = threading.Event()    # set once a quit is accepted: no new runs start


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


def _interrupt() -> None:
    """Stop uvicorn as Ctrl+C would (the browser hub)."""
    signal.raise_signal(signal.SIGINT)


_quit: Callable[[], None] = _interrupt


def set_quit(stop: Callable[[], None]) -> None:
    """The desktop window replaces the stop with closing its window."""
    global _quit
    _quit = stop


def request_quit() -> None:
    _quit()
