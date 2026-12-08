"""Hub events for whoever listens (PA4: the phone notifier).

Core code calls `emit()`; a listener added with `subscribe()` gets
`(event, data)`. With no listener nothing happens, so a listener's module
can be deleted without touching the core. A listener that raises is
reported on stderr and never breaks the caller.

Events:
    run_started    {"run_id"}   (recorded; it may still fail to start)
    run_finished   {"run": dict of the run row, "folder": Path | None}
    plan_settled   {"project_id", "project_name", "plan_id", "status", "summary", "folder"}
"""

import sys
from collections.abc import Callable

Listener = Callable[[str, dict], None]

_listeners: list[Listener] = []


def subscribe(listener: Listener) -> None:
    if listener not in _listeners:
        _listeners.append(listener)


def unsubscribe(listener: Listener) -> None:
    if listener in _listeners:
        _listeners.remove(listener)


def emit(event: str, **data) -> None:
    for listener in list(_listeners):
        try:
            listener(event, data)
        except Exception as exc:      # a listener never breaks the hub
            print(f"Agent Hub: a listener for {event} failed: {type(exc).__name__}", file=sys.stderr)
