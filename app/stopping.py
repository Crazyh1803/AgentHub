"""Stopping a run (RV7).

The run page asks (`ask()`); the thread doing that run looks (`asked()`)
wherever it waits: for a program (app/adapters/base.py, which then ends the
program and everything it started), for ComfyUI, for the local GPU lock. A run
asked to stop before it began never starts. Kept in memory: a hub that closes
ends its runs anyway.
"""

import contextlib
import contextvars
import threading
from collections.abc import Callable

EXIT_STOPPED = 130      # what a shell reports for a program stopped with Ctrl+C

_asked: set[int] = set()        # run ids; a number is never used twice (db.ID_FLOOR)
_lock = threading.Lock()
_current: contextvars.ContextVar[int | None] = contextvars.ContextVar("run_id", default=None)


def ask(run_id: int, going: Callable[[], bool] = lambda: True) -> bool:
    """Ask the run to stop, if `going()` says it hasn't ended; whether it was
    asked. One step with `asked()`: what starts after a run looks there once
    the run is saved as ended, so a stop that was taken is never missed."""
    with _lock:
        if not going():
            return False
        _asked.add(run_id)
        return True


def asked(run_id: int | None = None) -> bool:
    """Whether `run_id` (default: the run this thread is doing) must stop."""
    run_id = _current.get() if run_id is None else run_id
    with _lock:
        return run_id in _asked


@contextlib.contextmanager
def doing(run_id: int):
    """Inside the block, `asked()` is about this run."""
    token = _current.set(run_id)
    try:
        yield
    finally:
        _current.reset(token)
