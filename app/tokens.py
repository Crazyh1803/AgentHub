"""What a run spent, in words (RV6).

The adapters read the counts from their CLI's machine-readable output. A run
without them says "unknown" and why, never 0: a missing count is not a free run.
"""

from app.adapters.base import EXIT_NOT_FOUND, EXIT_TIMED_OUT
from app.stopping import EXIT_STOPPED

LOCAL_AGENTS = ("ollama",)      # their model runs on this PC


def short(count: int | None) -> str:
    """12345 -> "12k", 3171975 -> "3.2M"."""
    if count is None:
        return "?"
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.0f}k"
    return str(count)


def why_unknown(agent: str, exit_code: int | None) -> str:
    """The reason a finished run has no counts."""
    if agent in LOCAL_AGENTS:
        return "a local model: it runs on this PC and spends no paid usage"
    if exit_code == EXIT_NOT_FOUND:
        return "the agent didn't start"
    if exit_code == EXIT_TIMED_OUT:
        return "stopped at its time limit, before the agent reported them"
    if exit_code == EXIT_STOPPED:
        return "stopped before the agent reported them"
    if exit_code != 0:
        return "the run failed before the agent reported them"
    return "the agent's reply came without them"


def describe(agent: str, exit_code: int | None, tokens_in: int | None, tokens_out: int | None,
             cached: int | None = None) -> str:
    """"94k in (71k of it cached), 162 out", or "unknown (why)"."""
    if tokens_in is None or tokens_out is None:
        return f"unknown ({why_unknown(agent, exit_code)})"
    part = f" ({short(cached)} of it cached)" if cached is not None else ""
    return f"{short(tokens_in)} in{part}, {short(tokens_out)} out"
