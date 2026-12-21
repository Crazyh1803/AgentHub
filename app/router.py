"""Picks the agent for a task (see docs/archive/decisions.md, decision 10).

Candidates, in order: the agent set on the task, then the project type's
default for the task type, then routing.yaml's default, then routing.yaml's
fallback list. Those with no adapter or unavailable are passed over.

An agent chosen on the task always runs when it is available (v0.1).

Otherwise (v0.4 W1, "most quota left"): every remaining candidate gets a
score, its fullest usage window's fraction used (UNKNOWN_USED when not
known), plus plan_spread for each step of the same plan already given to
it, and the lowest score wins. Ties go to the candidate order, so the old
defaults still decide when nothing tells the agents apart.

Quota reserve (v0.2): an agent past 1 - quota_reserve of a window is passed
over. If every available agent is that low, the least-used one still runs,
so a nearly full quota never blocks work on its own.

Resting (v0.4): an agent whose last run said it is out of usage
(app/limits.py) is passed over entirely, unless chosen on the task, until
its rest is over. Unlike the reserve there is no last resort: it just said
it can't run.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.limits import DEFAULT_REST_MINUTES

AUTO = "auto"
DEFAULT_RESERVE = 0.1       # keep 10% of a window back: skip agents past 90%
DEFAULT_SPREAD = 0.05       # each step already given in this plan counts as 5% used
UNKNOWN_USED = 0.5          # an agent whose usage isn't known counts as half used


@dataclass
class Route:
    agent: str | None               # None: nothing is available
    reason: str                     # why this agent, for the UI and the run log
    skipped: list[str] = field(default_factory=list)    # who was passed over, and why


def load_routing(routing_file: Path) -> dict:
    """routing.yaml as {"defaults": {task type: agent}, "fallback": [agents],
    "quota_reserve": 0..1, "plan_spread": 0..1, "rest_minutes": minutes}."""
    try:
        data = yaml.safe_load(routing_file.read_text(encoding="utf-8")) or {}
    except OSError:
        data = {}
    return {
        "defaults": dict(data.get("defaults") or {}),
        "fallback": list(data.get("fallback") or []),
        "quota_reserve": _fraction(data.get("quota_reserve", DEFAULT_RESERVE), DEFAULT_RESERVE),
        "plan_spread": _fraction(data.get("plan_spread", DEFAULT_SPREAD), DEFAULT_SPREAD),
        "rest_minutes": _minutes(data.get("rest_minutes")),
    }


def _minutes(value) -> int:
    """1..1440 minutes; anything else gives limits.DEFAULT_REST_MINUTES."""
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 1440:
        return value
    return DEFAULT_REST_MINUTES


def _fraction(value, default: float) -> float:
    """0..1; anything else (empty, text, out of range) gives the default."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
        return float(value)
    return default


def pick_agent(
    task_agent: str,
    task_type: str,
    project_type: Mapping,
    routing: Mapping,
    health: Mapping[str, bool],
    quota: Mapping[str, tuple[str, float]] | None = None,
    given: Mapping[str, int] | None = None,
    resting: Mapping[str, str] | None = None,
) -> Route:
    """Choose an agent. `health` maps every adapter name to its availability;
    `quota` maps an agent to its fullest usage window (name, fraction used),
    for agents whose quota is known; `given` counts the steps of the same
    plan already given to each agent; `resting` maps an agent that just hit
    its usage limit to when it may run again ("14:40")."""
    quota = quota or {}
    given = given or {}
    resting = resting or {}
    limit = 1 - routing.get("quota_reserve", DEFAULT_RESERVE)
    spread = routing.get("plan_spread", DEFAULT_SPREAD)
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
    ok = []                     # available and under the reserve: (score, order, name, reason)
    seen = set()
    for name, reason in candidates:
        if name in seen:
            continue
        seen.add(name)
        if not health.get(name):
            problem = "is unavailable" if name in health else "has no adapter"
            skipped.append(f"{name} ({reason}) {problem}")
            continue
        window, used = quota.get(name, ("", None))
        if reason == "chosen on the task":
            if name in resting:
                reason = f"{reason}, though it hit its usage limit (resting until {resting[name]})"
            elif used is not None and used >= limit:
                reason = f"{reason}, though {used:.0%} of its {window} quota used"
            return Route(agent=name, reason=reason, skipped=skipped)
        if name in resting:
            skipped.append(f"{name} ({reason}) hit its usage limit, resting until {resting[name]}")
            continue
        if used is not None and used >= limit:
            skipped.append(f"{name} ({reason}) has {used:.0%} of its {window} quota used")
            low.append((used, name, reason))
            continue
        score = (UNKNOWN_USED if used is None else used) + spread * given.get(name, 0)
        ok.append((score, len(ok), name, reason))
    if ok:
        best = min(ok)
        if len({score for score, *_ in ok}) == 1:
            return Route(agent=best[2], reason=best[3], skipped=skipped)
        return Route(agent=best[2], reason=_balance_reason(sorted(ok), quota, given), skipped=skipped)
    if low:
        used, name, reason = min(low)
        return Route(agent=name, reason=f"{reason}; every available agent is low on quota, "
                     "so the least used one runs", skipped=skipped)
    if any(name in resting for name, _ in candidates):
        return Route(agent=None, reason="every available agent hit its usage limit; wait, "
                     "or pick one yourself to try it anyway", skipped=skipped)
    return Route(agent=None, reason="no agent is available", skipped=skipped)


def _balance_reason(ranked, quota, given) -> str:
    """"most quota left: gemini 20%, codex ~50% (unknown) +2 steps in this plan, ..."."""
    parts = []
    for _score, _order, name, _reason in ranked:
        used = quota.get(name, ("", None))[1]
        text = f"{name} {used:.0%}" if used is not None else f"{name} ~{UNKNOWN_USED:.0%} (unknown)"
        if given.get(name):
            steps = given[name]
            text += f" +{steps} step{'s' if steps > 1 else ''} in this plan"
        parts.append(text)
    return "most quota left: " + ", ".join(parts)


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
