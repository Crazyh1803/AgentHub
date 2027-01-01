"""Agents that just hit their usage limit (v0.4, Dan 2026-11-29).

The usage gauges can lag or not know an agent's quota at all, so the router
may still send work to an agent that is out. When a run fails with an "out
of usage" reply (`hit_limit()`), the agent rests (`rest()`): the router
passes it over until `rest_minutes` from routing.yaml have gone by (default
60), and a plan gives the failed step to another agent.

PM2: an agent's picture tool has an allowance of its own (Gemini's ran out while
the agent still worked, 2026-12-24): `rest_pictures()` passes it over for
drawing steps only.

Kept in memory: a restart forgets it, and the next refusal rests it again.
"""

import re
import threading
from datetime import datetime, timedelta, timezone

from app.stopping import EXIT_STOPPED

DEFAULT_REST_MINUTES = 60

# What the CLIs print when the quota is gone. Lowercase; matched anywhere.
PATTERNS = [
    r"hit your .{0,40}limit",           # Claude Code: "You've hit your 5-hour limit"
    r"out of usage credits",
    r"usage limit (reached|exceeded)",  # Codex
    r"you've reached your usage limit",
    r"rate limit (reached|exceeded)",
    r"quota (exceeded|exhausted)",      # Gemini / agy
    r"resource_exhausted",
    r"exceeded your current quota",
]
_PATTERN = re.compile("|".join(PATTERNS), re.IGNORECASE)

_resting: dict[str, datetime] = {}      # agent -> when it may run again
_no_pictures: dict[str, datetime] = {}  # agent -> when it may draw again
_lock = threading.Lock()
_PICTURES_OUT = re.compile(_PATTERN.pattern + r"|exhausted your capacity", re.IGNORECASE)
_RESETS = re.compile(r"reset after (?:(\d+)h)?(?:(\d+)m)?", re.IGNORECASE)


def hit_limit(exit_code: int | None, *outputs: str | None) -> bool:
    """True if a failed run's output says the agent is out of quota."""
    if exit_code in (0, EXIT_STOPPED):       # a stopped run may quote anything
        return False
    return any(text and _PATTERN.search(text[-4000:]) for text in outputs)


def rest(agent: str, minutes: int = DEFAULT_REST_MINUTES, now: datetime | None = None) -> datetime:
    """Pass `agent` over for `minutes`; returns when it may run again."""
    until = (now or _now()) + timedelta(minutes=minutes)
    with _lock:
        _resting[agent] = until
    return until


def pictures_out(*outputs: str | None) -> bool:
    """PM2: whether a drawing run says its picture tool is out. The agent
    itself can still end well. Ask only about a run that made no picture."""
    return any(text and _PICTURES_OUT.search(text[-4000:]) for text in outputs)


def rest_pictures(agent: str, said: str = "", minutes: int = DEFAULT_REST_MINUTES, now: datetime | None = None) -> datetime:
    """No drawing steps for `agent` until its tool said it is back (at most a day), else for `minutes`."""
    found = _RESETS.search(said or "")
    told = int(found.group(1) or 0) * 60 + int(found.group(2) or 0) if found else 0
    until = (now or _now()) + timedelta(minutes=min(told + 1, 24 * 60) if told else minutes)
    with _lock:
        _no_pictures[agent] = until
    return until


def no_pictures(now: datetime | None = None) -> dict[str, datetime]:
    """Agents whose picture tool is out now, with when it may be back."""
    now = now or _now()
    with _lock:
        return {agent: until for agent, until in _no_pictures.items() if until > now}


def resting(now: datetime | None = None) -> dict[str, datetime]:
    """Agents resting now, with when each may run again."""
    now = now or _now()
    with _lock:
        for agent in [a for a, until in _resting.items() if until <= now]:
            del _resting[agent]
        return dict(_resting)


def clear() -> None:
    with _lock:
        _resting.clear()
        _no_pictures.clear()


def _now() -> datetime:
    return datetime.now(timezone.utc)
