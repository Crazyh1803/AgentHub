"""Picks the agent for a task (see ARCHITECTURE.md, decision 10).

Order: the agent set on the task, then the project type's default for the
task type, then routing.yaml's default, then routing.yaml's fallback list.
The first one that has an adapter and is available wins.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

AUTO = "auto"


@dataclass
class Route:
    agent: str | None               # None: nothing is available
    reason: str                     # why this agent, for the UI and the run log
    skipped: list[str] = field(default_factory=list)    # who was passed over, and why


def load_routing(routing_file: Path) -> dict:
    """routing.yaml as {"defaults": {task type: agent}, "fallback": [agents]}."""
    try:
        data = yaml.safe_load(routing_file.read_text(encoding="utf-8")) or {}
    except OSError:
        data = {}
    return {
        "defaults": dict(data.get("defaults") or {}),
        "fallback": list(data.get("fallback") or []),
    }


def pick_agent(
    task_agent: str,
    task_type: str,
    project_type: Mapping,
    routing: Mapping,
    health: Mapping[str, bool],
) -> Route:
    """Choose an agent. `health` maps every adapter name to its availability."""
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
    seen = set()
    for name, reason in candidates:
        if name in seen:
            continue
        seen.add(name)
        if health.get(name):
            return Route(agent=name, reason=reason, skipped=skipped)
        problem = "is unavailable" if name in health else "has no adapter"
        skipped.append(f"{name} ({reason}) {problem}")
    return Route(agent=None, reason="no agent is available", skipped=skipped)
