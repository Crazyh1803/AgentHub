"""Stops the server once the last hub page in the browser has been closed.

Each page reports when it opens and closes (web/autoclose.js). Moving between
pages closes one and opens the next, so the hub waits a few seconds before it
believes the window is really gone, and it never stops during a run.
Deleting this module (and its lines in main.py and base.html) only removes
the auto-close; the hub then runs until its window is closed by hand.
"""

import signal
import threading
import time
from collections.abc import Callable


class Presence:
    """Counts the open hub pages."""

    def __init__(self, grace_s: float = 5.0, clock: Callable[[], float] = time.monotonic):
        self.grace_s = grace_s
        self.clock = clock
        self.open_pages = 0
        self.empty_since: float | None = None   # None until the last page closes
        self.lock = threading.Lock()

    def opened(self) -> None:
        with self.lock:
            self.open_pages += 1
            self.empty_since = None

    def closed(self) -> None:
        with self.lock:
            self.open_pages = max(0, self.open_pages - 1)
            if self.open_pages == 0:
                self.empty_since = self.clock()

    def window_is_gone(self) -> bool:
        """True once every page has been closed for longer than the grace time."""
        with self.lock:
            return self.empty_since is not None and self.clock() - self.empty_since >= self.grace_s


def stop_server() -> None:
    """Ask uvicorn to shut down cleanly, as Ctrl+C would."""
    signal.raise_signal(signal.SIGINT)


def watch(
    presence: Presence,
    busy: Callable[[], bool],
    stop: Callable[[], None] = stop_server,
    interval_s: float = 1.0,
) -> threading.Thread:
    """Start a background thread that stops the server when the window is gone
    and no run is in progress."""

    def loop() -> None:
        while True:
            time.sleep(interval_s)
            if presence.window_is_gone() and not busy():
                stop()
                return

    thread = threading.Thread(target=loop, name="autoclose", daemon=True)
    thread.start()
    return thread
