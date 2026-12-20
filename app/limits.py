"""Agents that just hit their usage limit (v0.4, Dan 2026-11-29).

The usage gauges can lag or not know an agent's quota at all, so the router
may still send work to an agent that is out. When a run fails with an "out
of usage" reply (`hit_limit()`), the agent rests (`rest()`): the router
passes it over until `rest_minutes` from routing.yaml have gone by (default
60), and a plan gives the failed step to another agent.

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
_lock = threading.Lock()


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


def _now() -> datetime:
    return datetime.now(timezone.utc)
