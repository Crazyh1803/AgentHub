"""Picks the agent for a task (see ARCHITECTURE.md, decision 10).

Order: the agent set on the task, then the project type's default for the
task type, then routing.yaml's default, then routing.yaml's fallback list.
The first one that has an adapter and is available wins.

Quota (v0.2): when picking automatically, an agent whose fullest usage window
is past 1 - quota_reserve (routing.yaml) is passed over too. If every
available agent is that low, the least-used one still runs, so a nearly full
quota never blocks work on its own. An agent chosen on the task always runs.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

AUTO = "auto"
DEFAULT_RESERVE = 0.1       # keep 10% of a window back: skip agents past 90%


@dataclass
class Route:
    agent: str | None               # None: nothing is available
    reason: str                     # why this agent, for the UI and the run log
    skipped: list[str] = field(default_factory=list)    # who was passed over, and why


def load_routing(routing_file: Path) -> dict:
    """routing.yaml as {"defaults": {task type: agent}, "fallback": [agents],
    "quota_reserve": 0..1}."""
    try:
        data = yaml.safe_load(routing_file.read_text(encoding="utf-8")) or {}
    except OSError:
        data = {}
    return {
        "defaults": dict(data.get("defaults") or {}),
        "fallback": list(data.get("fallback") or []),
        "quota_reserve": _reserve(data.get("quota_reserve", DEFAULT_RESERVE)),
    }


def _reserve(value) -> float:
    """0..1; anything else (empty, text, out of range) gives the default."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
        return float(value)
    return DEFAULT_RESERVE


def pick_agent(
    task_agent: str,
    task_type: str,
    project_type: Mapping,
    routing: Mapping,
    health: Mapping[str, bool],
    quota: Mapping[str, tuple[str, float]] | None = None,
) -> Route:
    """Choose an agent. `health` maps every adapter name to its availability;
    `quota` maps an agent to its fullest usage window (name, fraction used),
    for agents whose quota is known."""
    quota = quota or {}
    limit = 1 - routing.get("quota_reserve", DEFAULT_RESERVE)
    candidates = []
    if task_agent and task_agent != AUTO:
        candidates.append((task_agent, "chosen on the task"))
    type_default = (project_type.get("default_agents") or {}).get(task_type)
    if type_default:
        label = project_type.get("name", "project")
        candidates.append((type_default, f"default for {task_type} tasks in the {label} type"))
    global_default = routing["defaults"].get(task_type)
    if global_default:
        candidates.append((global_default, f"default for {task_type} tasks in routing.yaml"))
    candidates += [(name, "fallback in routing.yaml") for name in routing["fallback"]]

    skipped = []
    low = []                    # available but past the reserve: (fraction, name, reason)
    seen = set()
    for name, reason in candidates:
        if name in seen:
            continue
        seen.add(name)
        if not health.get(name):
            problem = "is unavailable" if name in health else "has no adapter"
            skipped.append(f"{name} ({reason}) {problem}")
            continue
        window, used = quota.get(name, ("", 0.0))
        if used < limit:
            return Route(agent=name, reason=reason, skipped=skipped)
        state = f"{used:.0%} of its {window} quota used"
        if reason == "chosen on the task":
            return Route(agent=name, reason=f"{reason}, though {state}", skipped=skipped)
        skipped.append(f"{name} ({reason}) has {state}")
        low.append((used, name, reason))
    if low:
        used, name, reason = min(low)
        return Route(agent=name, reason=f"{reason}; every available agent is low on quota, "
                     "so the least used one runs", skipped=skipped)
    return Route(agent=None, reason="no agent is available", skipped=skipped)


def pick_tool(name: str, tool_health: Mapping[str, bool], drivers: list[str]) -> Route:
    """Route a task to a tool the hub runs itself (v0.3). `drivers` is the
    tool's `can_drive` from capabilities.yaml.

    There is no fallback: a tool run is a fixed command, and handing it to an
    agent instead would spend tokens the user did not ask to spend.
    """
    if name not in tool_health:
        return Route(agent=None, reason=f"{name} has no tool adapter")
    if "hub" not in drivers:
        return Route(agent=None, reason=f"{name} is not set up to be run by the hub "
                     "(add hub to its can_drive in config/capabilities.yaml)")
    if not tool_health[name]:
        return Route(agent=None, reason=f"{name} is unavailable: not installed, or not running; fix that, then press Recheck")
    return Route(agent=name, reason="a tool the hub runs itself, no agent")
